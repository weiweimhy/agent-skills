param(
    [string]$Root = ".",
    [int]$SoftLineLimit = 120,
    [int]$HardLineLimit = 220,
    [switch]$SkipScriptSyntax
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path -LiteralPath $Root).Path
$issues = New-Object System.Collections.Generic.List[string]
$warnings = New-Object System.Collections.Generic.List[string]
$reservedDirs = @(".git", ".github", ".agents", ".codex", "scripts", "docs")
$utf8Strict = [System.Text.UTF8Encoding]::new($false, $true)

function Test-IgnoredPath {
    param([Parameter(Mandatory)][string]$FullPath)
    $rel = $FullPath.Substring($repoRoot.Length).TrimStart('\', '/').Replace('\', '/')
    return ($rel -match '(^|/)(\.git|__pycache__|node_modules)(/|$)')
}

function Read-Utf8TextStrict {
    param(
        [Parameter(Mandatory)][string]$FullPath,
        [Parameter(Mandatory)][string]$RelativePath
    )
    try {
        $bytes = [System.IO.File]::ReadAllBytes($FullPath)
        $offset = 0
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
            $offset = 3
        }
        return $utf8Strict.GetString($bytes, $offset, $bytes.Length - $offset)
    } catch {
        $issues.Add("${RelativePath}: invalid UTF-8 encoding ($($_.Exception.Message))")
        return $null
    }
}

function Get-NonFencedLines {
    param([Parameter(Mandatory)][string]$Text)
    $out = New-Object System.Collections.Generic.List[object]
    $inFence = $false
    $fenceChar = ''
    $fenceLen = 0
    $lineNo = 0
    foreach ($line in ($Text -split '\r?\n')) {
        $lineNo++
        if (-not $inFence) {
            if ($line -match '^\s*(`{3,}|~{3,})') {
                $marker = $Matches[1]
                $inFence = $true
                $fenceChar = $marker.Substring(0, 1)
                $fenceLen = $marker.Length
                continue
            }
            $out.Add([PSCustomObject]@{ LineNo = $lineNo; Text = $line })
        } else {
            $closePattern = '^\s*' + [regex]::Escape($fenceChar) + '{' + $fenceLen + ',}\s*$'
            if ($line -match $closePattern) {
                $inFence = $false
                $fenceChar = ''
                $fenceLen = 0
            }
        }
    }
    return $out
}

function Test-SafePathPlaceholder {
    param([Parameter(Mandatory)][string]$Value)
    return ($Value -match '(?i)(<[^>]+>|yourname|username|\\user(?:\\|$)|/user(?:/|$)|zhangsan|lisi|student|demo|example|alice|bob|Public|Default|All Users|C:\\Windows|C:\\Program|C:\\path|C:\\project|D:\\project|\.\.\.)')
}

$skillFiles = @(Get-ChildItem -Path $repoRoot -Recurse -Filter "SKILL.md" -File |
    Where-Object { -not (Test-IgnoredPath -FullPath $_.FullName) } |
    Sort-Object FullName)

if ($skillFiles.Count -eq 0) {
    $issues.Add("No SKILL.md files found.")
}

$personalPathPattern = '(?<![A-Za-z0-9_])(?:[A-Za-z]:\\{1,2}[^\s"''`<>|)]+|/(?:Users|home)/[^\s"''`<>|)]+)'
$localRefPattern = '`((?:scripts|references|templates|schemas|agents|assets)/[A-Za-z0-9_./\-]+(?:\.[A-Za-z0-9]+)?)`'
$mdLinkPattern = '!?\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)'
$discoveredSkills = New-Object System.Collections.Generic.List[string]
$markdownFilesToLinkCheck = New-Object System.Collections.Generic.List[System.IO.FileInfo]

foreach ($rootDoc in @("README.md", "SKILLS.md", "AI-WORKFLOW.md", "AGENTS.md")) {
    $docPath = Join-Path $repoRoot $rootDoc
    if (Test-Path -LiteralPath $docPath -PathType Leaf) {
        $markdownFilesToLinkCheck.Add((Get-Item -LiteralPath $docPath))
    }
}

foreach ($file in $skillFiles) {
    $relative = $file.FullName.Substring($repoRoot.Length + 1).Replace("\", "/")
    $content = Read-Utf8TextStrict -FullPath $file.FullName -RelativePath $relative
    if ($null -eq $content) {
        continue
    }

    $markdownFilesToLinkCheck.Add($file)
    $parent = Split-Path $file.FullName -Parent
    $skillName = Split-Path $parent -Leaf

    if ((Split-Path $parent -Parent) -ne $repoRoot) {
        $issues.Add("${relative}: skill must live at <skill-name>/SKILL.md")
    } else {
        $discoveredSkills.Add($skillName)
    }

    if ($reservedDirs -contains $skillName) {
        $issues.Add("${relative}: skill directory uses reserved name '$skillName'")
    }

    $match = [regex]::Match($content, '(?s)^---\r?\n(.*?)\r?\n---\r?\n?')
    if (-not $match.Success) {
        $issues.Add("${relative}: missing YAML frontmatter")
        continue
    }

    $frontmatterText = $match.Groups[1].Value
    $keys = New-Object System.Collections.Generic.List[string]
    $seenKeys = @{}
    $values = @{}

    foreach ($line in ($frontmatterText -split '\r?\n')) {
        if ([string]::IsNullOrWhiteSpace($line)) {
            continue
        }
        if ($line -notmatch '^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$') {
            $issues.Add("${relative}: unsupported frontmatter line '$line'")
            continue
        }
        $key = $Matches[1]
        $rawValue = $Matches[2].Trim()
        $keys.Add($key)
        if ($seenKeys.ContainsKey($key)) {
            $issues.Add("${relative}: duplicate frontmatter key '$key'")
        }
        $seenKeys[$key] = $true

        $isDoubleQuoted = ($rawValue -match '^"(.*)"(?:\s+#.*)?$')
        $isSingleQuoted = (-not $isDoubleQuoted) -and ($rawValue -match "^'(.*)'(?:\s+#.*)?$")
        if ($isDoubleQuoted -or $isSingleQuoted) {
            $value = $Matches[1]
        } elseif ($rawValue -match '^(?:#.*|(?:~|null)(?:\s+#.*)?)$') {
            $value = ''
        } else {
            # Unquoted YAML plain scalar safety check (catches strict YAML parse errors like unquoted ": ")
            if ($rawValue -match ':\s|:$') {
                $issues.Add("${relative}: frontmatter '$key' contains unquoted ':' mapping indicator; wrap value in double quotes for strict YAML parsers")
            }
            if ($rawValue -match '\s+#') {
                $issues.Add("${relative}: frontmatter '$key' contains unquoted ' #' comment sequence; wrap value in double quotes")
            }
            if ($rawValue -match '^[\[\]\{\}\*&!@`\|>\?%]') {
                $issues.Add("${relative}: frontmatter '$key' starts with a YAML indicator character; wrap value in double quotes")
            }
            $value = $rawValue
        }
        $values[$key] = $value
    }

    foreach ($required in @("name", "description")) {
        if (-not $values.ContainsKey($required) -or [string]::IsNullOrWhiteSpace($values[$required])) {
            $issues.Add("${relative}: missing required frontmatter key '$required'")
        }
    }

    foreach ($key in $keys) {
        if ($key -notin @("name", "description")) {
            $issues.Add("${relative}: unsupported frontmatter key '$key'; official skills should only use name and description")
        }
    }

    if ($values.ContainsKey("name") -and $values["name"] -ne $skillName) {
        $issues.Add("${relative}: name '$($values["name"])' must match directory '$skillName'")
    }

    if ($values.ContainsKey("name") -and $values["name"] -notmatch '^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$') {
        $issues.Add("${relative}: name must be kebab-case and under 64 characters")
    }

    if ($content.Substring($match.Length) -notmatch '(?m)^#\s+') {
        $issues.Add("${relative}: missing top-level heading")
    }

    # Size budget check to prevent prompt bloat
    $lineCount = ($content -split '\r?\n').Count
    if ($lineCount -gt $HardLineLimit) {
        $issues.Add("${relative}: has $lineCount lines (hard limit: $HardLineLimit). Move detailed rules into references/.")
    } elseif ($lineCount -gt $SoftLineLimit) {
        $warnings.Add("${relative}: has $lineCount lines (soft budget: $SoftLineLimit). Consider moving details to references/.")
    }

    # Reject broken interactive $PSScriptRoot script invocations in SKILL.md
    if ($content -match '\$PSScriptRoot[\\/]scripts[\\/]') {
        $issues.Add("${relative}: avoid `$PSScriptRoot in SKILL.md command examples (empty in interactive shells); use `"<skill-dir>/scripts/...`" instead")
    }

    # Check backticked local resource paths referenced in SKILL.md
    foreach ($entry in (Get-NonFencedLines -Text $content)) {
        foreach ($refMatch in [regex]::Matches($entry.Text, $localRefPattern)) {
            $refPath = $refMatch.Groups[1].Value.TrimEnd('.', ',', ';', ':')
            if ($refPath -match '[<>*]' -or $refPath.Contains('...')) {
                continue
            }
            $candidate = Join-Path $parent $refPath
            if (-not (Test-Path -LiteralPath $candidate)) {
                $issues.Add("${relative}:$($entry.LineNo): referenced local path not found ('$refPath')")
            }
        }
    }

    # Collect SKILL.md, optional agents/*.yaml, and references/**/*.md for path leak & link checks
    $filesToScan = New-Object System.Collections.Generic.List[System.IO.FileInfo]
    $filesToScan.Add($file)
    $agentsDir = Join-Path $parent "agents"
    if (Test-Path -LiteralPath $agentsDir -PathType Container) {
        Get-ChildItem -LiteralPath $agentsDir -File -Filter "*.yaml" | ForEach-Object { $filesToScan.Add($_) }
    }
    $refsDir = Join-Path $parent "references"
    if (Test-Path -LiteralPath $refsDir -PathType Container) {
        Get-ChildItem -LiteralPath $refsDir -Recurse -File -Filter "*.md" | ForEach-Object {
            $filesToScan.Add($_)
            $markdownFilesToLinkCheck.Add($_)
        }
    }

    foreach ($scanFile in $filesToScan) {
        $scanRel = $scanFile.FullName.Substring($repoRoot.Length + 1).Replace("\", "/")
        $scanText = Read-Utf8TextStrict -FullPath $scanFile.FullName -RelativePath $scanRel
        if ($null -eq $scanText) {
            continue
        }
        $pathMatches = [regex]::Matches($scanText, $personalPathPattern)
        foreach ($pm in $pathMatches) {
            if ($scanFile.Name -ne "SKILL.md" -and $scanFile.Extension -ne ".yaml" -and (Test-SafePathPlaceholder -Value $pm.Value)) {
                continue
            }
            $issues.Add("${scanRel}: hardcoded personal/absolute path detected ('$($pm.Value)')")
        }
    }
}

# Verify internal relative Markdown links resolve to real files (skipping template placeholders)
foreach ($mdFile in ($markdownFilesToLinkCheck | Sort-Object FullName -Unique)) {
    $mdRel = $mdFile.FullName.Substring($repoRoot.Length + 1).Replace("\", "/")
    $mdText = Read-Utf8TextStrict -FullPath $mdFile.FullName -RelativePath $mdRel
    if ($null -eq $mdText) {
        continue
    }
    foreach ($entry in (Get-NonFencedLines -Text $mdText)) {
        $cleanLine = [regex]::Replace($entry.Text, '`[^`]*`', '')
        foreach ($lm in [regex]::Matches($cleanLine, $mdLinkPattern)) {
            $target = $lm.Groups[1].Value.Trim()
            if ($target -match '^(?:https?|mailto|file|tel|data):' -or $target.StartsWith('#')) {
                continue
            }
            $pathPart = ($target -split '#', 2)[0]
            if ([string]::IsNullOrWhiteSpace($pathPart) -or $pathPart -match '[<>]') {
                continue
            }
            $resolvedTarget = [System.IO.Path]::GetFullPath($pathPart, $mdFile.DirectoryName)
            if (-not (Test-Path -LiteralPath $resolvedTarget)) {
                $issues.Add("${mdRel}:$($entry.LineNo): broken relative link -> '$target'")
            }
        }
    }
}

$topLevelSkillDirs = Get-ChildItem -Path $repoRoot -Directory |
    Where-Object { $reservedDirs -notcontains $_.Name } |
    Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName "SKILL.md") }

foreach ($dir in $topLevelSkillDirs) {
    if ($dir.Name -notmatch '^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$') {
        $issues.Add("$($dir.Name): skill directory must be kebab-case and under 64 characters")
    }
}

# Verify SKILLS.md inventory stays in sync with top-level skill directories
$inventoryPath = Join-Path $repoRoot "SKILLS.md"
if (Test-Path -LiteralPath $inventoryPath -PathType Leaf) {
    $inventoryLines = Get-Content -LiteralPath $inventoryPath -Encoding utf8
    $listedSkills = New-Object System.Collections.Generic.List[string]
    foreach ($line in $inventoryLines) {
        if ($line -match '^##\s+Not Included By Default') {
            break
        }
        if ($line -match '^\-\s+`([a-z0-9-]+)`\s+-') {
            $listedSkills.Add($Matches[1])
        }
    }

    $actualSet = @($discoveredSkills | Sort-Object -Unique)
    $listedSet = @($listedSkills | Sort-Object -Unique)
    foreach ($skill in $actualSet) {
        if ($listedSet -notcontains $skill) {
            $issues.Add("SKILLS.md: missing active skill '$skill'")
        }
    }
    foreach ($listed in $listedSet) {
        if ($actualSet -notcontains $listed) {
            $issues.Add("SKILLS.md: lists '$listed' which has no matching <skill>/SKILL.md")
        }
    }
}

# Full-repo script & data syntax gate
$checkedScripts = 0
if (-not $SkipScriptSyntax) {
    # 1. PowerShell AST syntax check
    $psFiles = @(Get-ChildItem -Path $repoRoot -Recurse -Filter "*.ps1" -File |
        Where-Object { -not (Test-IgnoredPath -FullPath $_.FullName) } |
        Sort-Object FullName)
    foreach ($psFile in $psFiles) {
        $checkedScripts++
        $psRel = $psFile.FullName.Substring($repoRoot.Length + 1).Replace("\", "/")
        if ($null -eq (Read-Utf8TextStrict -FullPath $psFile.FullName -RelativePath $psRel)) {
            continue
        }
        $tokens = $null
        $parseErrors = $null
        $null = [System.Management.Automation.Language.Parser]::ParseFile($psFile.FullName, [ref]$tokens, [ref]$parseErrors)
        foreach ($pe in $parseErrors) {
            $issues.Add("${psRel}:$($pe.Extent.StartLineNumber): PowerShell syntax error: $($pe.Message)")
        }
    }

    # 2. JSON syntax check
    $jsonFiles = @(Get-ChildItem -Path $repoRoot -Recurse -Filter "*.json" -File |
        Where-Object { -not (Test-IgnoredPath -FullPath $_.FullName) } |
        Sort-Object FullName)
    foreach ($jf in $jsonFiles) {
        $checkedScripts++
        $jRel = $jf.FullName.Substring($repoRoot.Length + 1).Replace("\", "/")
        $jText = Read-Utf8TextStrict -FullPath $jf.FullName -RelativePath $jRel
        if ($null -eq $jText) {
            continue
        }
        try {
            $null = $jText | ConvertFrom-Json -Depth 64
        } catch {
            $issues.Add("${jRel}: invalid JSON ($($_.Exception.Message))")
        }
    }

    # 3. Python syntax check (single subprocess when python is available)
    $pyFiles = @(Get-ChildItem -Path $repoRoot -Recurse -Filter "*.py" -File |
        Where-Object { -not (Test-IgnoredPath -FullPath $_.FullName) } |
        Sort-Object FullName)
    if ($pyFiles.Count -gt 0) {
        $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $pythonCmd) {
            $pythonCmd = Get-Command python3 -ErrorAction SilentlyContinue
        }
        if ($null -ne $pythonCmd) {
            $pyArgs = @("-c", "import ast, sys; from pathlib import Path
errs = []
for p in sys.argv[1:]:
    try:
        ast.parse(Path(p).read_text(encoding='utf-8'), filename=p)
    except Exception as exc:
        errs.append(f'{p}: {exc}')
if errs:
    print('\n'.join(errs))
    sys.exit(1)") + @($pyFiles | ForEach-Object { $_.FullName })
            $pyOut = & $pythonCmd.Source @pyArgs 2>&1
            $checkedScripts += $pyFiles.Count
            if ($LASTEXITCODE -ne 0) {
                foreach ($errLine in @($pyOut)) {
                    if (-not [string]::IsNullOrWhiteSpace($errLine)) {
                        $issues.Add("Python syntax error: $errLine")
                    }
                }
            }
        } else {
            $warnings.Add("Skipped Python syntax check ($($pyFiles.Count) files): python not found on PATH.")
        }
    }

    # 4. Node.js syntax check (when node is available)
    $jsFiles = @(Get-ChildItem -Path $repoRoot -Recurse -File |
        Where-Object { $_.Extension -in @('.mjs', '.js', '.cjs') -and -not (Test-IgnoredPath -FullPath $_.FullName) } |
        Sort-Object FullName)
    if ($jsFiles.Count -gt 0) {
        $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
        if ($null -ne $nodeCmd) {
            foreach ($jsFile in $jsFiles) {
                $checkedScripts++
                $jsRel = $jsFile.FullName.Substring($repoRoot.Length + 1).Replace("\", "/")
                if ($null -eq (Read-Utf8TextStrict -FullPath $jsFile.FullName -RelativePath $jsRel)) {
                    continue
                }
                $nodeOut = & $nodeCmd.Source --check $jsFile.FullName 2>&1
                if ($LASTEXITCODE -ne 0) {
                    $issues.Add("${jsRel}: Node.js syntax error: $($nodeOut -join ' | ')")
                }
            }
        } else {
            $warnings.Add("Skipped Node.js syntax check ($($jsFiles.Count) files): node not found on PATH.")
        }
    }
}

if ($warnings.Count -gt 0) {
    Write-Output "Skill validation warnings:"
    $warnings | ForEach-Object { Write-Output "- $_" }
}

if ($issues.Count -gt 0) {
    Write-Output "Skill validation failed:"
    $issues | ForEach-Object { Write-Output "- $_" }
    exit 1
}

$extraSummary = if ($SkipScriptSyntax) { "" } else { ", $checkedScripts script/data files syntax-checked" }
Write-Output "Skill validation passed ($($skillFiles.Count) files checked$extraSummary)."
