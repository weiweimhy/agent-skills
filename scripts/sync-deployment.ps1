#requires -Version 7.0
[CmdletBinding()]
param(
    [string]$SourceRepo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$DeploymentClone = (Join-Path $HOME ".agents/skills"),
    [switch]$RestoreIdentical,
    [switch]$CheckAntigravity
)

$ErrorActionPreference = "Stop"

function Invoke-GitRaw {
    param(
        [Parameter(Mandatory)][string]$RepoPath,
        [Parameter(Mandatory)][string[]]$Arguments
    )

    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = "git"
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.ArgumentList.Add("-c")
    $psi.ArgumentList.Add("core.quotepath=false")
    $psi.ArgumentList.Add("-C")
    $psi.ArgumentList.Add($RepoPath)
    foreach ($arg in $Arguments) {
        $psi.ArgumentList.Add($arg)
    }

    $proc = [System.Diagnostics.Process]::new()
    $proc.StartInfo = $psi
    try {
        [void]$proc.Start()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        $proc.WaitForExit()
        $stdout = $outTask.Result
        $stderr = $errTask.Result
        return [PSCustomObject]@{
            ExitCode = $proc.ExitCode
            StdOut   = $stdout
            StdErr   = $stderr
        }
    } finally {
        $proc.Dispose()
    }
}

function Invoke-GitChecked {
    param(
        [Parameter(Mandatory)][string]$RepoPath,
        [Parameter(Mandatory)][string[]]$Arguments,
        [string]$FailureMessage
    )

    $res = Invoke-GitRaw -RepoPath $RepoPath -Arguments $Arguments
    if ($res.ExitCode -ne 0) {
        $detail = ($res.StdErr.Trim(), $res.StdOut.Trim() | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }) -join " | "
        $prefix = if ([string]::IsNullOrWhiteSpace($FailureMessage)) {
            "git $($Arguments -join ' ') failed in '$RepoPath'"
        } else {
            $FailureMessage
        }
        throw "${prefix}: $detail"
    }
    return $res.StdOut
}

function Get-GitPorcelainEntries {
    param([Parameter(Mandatory)][string]$RepoPath)

    $raw = Invoke-GitChecked -RepoPath $RepoPath -Arguments @("status", "--porcelain=v1", "-uall", "-z") -FailureMessage "Failed to inspect git status in '$RepoPath'"
    $entries = New-Object System.Collections.Generic.List[object]
    if ([string]::IsNullOrEmpty($raw)) {
        return @()
    }

    $tokens = $raw.Split([char]0)
    $i = 0
    while ($i -lt $tokens.Length) {
        $token = $tokens[$i]
        if ([string]::IsNullOrEmpty($token)) {
            $i += 1
            continue
        }
        if ($token.Length -lt 4 -or $token.Substring(2, 1) -ne " ") {
            throw "Unexpected git porcelain record in '$RepoPath': '$token'"
        }

        $status = $token.Substring(0, 2)
        $xStatus = $status.Substring(0, 1)
        $yStatus = $status.Substring(1, 1)
        $path = $token.Substring(3)
        $isRenameOrCopy = ($xStatus -in @("R", "C")) -or ($yStatus -in @("R", "C"))
        $origPath = $null
        if ($isRenameOrCopy) {
            if (($i + 1) -ge $tokens.Length -or [string]::IsNullOrEmpty($tokens[$i + 1])) {
                throw "Incomplete git rename/copy porcelain record for '$path' in '$RepoPath'"
            }
            $origPath = $tokens[$i + 1]
            $i += 2
        } else {
            $i += 1
        }

        $display = if ($isRenameOrCopy) { "$status $origPath -> $path" } else { "$status $path" }
        $entries.Add([PSCustomObject]@{
            Status         = $status
            Path           = $path
            OrigPath       = $origPath
            IsRenameOrCopy = $isRenameOrCopy
            Display        = $display
        })
    }

    return $entries.ToArray()
}

function Test-PathIdenticalToSource {
    param(
        [Parameter(Mandatory)][string]$SourceRoot,
        [Parameter(Mandatory)][string]$DeployRoot,
        [Parameter(Mandatory)][string]$RelativePath,
        [bool]$AllowBothMissing = $false
    )

    if ([string]::IsNullOrWhiteSpace($RelativePath)) {
        return $false
    }
    $srcFile = Join-Path $SourceRoot $RelativePath
    $depFile = Join-Path $DeployRoot $RelativePath
    $srcExists = Test-Path -LiteralPath $srcFile -PathType Leaf
    $depExists = Test-Path -LiteralPath $depFile -PathType Leaf

    if ($srcExists -and $depExists) {
        $srcHash = (Get-FileHash -LiteralPath $srcFile -Algorithm SHA256).Hash
        $depHash = (Get-FileHash -LiteralPath $depFile -Algorithm SHA256).Hash
        return ($srcHash -eq $depHash)
    }

    if ($AllowBothMissing -and (-not (Test-Path -LiteralPath $srcFile)) -and (-not (Test-Path -LiteralPath $depFile))) {
        return $true
    }

    return $false
}

$sourceRoot = (Resolve-Path -LiteralPath $SourceRepo).Path
$deployRoot = [System.IO.Path]::GetFullPath($DeploymentClone)

if (-not (Test-Path -LiteralPath $deployRoot -PathType Container)) {
    throw "Deployment clone not found at: $deployRoot"
}

if ($sourceRoot.TrimEnd('\', '/').Equals($deployRoot.TrimEnd('\', '/'), [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "SourceRepo and DeploymentClone resolve to the same path: $sourceRoot"
}

# 1. Check source repo is clean and pushed
$sourceEntries = @(Get-GitPorcelainEntries -RepoPath $sourceRoot)
if ($sourceEntries.Count -gt 0) {
    throw "Source repository has uncommitted changes. Commit and push source first."
}

$upstreamResult = Invoke-GitRaw -RepoPath $sourceRoot -Arguments @("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
$sourceUpstream = $upstreamResult.StdOut.Trim()
if ($upstreamResult.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($sourceUpstream)) {
    throw "Source repository branch has no configured upstream."
}

$aheadBehind = (Invoke-GitChecked -RepoPath $sourceRoot -Arguments @("rev-list", "--left-right", "--count", "$sourceUpstream...HEAD") -FailureMessage "Failed to compare source HEAD with upstream '$sourceUpstream'").Trim()
if ($aheadBehind -match '^(\d+)\s+(\d+)$') {
    $ahead = [int]$Matches[2]
    if ($ahead -gt 0) {
        throw "Source repository is ahead of $sourceUpstream by $ahead commit(s). Push source first."
    }
} else {
    throw "Unexpected git rev-list output when checking upstream status: '$aheadBehind'"
}

$sourceHead = (Invoke-GitChecked -RepoPath $sourceRoot -Arguments @("rev-parse", "HEAD") -FailureMessage "Failed to resolve source HEAD").Trim()

# 2. Inspect deployment clone cleanliness
$deployEntries = @(Get-GitPorcelainEntries -RepoPath $deployRoot)
if ($deployEntries.Count -gt 0) {
    $identicalEntries = New-Object System.Collections.Generic.List[object]
    $differingPaths = New-Object System.Collections.Generic.List[string]

    foreach ($entry in $deployEntries) {
        $isIdentical = $false
        if ($entry.IsRenameOrCopy) {
            # For renames/copies (R/C), BOTH the original path and destination path must match the pushed source.
            $origMatches = Test-PathIdenticalToSource -SourceRoot $sourceRoot -DeployRoot $deployRoot -RelativePath $entry.OrigPath -AllowBothMissing $true
            $destMatches = Test-PathIdenticalToSource -SourceRoot $sourceRoot -DeployRoot $deployRoot -RelativePath $entry.Path -AllowBothMissing $false
            $isIdentical = ($origMatches -and $destMatches)
        } else {
            $allowDeletedMatch = ($entry.Status -match 'D')
            $isIdentical = Test-PathIdenticalToSource -SourceRoot $sourceRoot -DeployRoot $deployRoot -RelativePath $entry.Path -AllowBothMissing $allowDeletedMatch
        }

        if ($isIdentical) {
            $identicalEntries.Add($entry)
        } else {
            $differingPaths.Add($entry.Display)
        }
    }

    if ($differingPaths.Count -gt 0) {
        Write-Output "Deployment clone has local changes that differ from pushed source:"
        $differingPaths | ForEach-Object { Write-Output "  $_" }
        throw "Aborted without modifying deployment clone. Preserve and resolve user changes manually."
    }

    if (-not $RestoreIdentical) {
        Write-Output "Deployment clone has dirty paths that are byte-identical to pushed source:"
        $identicalEntries | ForEach-Object { Write-Output "  $($_.Display)" }
        throw "Re-run with -RestoreIdentical to restore only these verified identical paths and fast-forward."
    }

    foreach ($entry in $identicalEntries) {
        $pathsToReset = New-Object System.Collections.Generic.List[string]
        if ($entry.IsRenameOrCopy -and -not [string]::IsNullOrWhiteSpace($entry.OrigPath)) {
            $pathsToReset.Add($entry.OrigPath)
        }
        $pathsToReset.Add($entry.Path)

        # Unstage any index modifications for these verified identical paths before restoring HEAD.
        $resetArgs = @("reset", "-q", "HEAD", "--") + @($pathsToReset)
        $null = Invoke-GitRaw -RepoPath $deployRoot -Arguments $resetArgs

        foreach ($rel in $pathsToReset) {
            $lsRes = Invoke-GitRaw -RepoPath $deployRoot -Arguments @("ls-files", "--error-unmatch", "--", $rel)
            if ($lsRes.ExitCode -eq 0) {
                $null = Invoke-GitChecked -RepoPath $deployRoot -Arguments @("checkout", "HEAD", "--", $rel) -FailureMessage "Failed to restore tracked path: $rel"
            } else {
                $depItem = Join-Path $deployRoot $rel
                if (Test-Path -LiteralPath $depItem) {
                    Remove-Item -LiteralPath $depItem -Force
                }
            }
        }
    }
}

# 3. Fast-forward deployment clone
$null = Invoke-GitChecked -RepoPath $deployRoot -Arguments @("pull", "--ff-only") -FailureMessage "git pull --ff-only failed on deployment clone"

$deployHead = (Invoke-GitChecked -RepoPath $deployRoot -Arguments @("rev-parse", "HEAD") -FailureMessage "Failed to resolve deployment HEAD").Trim()
$postEntries = @(Get-GitPorcelainEntries -RepoPath $deployRoot)

if ($postEntries.Count -gt 0) {
    throw "Deployment clone is not clean after fast-forward."
}

$manifestStatus = "not_checked"
if ($CheckAntigravity) {
    $manifestPath = Join-Path $HOME ".gemini/config/skills.json"
    if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
        $manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json -AsHashtable
        $registered = $false
        foreach ($item in $manifest.entries) {
            if ($item.path -and [IO.Path]::GetFullPath($item.path, [IO.Path]::GetDirectoryName($manifestPath)).TrimEnd('\', '/').Equals($deployRoot.TrimEnd('\', '/'), [System.StringComparison]::OrdinalIgnoreCase)) {
                $registered = $true
                break
            }
        }
        $manifestStatus = if ($registered) { "registered" } else { "not_registered" }
    } else {
        $manifestStatus = "manifest_missing"
    }
}

[PSCustomObject]@{
    SourceHead         = $sourceHead
    DeploymentHead     = $deployHead
    Matched            = ($sourceHead -eq $deployHead)
    DeploymentClean    = ($postEntries.Count -eq 0)
    AntigravityStatus  = $manifestStatus
    NextStep           = "Start a new Codex task (or run /skills reload in Antigravity) to refresh skill discovery."
}
