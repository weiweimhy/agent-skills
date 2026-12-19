#requires -Version 7.0
[CmdletBinding(DefaultParameterSetName = "Invoke")]
param(
    [Parameter(ParameterSetName = "Invoke", Mandatory)]
    [Parameter(ParameterSetName = "List")]
    [string]$Target,

    [Parameter(ParameterSetName = "List", Mandatory)]
    [switch]$ListAgents,

    [Parameter(ParameterSetName = "List")]
    [switch]$CheckVersion,

    [Parameter(ParameterSetName = "Invoke")]
    [string]$Prompt,

    [Parameter(ParameterSetName = "Invoke")]
    [string]$PromptFile,

    [Parameter(ParameterSetName = "Invoke")]
    [string]$WorkingDir = ".",

    [Parameter(ParameterSetName = "Invoke")]
    [ValidateSet("read-only", "workspace-write")]
    [string]$Mode = "read-only",

    [Parameter(ParameterSetName = "Invoke")]
    [string]$Model,

    [Parameter(ParameterSetName = "Invoke")]
    [ValidateSet("none", "minimal", "low", "medium", "high", "xhigh", "max")]
    [string]$Effort,

    [Parameter(ParameterSetName = "Invoke")]
    [string]$SessionId,

    [Parameter(ParameterSetName = "Invoke")]
    [ValidateSet("text", "json")]
    [string]$OutputFormat = "text",

    [Parameter(ParameterSetName = "Invoke")]
    [ValidateRange(10, 7200)]
    [int]$TimeoutSeconds = 3600,

    [Parameter(ParameterSetName = "Invoke")]
    [ValidateRange(1, 5)]
    [int]$MaxDepth = 1,

    [Parameter(ParameterSetName = "Invoke")]
    [string]$Caller,

    [Parameter(ParameterSetName = "Invoke")]
    [string]$OutputFile,

    [Parameter(ParameterSetName = "Invoke")]
    [string]$StderrLog,

    [Parameter(ParameterSetName = "Invoke")]
    [switch]$Worktree,

    [Parameter(ParameterSetName = "Invoke")]
    [switch]$KeepSession,

    [Parameter(ParameterSetName = "Invoke")]
    [switch]$RawPrompt,

    [Parameter(ParameterSetName = "Invoke")]
    [switch]$AllowSelf,

    [Parameter(ParameterSetName = "Invoke")]
    [switch]$AllowLoop,

    [Parameter(ParameterSetName = "Invoke")]
    [switch]$DryRun,

    [Parameter(ParameterSetName = "Invoke")]
    [string[]]$ExtraArgs = @(),

    [switch]$AsJson
)

$ErrorActionPreference = "Stop"

function Resolve-AgentName {
    param([string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) {
        throw "Agent target cannot be empty. Expected one of: codex, antigravity, workbuddy, claude."
    }
    switch ($Name.Trim().ToLowerInvariant()) {
        "codex"       { return "codex" }
        "codex-cli"   { return "codex" }
        "antigravity" { return "antigravity" }
        "agy"         { return "antigravity" }
        "workbuddy"   { return "workbuddy" }
        "codebuddy"   { return "workbuddy" }
        "cbc"         { return "workbuddy" }
        "claude"      { return "claude" }
        "claude-code" { return "claude" }
        default       { throw "Unsupported agent target: '$Name'. Expected one of: codex, antigravity, workbuddy, claude." }
    }
}

function Get-CurrentCallerHost {
    $nestedDepth = 0
    if (-not [string]::IsNullOrWhiteSpace($env:CROSS_AGENT_DEPTH) -and
        [int]::TryParse($env:CROSS_AGENT_DEPTH, [ref]$nestedDepth) -and
        $nestedDepth -ge 1 -and
        -not [string]::IsNullOrWhiteSpace($env:CROSS_AGENT_CHAIN)) {
        $chainParts = @($env:CROSS_AGENT_CHAIN -split '->' | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ -ne '' })
        if ($chainParts.Count -gt 0) {
            $leaf = $chainParts[$chainParts.Count - 1]
            if ($leaf -in @("codex", "antigravity", "workbuddy", "claude")) {
                return $leaf
            }
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($env:ANTIGRAVITY_CONVERSATION_ID) -or
        -not [string]::IsNullOrWhiteSpace($env:ANTIGRAVITY_AGENT)) {
        return "antigravity"
    }
    if (-not [string]::IsNullOrWhiteSpace($env:CODEX_THREAD_ID) -or
        -not [string]::IsNullOrWhiteSpace($env:CODEX_SANDBOX) -or
        -not [string]::IsNullOrWhiteSpace($env:CODEX_MANAGED_BY_NPM)) {
        return "codex"
    }
    if (-not [string]::IsNullOrWhiteSpace($env:WORKBUDDY_SESSION_ID) -or
        -not [string]::IsNullOrWhiteSpace($env:CODEBUDDY_SESSION_ID) -or
        -not [string]::IsNullOrWhiteSpace($env:WORKBUDDY_HOME)) {
        return "workbuddy"
    }
    if (-not [string]::IsNullOrWhiteSpace($env:CLAUDECODE) -or
        -not [string]::IsNullOrWhiteSpace($env:CLAUDE_CODE_ENTRYPOINT)) {
        return "claude"
    }
    return "unknown"
}

function Find-AgentExecutable {
    param([Parameter(Mandatory)][string]$CanonicalTarget)

    $envVarMap = @{
        codex       = "CROSS_AGENT_CODEX_BIN"
        antigravity = "CROSS_AGENT_ANTIGRAVITY_BIN"
        workbuddy   = "CROSS_AGENT_WORKBUDDY_BIN"
        claude      = "CROSS_AGENT_CLAUDE_BIN"
    }

    $envVarName = $envVarMap[$CanonicalTarget]
    $overridePath = [Environment]::GetEnvironmentVariable($envVarName)
    if (-not [string]::IsNullOrWhiteSpace($overridePath)) {
        if (Test-Path -LiteralPath $overridePath -PathType Leaf) {
            $resolvedOverride = (Resolve-Path -LiteralPath $overridePath).Path
            if ($CanonicalTarget -eq "codex" -and $IsWindows -and
                [System.IO.Path]::GetExtension($resolvedOverride).Equals(".exe", [System.StringComparison]::OrdinalIgnoreCase)) {
                $companionHost = Join-Path (Split-Path -Path $resolvedOverride -Parent) "codex-code-mode-host.exe"
                if (-not (Test-Path -LiteralPath $companionHost -PathType Leaf)) {
                    return [PSCustomObject]@{
                        Available  = $false
                        Executable = $null
                        Source     = "env:$envVarName (incomplete: missing codex-code-mode-host.exe beside $resolvedOverride)"
                        EnvVar     = $envVarName
                    }
                }
            }
            return [PSCustomObject]@{
                Available  = $true
                Executable = $resolvedOverride
                Source     = "env:$envVarName"
                EnvVar     = $envVarName
            }
        }
        return [PSCustomObject]@{
            Available  = $false
            Executable = $null
            Source     = "env:$envVarName (missing: $overridePath)"
            EnvVar     = $envVarName
        }
    }

    if ($CanonicalTarget -eq "codex") {
        return [PSCustomObject]@{
            Available  = $false
            Executable = $null
            Source     = "env:$envVarName (not set)"
            EnvVar     = $envVarName
        }
    }

    $pathCommands = switch ($CanonicalTarget) {
        "antigravity" { @("agy") }
        "workbuddy"   { @("codebuddy", "cbc", "workbuddy") }
        "claude"      { @("claude") }
    }

    foreach ($cmdName in $pathCommands) {
        $foundList = @(Get-Command -Name $cmdName -All -CommandType Application -ErrorAction SilentlyContinue |
            Where-Object { -not [string]::IsNullOrWhiteSpace($_.Source) })
        if ($foundList.Count -gt 0) {
            $preferred = $foundList |
                Sort-Object {
                    $itemExt = [System.IO.Path]::GetExtension($_.Source).ToLowerInvariant()
                    if ($itemExt -in @(".cmd", ".bat")) { 1 } else { 0 }
                } |
                Select-Object -First 1
            return [PSCustomObject]@{
                Available  = $true
                Executable = $preferred.Source
                Source     = "PATH:$cmdName"
                EnvVar     = $envVarName
            }
        }
    }

    $homeDir = $HOME
    $localApp = $env:LOCALAPPDATA
    $roamingApp = $env:APPDATA
    $progFiles = $env:ProgramFiles

    $candidates = New-Object System.Collections.Generic.List[string]
    switch ($CanonicalTarget) {
        "antigravity" {
            if ($localApp) { $candidates.Add((Join-Path $localApp "Programs/Antigravity CLI/agy.exe")) }
            $candidates.Add((Join-Path $homeDir ".local/bin/agy.exe"))
            $candidates.Add((Join-Path $homeDir ".local/bin/agy"))
            if ($roamingApp) { $candidates.Add((Join-Path $roamingApp "npm/agy.cmd")) }
        }
        "workbuddy" {
            if ($localApp) {
                $candidates.Add((Join-Path $localApp "codebuddy/bin/codebuddy.exe"))
                $candidates.Add((Join-Path $localApp "Programs/WorkBuddy/resources/app.asar.unpacked/cli/bin/codebuddy.exe"))
                $candidates.Add((Join-Path $localApp "Programs/WorkBuddy/resources/app.asar.unpacked/cli/bin/codebuddy.cmd"))
            }
            $candidates.Add((Join-Path $homeDir ".local/bin/codebuddy.exe"))
            $candidates.Add((Join-Path $homeDir ".local/bin/codebuddy"))
            if ($roamingApp) { $candidates.Add((Join-Path $roamingApp "npm/codebuddy.cmd")) }
            if ($progFiles) {
                $candidates.Add((Join-Path $progFiles "WorkBuddy/resources/app.asar.unpacked/cli/bin/codebuddy.exe"))
                $candidates.Add((Join-Path $progFiles "WorkBuddy/resources/app.asar.unpacked/cli/bin/codebuddy.cmd"))
            }
            $wbNodeDir = Join-Path $homeDir ".workbuddy/binaries/node/versions"
            if (Test-Path -LiteralPath $wbNodeDir -PathType Container) {
                $wbBins = Get-ChildItem -LiteralPath $wbNodeDir -Directory -ErrorAction SilentlyContinue |
                    Sort-Object Name -Descending |
                    ForEach-Object {
                        @(
                            (Join-Path $_.FullName "codebuddy.cmd"),
                            (Join-Path $_.FullName "bin/codebuddy")
                        )
                    }
                foreach ($wbBin in $wbBins) {
                    $candidates.Add($wbBin)
                }
            }
            $candidates.Add("/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy")
        }
        "claude" {
            $candidates.Add((Join-Path $homeDir ".local/bin/claude.exe"))
            $candidates.Add((Join-Path $homeDir ".local/bin/claude"))
            if ($roamingApp) { $candidates.Add((Join-Path $roamingApp "npm/claude.cmd")) }
        }
    }

    foreach ($cand in $candidates) {
        if (-not [string]::IsNullOrWhiteSpace($cand) -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
            return [PSCustomObject]@{
                Available  = $true
                Executable = (Resolve-Path -LiteralPath $cand).Path
                Source     = "known-location"
                EnvVar     = $envVarName
            }
        }
    }

    return [PSCustomObject]@{
        Available  = $false
        Executable = $null
        Source     = "not-found"
        EnvVar     = $envVarName
    }
}

function Resolve-ShimTargetWithinDir {
    param(
        [Parameter(Mandatory)][string]$BaseDir,
        [Parameter(Mandatory)][string]$RawRelativePath
    )

    if ([string]::IsNullOrWhiteSpace($RawRelativePath)) { return $null }
    if ($RawRelativePath -match '[\r\n\0%]') { return $null }
    if ($RawRelativePath.Contains(':')) { return $null }
    if ($RawRelativePath.StartsWith('\') -or $RawRelativePath.StartsWith('/')) { return $null }

    $normalizedRel = $RawRelativePath -replace '/', '\'
    if ([System.IO.Path]::IsPathRooted($normalizedRel)) { return $null }

    $segments = @($normalizedRel -split '\\')
    if ($segments -contains '..') { return $null }

    $resolvedBase = [System.IO.Path]::GetFullPath((Resolve-Path -LiteralPath $BaseDir).Path).TrimEnd('\', '/')
    $basePrefix = $resolvedBase + [System.IO.Path]::DirectorySeparatorChar
    $pathComparison = if ($IsWindows) {
        [System.StringComparison]::OrdinalIgnoreCase
    } else {
        [System.StringComparison]::Ordinal
    }

    $candidatePath = [System.IO.Path]::GetFullPath((Join-Path $resolvedBase $normalizedRel))
    if (-not $candidatePath.StartsWith($basePrefix, $pathComparison)) { return $null }
    if (-not (Test-Path -LiteralPath $candidatePath -PathType Leaf)) { return $null }

    $resolvedCandidate = [System.IO.Path]::GetFullPath((Resolve-Path -LiteralPath $candidatePath).Path)
    if (-not $resolvedCandidate.StartsWith($basePrefix, $pathComparison)) { return $null }

    try {
        $linkTarget = [System.IO.FileInfo]::new($resolvedCandidate).ResolveLinkTarget($true)
        if ($null -ne $linkTarget) {
            $resolvedLinkTarget = [System.IO.Path]::GetFullPath($linkTarget.FullName)
            if (-not $resolvedLinkTarget.StartsWith($basePrefix, $pathComparison)) { return $null }
        }
    } catch {
        return $null
    }

    return $resolvedCandidate
}

function Resolve-DirectLaunchSpec {
    param([Parameter(Mandatory)][string]$Executable)

    $ext = [System.IO.Path]::GetExtension($Executable).ToLowerInvariant()
    if ($ext -notin @(".cmd", ".bat")) {
        return [PSCustomObject]@{
            FileName   = $Executable
            PrefixArgs = @()
            Unwrapped  = $false
        }
    }

    $dir = Split-Path -Path $Executable -Parent
    $baseName = [System.IO.Path]::GetFileNameWithoutExtension($Executable)
    $excludedShimExes = @("node.exe", "cmd.exe", "powershell.exe", "pwsh.exe")

    # 1) Prefer sibling native .exe with the same basename (e.g. agy.exe beside agy.cmd).
    $siblingExe = Resolve-ShimTargetWithinDir -BaseDir $dir -RawRelativePath "$baseName.exe"
    if ($siblingExe) {
        $siblingLeaf = [System.IO.Path]::GetFileName($siblingExe).ToLowerInvariant()
        if ($siblingLeaf -notin $excludedShimExes) {
            return [PSCustomObject]@{
                FileName   = $siblingExe
                PrefixArgs = @()
                Unwrapped  = $true
            }
        }
    }

    # 2) Unwrap standard npm/node or .exe batch shims without ever invoking cmd.exe.
    $content = Get-Content -LiteralPath $Executable -Raw -Encoding utf8 -ErrorAction Stop

    $jsMatches = [regex]::Matches(
        $content,
        '"(?:%~dp0|%dp0%)[\\/]*([^"\r\n]+\.(?:js|mjs|cjs))"',
        [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
    )
    foreach ($jm in $jsMatches) {
        $resolvedScript = Resolve-ShimTargetWithinDir -BaseDir $dir -RawRelativePath $jm.Groups[1].Value
        if (-not $resolvedScript) { continue }
        $siblingNode = Resolve-ShimTargetWithinDir -BaseDir $dir -RawRelativePath "node.exe"
        $nodeExe = $null
        if ($siblingNode) {
            $nodeExe = $siblingNode
        } else {
            $nodeCmd = Get-Command -Name "node" -All -CommandType Application -ErrorAction SilentlyContinue |
                Where-Object {
                    -not [string]::IsNullOrWhiteSpace($_.Source) -and
                    ([System.IO.Path]::GetExtension($_.Source).ToLowerInvariant() -notin @(".cmd", ".bat"))
                } |
                Select-Object -First 1
            if ($nodeCmd) {
                $nodeExe = $nodeCmd.Source
            }
        }
        if ($nodeExe) {
            return [PSCustomObject]@{
                FileName   = $nodeExe
                PrefixArgs = @($resolvedScript)
                Unwrapped  = $true
            }
        }
    }

    # Only match .exe targets on actual execution lines (ignore comments, IF/IF EXIST guards, and SET assignments)
    # and explicitly exclude generic runtimes/shells (node.exe, cmd.exe, powershell.exe, pwsh.exe).
    foreach ($line in ($content -split '\r?\n')) {
        $stmt = $line.Trim().TrimStart('@').TrimStart()
        if ([string]::IsNullOrWhiteSpace($stmt)) { continue }
        if ($stmt -match '^(?:REM(?:\s|$)|::)') { continue }
        if ($stmt -match '^(?:\)\s*)?(?:ELSE\s+)?IF\b') { continue }
        if ($stmt -match '^SET\b') { continue }

        $exeMatches = [regex]::Matches(
            $stmt,
            '"(?:%~dp0|%dp0%)[\\/]*([^"\r\n]+\.exe)"',
            [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
        )
        foreach ($em in $exeMatches) {
            $resolvedExe = Resolve-ShimTargetWithinDir -BaseDir $dir -RawRelativePath $em.Groups[1].Value
            if (-not $resolvedExe) { continue }
            $exeLeaf = [System.IO.Path]::GetFileName($resolvedExe).ToLowerInvariant()
            if ($exeLeaf -in $excludedShimExes) { continue }
            return [PSCustomObject]@{
                FileName   = $resolvedExe
                PrefixArgs = @()
                Unwrapped  = $true
            }
        }
    }

    throw "Refusing to execute batch wrapper '$Executable' through cmd.exe due to Windows command injection and multiline truncation risks. Point the corresponding CROSS_AGENT_*_BIN environment variable to the direct native executable (.exe) or a standard Node.js shim."
}

function Test-AllowedChildEnvVar {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$CanonicalTarget
    )

    $upper = $Name.ToUpperInvariant()

    $baseExact = @(
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
        "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "USERNAME", "USERDOMAIN",
        "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
        "TEMP", "TMP", "TMPDIR", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "COLORTERM",
        "NO_COLOR", "FORCE_COLOR", "TZ",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
        "NVM_HOME", "NVM_SYMLINK", "FNM_DIR", "VOLTA_HOME", "PNPM_HOME",
        "CARGO_HOME", "RUSTUP_HOME", "GOPATH", "GOROOT", "VIRTUAL_ENV",
        "CONDA_PREFIX", "PYENV_ROOT", "JAVA_HOME", "ANDROID_HOME", "ANDROID_SDK_ROOT"
    )
    if ($upper -in $baseExact) { return $true }
    if ($upper.StartsWith("XDG_") -or $upper.StartsWith("DOTNET_")) { return $true }

    switch ($CanonicalTarget) {
        "codex" {
            if ($upper -in @("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT", "CODEX_HOME", "CODEX_API_KEY")) {
                return $true
            }
            if ($upper.StartsWith("CODEX_OSS_") -or $upper.StartsWith("AZURE_OPENAI_")) {
                return $true
            }
        }
        "antigravity" {
            if ($upper -in @(
                "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
                "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION",
                "ANTIGRAVITY_HOME", "ANTIGRAVITY_CONFIG_DIR"
            )) {
                return $true
            }
            if ($upper.StartsWith("ANTIGRAVITY_API_")) {
                return $true
            }
        }
        "workbuddy" {
            if ($upper -in @(
                "WORKBUDDY_HOME", "WORKBUDDY_API_KEY", "WORKBUDDY_BASE_URL",
                "CODEBUDDY_HOME", "CODEBUDDY_API_KEY", "CODEBUDDY_BASE_URL"
            )) {
                return $true
            }
        }
        "claude" {
            if ($upper -in @(
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                "ANTHROPIC_MODEL", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_USE_BEDROCK",
                "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_MAX_OUTPUT_TOKENS"
            )) {
                return $true
            }
            if ($upper.StartsWith("ANTHROPIC_DEFAULT_")) {
                return $true
            }
        }
    }

    return $false
}

function Set-FilteredChildEnvironment {
    param(
        [Parameter(Mandatory)][System.Diagnostics.ProcessStartInfo]$StartInfo,
        [Parameter(Mandatory)][string]$CanonicalTarget,
        [hashtable]$ExtraEnv = @{}
    )

    $existingKeys = @($StartInfo.Environment.Keys)
    foreach ($key in $existingKeys) {
        if (-not (Test-AllowedChildEnvVar -Name $key -CanonicalTarget $CanonicalTarget)) {
            [void]$StartInfo.Environment.Remove($key)
        }
    }
    foreach ($entry in $ExtraEnv.GetEnumerator()) {
        $StartInfo.Environment[$entry.Key] = [string]$entry.Value
    }
}

function Get-AgentVersionString {
    param(
        [string]$CanonicalTarget,
        [string]$Executable,
        [int]$TimeoutMs = 5000
    )
    if ([string]::IsNullOrWhiteSpace($Executable)) { return $null }

    $verArgs = switch ($CanonicalTarget) {
        "antigravity" { @("--help") }
        default       { @("--version") }
    }

    try {
        $launchSpec = Resolve-DirectLaunchSpec -Executable $Executable
    } catch {
        return "version-check-blocked: $($_.Exception.Message)"
    }

    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.FileName = $launchSpec.FileName
    foreach ($pa in $launchSpec.PrefixArgs) { $psi.ArgumentList.Add($pa) }
    foreach ($a in $verArgs) { $psi.ArgumentList.Add($a) }
    Set-FilteredChildEnvironment -StartInfo $psi -CanonicalTarget $CanonicalTarget

    $proc = [System.Diagnostics.Process]::new()
    $proc.StartInfo = $psi
    try {
        [void]$proc.Start()
        $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
        $stderrTask = $proc.StandardError.ReadToEndAsync()
        $proc.StandardInput.Close()

        if (-not $proc.WaitForExit($TimeoutMs)) {
            try { $proc.Kill($true) } catch {}
            return "version-check-timeout (${TimeoutMs}ms)"
        }

        $outPart = if ($stdoutTask.Wait(2000)) { $stdoutTask.Result } else { "" }
        $errPart = if ($stderrTask.Wait(2000)) { $stderrTask.Result } else { "" }
        $combined = "$outPart`n$errPart"
        $firstLine = ($combined -split '\r?\n' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -First 1)
        return (($firstLine -as [string]) ?? "").Trim()
    } catch {
        return "version-check-failed: $($_.Exception.Message)"
    } finally {
        $proc.Dispose()
    }
}

function Test-IsGitRepo {
    param([string]$Path)
    $null = & git -C $Path rev-parse --is-inside-work-tree 2>$null
    return ($LASTEXITCODE -eq 0)
}

$currentDepth = 0
$depthValid = $true
if (-not [string]::IsNullOrWhiteSpace($env:CROSS_AGENT_DEPTH)) {
    $parsedDepth = 0
    if (-not [int]::TryParse($env:CROSS_AGENT_DEPTH.Trim(), [ref]$parsedDepth) -or $parsedDepth -lt 0) {
        $depthValid = $false
        $currentDepth = -1
    } else {
        $currentDepth = $parsedDepth
    }
}

if ($ListAgents) {
    $targetsToProbe = if ([string]::IsNullOrWhiteSpace($Target) -or $Target.Trim().ToLowerInvariant() -eq "all") {
        @("codex", "antigravity", "workbuddy", "claude")
    } else {
        @(Resolve-AgentName -Name $Target)
    }

    $results = foreach ($t in $targetsToProbe) {
        $info = Find-AgentExecutable -CanonicalTarget $t
        $ver = $null
        if ($CheckVersion -and $info.Available) {
            $ver = Get-AgentVersionString -CanonicalTarget $t -Executable $info.Executable
        }
        [PSCustomObject]@{
            Target     = $t
            Available  = $info.Available
            Executable = $info.Executable
            Source     = $info.Source
            EnvVar     = $info.EnvVar
            Version    = $ver
        }
    }

    $report = [PSCustomObject]@{
        CallerHost = Get-CurrentCallerHost
        Depth      = if ($depthValid) { $currentDepth } else { "invalid:$($env:CROSS_AGENT_DEPTH)" }
        CallChain  = if ([string]::IsNullOrWhiteSpace($env:CROSS_AGENT_CHAIN)) { "none" } else { $env:CROSS_AGENT_CHAIN }
        Agents     = @($results)
    }

    if ($AsJson) {
        $report | ConvertTo-Json -Depth 4
    } else {
        $report
    }
    return
}

if (-not $depthValid) {
    throw "Cross-agent recursion guard failed closed: invalid CROSS_AGENT_DEPTH='$($env:CROSS_AGENT_DEPTH)' (expected a non-negative integer)."
}

if ($env:ROADMAP_RUNNER_ACTIVE -eq "1") {
    throw "Cross-agent invocation blocked: ROADMAP_RUNNER_ACTIVE=1 is active. Automated roadmap workers must not invoke external cross-agent orchestrators."
}

$inheritedModeRaw = [Environment]::GetEnvironmentVariable("CROSS_AGENT_MODE")
$inheritedReadOnly = $false
if (-not [string]::IsNullOrWhiteSpace($inheritedModeRaw)) {
    $normalizedInheritedMode = $inheritedModeRaw.Trim().ToLowerInvariant()
    if ($normalizedInheritedMode -eq "read-only") {
        $inheritedReadOnly = $true
    } elseif ($normalizedInheritedMode -ne "workspace-write") {
        throw "Read-only guard failed closed: invalid CROSS_AGENT_MODE='$inheritedModeRaw' (expected 'read-only' or 'workspace-write')."
    }
}
if (-not [string]::IsNullOrWhiteSpace($env:CODEX_SANDBOX) -and
    $env:CODEX_SANDBOX.Trim().Equals("read-only", [System.StringComparison]::OrdinalIgnoreCase)) {
    $inheritedReadOnly = $true
}

if ($inheritedReadOnly -and $Mode -ne "read-only") {
    throw "Read-only escalation blocked: inherited read-only context forbids -Mode '$Mode'."
}

$canonicalTarget = Resolve-AgentName -Name $Target
$resolvedWorkingDir = (Resolve-Path -LiteralPath $WorkingDir).Path

if (-not [string]::IsNullOrWhiteSpace($Model) -and ($Model -match '[\r\n\0]' -or $Model.StartsWith("-"))) {
    throw "Invalid -Model value '$Model'."
}
if (-not [string]::IsNullOrWhiteSpace($SessionId) -and ($SessionId -match '[\r\n\0\s]' -or $SessionId.StartsWith("-"))) {
    throw "Invalid -SessionId value '$SessionId'."
}

if ($Mode -eq "read-only" -and $ExtraArgs.Count -gt 0) {
    $forbiddenReadOnlyLongFlags = @(
        "--sandbox",
        "--full-auto",
        "--approve-for-me",
        "--dangerously-bypass-approvals-and-sandbox",
        "--dangerously-bypass-hook-trust",
        "--trust",
        "--config",
        "--profile",
        "--add-dir",
        "--mode",
        "--permission-mode",
        "--dangerously-skip-permissions",
        "--allow-dangerously-skip-permissions",
        "--settings"
    )
    $forbiddenReadOnlyShortFlags = @("-s", "-c", "-p")
    foreach ($ea in $ExtraArgs) {
        $eaLower = ($ea -as [string] ?? "").Trim().ToLowerInvariant()
        foreach ($flag in $forbiddenReadOnlyLongFlags) {
            if ($eaLower -eq $flag -or $eaLower.StartsWith("$flag=")) {
                throw "Read-only sandbox override blocked in -ExtraArgs: '$ea' is not allowed when -Mode is 'read-only'."
            }
        }
        foreach ($shortFlag in $forbiddenReadOnlyShortFlags) {
            # Matches exact (-s), equals (-s=workspace-write), and attached (-sworkspace-write); never matches --* long options.
            if ($eaLower -eq $shortFlag -or $eaLower.StartsWith("$shortFlag=") -or $eaLower.StartsWith($shortFlag)) {
                throw "Read-only sandbox override blocked in -ExtraArgs: '$ea' is not allowed when -Mode is 'read-only'."
            }
        }
    }
}

if ([string]::IsNullOrWhiteSpace($Prompt) -and [string]::IsNullOrWhiteSpace($PromptFile)) {
    throw "Provide either -Prompt or -PromptFile."
}

$promptText = $Prompt
if (-not [string]::IsNullOrWhiteSpace($PromptFile)) {
    $resolvedPromptFile = (Resolve-Path -LiteralPath $PromptFile).Path
    $fileText = Get-Content -LiteralPath $resolvedPromptFile -Raw -Encoding utf8
    if ([string]::IsNullOrWhiteSpace($promptText)) {
        $promptText = $fileText
    } else {
        $promptText = "$promptText`n`n$fileText"
    }
}

$detectedCallerHost = Get-CurrentCallerHost
$callerHost = if (-not [string]::IsNullOrWhiteSpace($Caller)) {
    $Caller.Trim().ToLowerInvariant()
} else {
    $detectedCallerHost
}

# Recursion, loop, and self-invocation guards (fail-closed for nested contexts)
$effectiveMaxDepth = $MaxDepth
if ($currentDepth -ge 1) {
    $inheritedMaxDepth = 1
    if (-not [string]::IsNullOrWhiteSpace($env:CROSS_AGENT_MAX_DEPTH)) {
        $parsedMax = 0
        if ([int]::TryParse($env:CROSS_AGENT_MAX_DEPTH.Trim(), [ref]$parsedMax) -and $parsedMax -ge 1) {
            $inheritedMaxDepth = $parsedMax
        }
    }
    $effectiveMaxDepth = [Math]::Min($MaxDepth, $inheritedMaxDepth)
    if ($AllowSelf -or $AllowLoop) {
        throw "Cross-agent recursion guard blocked: nested invocations (depth=$currentDepth) cannot pass -AllowSelf or -AllowLoop."
    }
}

if ($currentDepth -ge $effectiveMaxDepth) {
    throw "Cross-agent recursion blocked: current depth ($currentDepth) >= effective MaxDepth ($effectiveMaxDepth). Chain: '$($env:CROSS_AGENT_CHAIN)'."
}

$existingChain = if (-not [string]::IsNullOrWhiteSpace($env:CROSS_AGENT_CHAIN)) {
    $env:CROSS_AGENT_CHAIN
} else {
    $callerHost
}

$chainParts = @($existingChain -split '->' | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })

$isSelfInvocation = ($callerHost -eq $canonicalTarget) -or
    ($detectedCallerHost -ne "unknown" -and $detectedCallerHost -eq $canonicalTarget)
if ($isSelfInvocation -and (-not $AllowSelf)) {
    throw "Self-invocation blocked: caller '$callerHost' (detected: '$detectedCallerHost') matches target '$canonicalTarget'. Prefer native subagents or pass -AllowSelf explicitly at top level."
}

if (($currentDepth -gt 0) -and ($chainParts -contains $canonicalTarget) -and (-not $AllowLoop)) {
    throw "Cross-agent loop blocked: target '$canonicalTarget' already exists in call chain '$existingChain'."
}

$nextDepth = $currentDepth + 1
$nextChain = "$existingChain->$canonicalTarget"

$resolvedAgent = Find-AgentExecutable -CanonicalTarget $canonicalTarget
if (-not $resolvedAgent.Available) {
    if ($canonicalTarget -eq "codex") {
        throw @"
未检测到有效的 Codex 环境变量配置（$($resolvedAgent.Source)），已终止调用。
请先将用户级环境变量 CROSS_AGENT_CODEX_BIN 配置为本机完整的 codex 可执行文件路径（Windows 需确保同目录包含 codex-code-mode-host.exe）：
  [Environment]::SetEnvironmentVariable("CROSS_AGENT_CODEX_BIN", "<path-to-codex.exe>", "User")
配置后请重启终端 / 会话，或在当前会话临时设置 `$env:CROSS_AGENT_CODEX_BIN 后重试。
"@
    }
    throw "Target agent '$canonicalTarget' CLI not found (source: $($resolvedAgent.Source)). Install the CLI or set `$env:$($resolvedAgent.EnvVar) to its executable path."
}

$launchSpec = Resolve-DirectLaunchSpec -Executable $resolvedAgent.Executable

$effectivePrompt = if ($RawPrompt) {
    $promptText
} else {
@"
[Cross-Agent Delegation Guardrail]
Caller: $callerHost | Chain: $nextChain | Mode: $Mode
You are invoked as a delegated worker. Complete this task directly in the current workspace.
Do NOT invoke external agents or cross-agent-invoke recursively.
Return concrete evidence (file paths, line numbers, command results, or explicit unknowns).

$promptText
"@
}

$isGitRepo = Test-IsGitRepo -Path $resolvedWorkingDir
if ($Worktree) {
    if ($canonicalTarget -ne "codex") {
        throw "-Worktree is only supported for target 'codex'. For '$canonicalTarget', create a git worktree manually and pass it via -WorkingDir."
    }
    if (-not $isGitRepo) {
        throw "-Worktree requires -WorkingDir ('$resolvedWorkingDir') to be inside a Git repository."
    }
    Write-Warning "-Worktree uses a Codex-managed worktree whose path is not returned in output. Prefer creating an explicit git worktree and passing -WorkingDir."
}

$tempOutputFile = $null
$argList = New-Object System.Collections.Generic.List[string]
$useStdinPrompt = $false

switch ($canonicalTarget) {
    "codex" {
        $argList.Add("exec")
        if (-not [string]::IsNullOrWhiteSpace($SessionId)) {
            if ($Mode -eq "read-only") {
                throw "Codex resume blocked in read-only mode: 'codex exec resume' inherits the original session's sandbox policy and cannot enforce read-only isolation. Start a fresh read-only Codex invocation without -SessionId, or pass -Mode workspace-write explicitly in a writable context."
            }
            Write-Warning "codex exec resume inherits the original session's sandbox policy; ensure session '$SessionId' matches the intended workspace-write boundary."
            $argList.Add("resume")
            if (-not [string]::IsNullOrWhiteSpace($Model)) {
                $argList.Add("--model")
                $argList.Add($Model)
            }
            if (-not [string]::IsNullOrWhiteSpace($Effort)) {
                $argList.Add("-c")
                $argList.Add("model_reasoning_effort=`"$Effort`"")
            }
            if ($Worktree) { $argList.Add("--worktree") }
            if (-not $isGitRepo) { $argList.Add("--skip-git-repo-check") }
            if ($OutputFormat -eq "json") { $argList.Add("--json") }
            $tempOutputFile = Join-Path ([System.IO.Path]::GetTempPath()) ("cross-agent-codex-" + [guid]::NewGuid().ToString("N") + ".txt")
            $argList.Add("-o")
            $argList.Add($tempOutputFile)
            foreach ($ea in $ExtraArgs) { $argList.Add($ea) }
            $argList.Add($SessionId)
            $argList.Add("-")
        } else {
            $argList.Add("--cd")
            $argList.Add($resolvedWorkingDir)
            $argList.Add("--sandbox")
            $argList.Add($Mode)
            if (-not $KeepSession) { $argList.Add("--ephemeral") }
            if (-not [string]::IsNullOrWhiteSpace($Model)) {
                $argList.Add("--model")
                $argList.Add($Model)
            }
            if (-not [string]::IsNullOrWhiteSpace($Effort)) {
                $argList.Add("-c")
                $argList.Add("model_reasoning_effort=`"$Effort`"")
            }
            if ($Worktree) { $argList.Add("--worktree") }
            if (-not $isGitRepo) { $argList.Add("--skip-git-repo-check") }
            if ($OutputFormat -eq "json") { $argList.Add("--json") }
            $tempOutputFile = Join-Path ([System.IO.Path]::GetTempPath()) ("cross-agent-codex-" + [guid]::NewGuid().ToString("N") + ".txt")
            $argList.Add("-o")
            $argList.Add($tempOutputFile)
            foreach ($ea in $ExtraArgs) { $argList.Add($ea) }
            $argList.Add("-")
        }
        $useStdinPrompt = $true
    }
    "antigravity" {
        $agyMode = if ($Mode -eq "workspace-write") { "accept-edits" } else { "plan" }
        $argList.Add("--mode")
        $argList.Add($agyMode)
        if ($Mode -eq "read-only") {
            $argList.Add("--sandbox")
        }
        $argList.Add("--output-format")
        $argList.Add($OutputFormat)
        $argList.Add("--print-timeout")
        $argList.Add("${TimeoutSeconds}s")
        # Always disable slash command expansion in headless print mode so --mode plan does not inject interactive /plan artifact/approval workflows.
        $argList.Add("--disable-slash-commands")
        if (-not [string]::IsNullOrWhiteSpace($Model)) {
            $argList.Add("--model")
            $argList.Add($Model)
        }
        if (-not [string]::IsNullOrWhiteSpace($Effort)) {
            $argList.Add("--effort")
            $argList.Add($Effort)
        }
        if (-not [string]::IsNullOrWhiteSpace($SessionId)) {
            $argList.Add("--conversation")
            $argList.Add($SessionId)
        }
        foreach ($ea in $ExtraArgs) { $argList.Add($ea) }
        # Deliver prompt via UTF-8 stdin pipe (aligned with roadmap-runner) to avoid CLI argument length/escaping issues.
        $useStdinPrompt = $true
    }
    "workbuddy" {
        $wbPermMode = if ($Mode -eq "workspace-write") { "acceptEdits" } else { "plan" }
        $argList.Add("-p")
        $argList.Add($effectivePrompt)
        $argList.Add("--permission-mode")
        $argList.Add($wbPermMode)
        $argList.Add("--output-format")
        $argList.Add($OutputFormat)
        if (-not [string]::IsNullOrWhiteSpace($Model)) {
            $argList.Add("--model")
            $argList.Add($Model)
        }
        if (-not [string]::IsNullOrWhiteSpace($SessionId)) {
            $argList.Add("--resume")
            $argList.Add($SessionId)
        }
        foreach ($ea in $ExtraArgs) { $argList.Add($ea) }
        $useStdinPrompt = $false
    }
    "claude" {
        $claudePermMode = if ($Mode -eq "workspace-write") { "acceptEdits" } else { "plan" }
        $argList.Add("-p")
        $argList.Add("--permission-mode")
        $argList.Add($claudePermMode)
        $argList.Add("--output-format")
        $argList.Add($OutputFormat)
        if (-not $KeepSession -and [string]::IsNullOrWhiteSpace($SessionId)) {
            $argList.Add("--no-session-persistence")
        }
        if (-not [string]::IsNullOrWhiteSpace($Model)) {
            $argList.Add("--model")
            $argList.Add($Model)
        }
        if (-not [string]::IsNullOrWhiteSpace($SessionId)) {
            $argList.Add("--resume")
            $argList.Add($SessionId)
        }
        foreach ($ea in $ExtraArgs) { $argList.Add($ea) }
        $useStdinPrompt = $true
    }
}

$displayArgs = @($argList | ForEach-Object {
    if (($_ -eq $effectivePrompt -or $_ -eq "--print=$effectivePrompt") -and $_.Length -gt 120) {
        $_.Substring(0, 120) + "...(truncated)"
    } else {
        $_
    }
})

$childGovernanceEnv = @{
    CROSS_AGENT_DEPTH     = "$nextDepth"
    CROSS_AGENT_MAX_DEPTH = "$effectiveMaxDepth"
    CROSS_AGENT_CHAIN     = $nextChain
    CROSS_AGENT_CALLER    = $callerHost
    CROSS_AGENT_MODE      = $Mode
}

$psi = [System.Diagnostics.ProcessStartInfo]::new()
$psi.WorkingDirectory = $resolvedWorkingDir
$psi.UseShellExecute = $false
$psi.RedirectStandardInput = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
$psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
$psi.FileName = $launchSpec.FileName
foreach ($pa in $launchSpec.PrefixArgs) { $psi.ArgumentList.Add($pa) }
foreach ($a in $argList) { $psi.ArgumentList.Add($a) }
Set-FilteredChildEnvironment -StartInfo $psi -CanonicalTarget $canonicalTarget -ExtraEnv $childGovernanceEnv

if ($DryRun) {
    $dryResult = [PSCustomObject]@{
        DryRun             = $true
        Target             = $canonicalTarget
        Caller             = $callerHost
        CallChain          = $nextChain
        NextDepth          = $nextDepth
        EffectiveMaxDepth  = $effectiveMaxDepth
        Mode               = $Mode
        InheritedReadOnly  = $inheritedReadOnly
        WorkingDir         = $resolvedWorkingDir
        Executable         = $resolvedAgent.Executable
        LaunchFileName     = $launchSpec.FileName
        LaunchPrefixArgs   = @($launchSpec.PrefixArgs)
        Source             = $resolvedAgent.Source
        UseStdinPrompt     = $useStdinPrompt
        Arguments          = $displayArgs
        AllowedEnvVarNames = @($psi.Environment.Keys | Sort-Object)
        TimeoutSeconds     = $TimeoutSeconds
        StderrLog          = if ([string]::IsNullOrWhiteSpace($StderrLog)) { $null } else { $StderrLog }
    }
    if ($AsJson) {
        $dryResult | ConvertTo-Json -Depth 4
    } else {
        $dryResult
    }
    return
}

$stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
$proc = [System.Diagnostics.Process]::new()
$proc.StartInfo = $psi

$timedOut = $false
$stdoutText = ""
$stderrText = ""
$exitCode = -1
$stderrLogWriter = $null

try {
    if (-not [string]::IsNullOrWhiteSpace($StderrLog)) {
        $logParent = Split-Path -Path $StderrLog -Parent
        if (-not [string]::IsNullOrWhiteSpace($logParent) -and -not (Test-Path -LiteralPath $logParent)) {
            New-Item -ItemType Directory -Force -Path $logParent | Out-Null
        }
        $logStream = [System.IO.FileStream]::new(
            $StderrLog,
            [System.IO.FileMode]::Create,
            [System.IO.FileAccess]::Write,
            [System.IO.FileShare]::ReadWrite
        )
        $stderrLogWriter = [System.IO.StreamWriter]::new($logStream, [System.Text.UTF8Encoding]::new($false))
        $stderrLogWriter.AutoFlush = $true
    }

    [void]$proc.Start()
    $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
    $stderrTask = $null
    $stderrBuilder = $null

    if ($null -eq $stderrLogWriter) {
        $stderrTask = $proc.StandardError.ReadToEndAsync()
    } else {
        $stderrBuilder = [System.Text.StringBuilder]::new()
    }

    if ($useStdinPrompt) {
        $utf8NoBom = [System.Text.UTF8Encoding]::new($false)
        $writer = [System.IO.StreamWriter]::new($proc.StandardInput.BaseStream, $utf8NoBom)
        $writer.Write($effectivePrompt)
        $writer.Flush()
        $writer.Close()
    } else {
        $proc.StandardInput.Close()
    }

    if ($null -eq $stderrLogWriter) {
        $finished = $proc.WaitForExit($TimeoutSeconds * 1000)
        if (-not $finished) {
            $timedOut = $true
            try { $proc.Kill($true) } catch {}
        }
        $stdoutText = if ($stdoutTask.Wait(3000)) { $stdoutTask.Result } else { "" }
        $stderrText = if ($stderrTask.Wait(3000)) { $stderrTask.Result } else { "" }
    } else {
        $stderrLineTask = $proc.StandardError.ReadLineAsync()
        $deadlineMs = [double]$TimeoutSeconds * 1000.0
        while ($true) {
            if ($stderrLineTask.Wait(200)) {
                $line = $stderrLineTask.Result
                if ($null -eq $line) {
                    break
                }
                [void]$stderrBuilder.AppendLine($line)
                $stderrLogWriter.WriteLine($line)
                $stderrLineTask = $proc.StandardError.ReadLineAsync()
                continue
            }
            if ($stopwatch.Elapsed.TotalMilliseconds -ge $deadlineMs) {
                $timedOut = $true
                try { $proc.Kill($true) } catch {}
                break
            }
            if ($proc.HasExited) {
                if ($stderrLineTask.Wait(3000)) {
                    $line = $stderrLineTask.Result
                    while ($null -ne $line) {
                        [void]$stderrBuilder.AppendLine($line)
                        $stderrLogWriter.WriteLine($line)
                        $nextTask = $proc.StandardError.ReadLineAsync()
                        if (-not $nextTask.Wait(1000)) { break }
                        $line = $nextTask.Result
                    }
                }
                break
            }
        }
        if (-not $timedOut) {
            $remainingMs = [int][Math]::Max(0, $deadlineMs - $stopwatch.Elapsed.TotalMilliseconds)
            if (-not $proc.WaitForExit($remainingMs)) {
                $timedOut = $true
                try { $proc.Kill($true) } catch {}
            }
        }
        $stdoutText = if ($stdoutTask.Wait(3000)) { $stdoutTask.Result } else { "" }
        $stderrText = $stderrBuilder.ToString()
    }

    if (-not $timedOut) {
        $exitCode = $proc.ExitCode
    }
} finally {
    $stopwatch.Stop()
    if ($null -ne $stderrLogWriter) {
        $stderrLogWriter.Dispose()
    }
    $proc.Dispose()
}

$finalOutput = $stdoutText.Trim()
if ($tempOutputFile -and (Test-Path -LiteralPath $tempOutputFile -PathType Leaf)) {
    $lastMsg = (Get-Content -LiteralPath $tempOutputFile -Raw -Encoding utf8)
    if (-not [string]::IsNullOrWhiteSpace($lastMsg) -and $OutputFormat -eq "text") {
        $finalOutput = $lastMsg.Trim()
    }
    Remove-Item -LiteralPath $tempOutputFile -Force -ErrorAction SilentlyContinue
}

if (-not [string]::IsNullOrWhiteSpace($OutputFile)) {
    $outParent = Split-Path -Path $OutputFile -Parent
    if (-not [string]::IsNullOrWhiteSpace($outParent) -and -not (Test-Path -LiteralPath $outParent)) {
        New-Item -ItemType Directory -Force -Path $outParent | Out-Null
    }
    Set-Content -LiteralPath $OutputFile -Value $finalOutput -Encoding utf8NoBOM
}

$stderrTrimmed = $stderrText.Trim()
$stderrTruncated = $false
if (-not [string]::IsNullOrWhiteSpace($StderrLog) -and $stderrTrimmed.Length -gt 8192) {
    $stderrTruncated = $true
    $stderrTrimmed = "[truncated: full stderr saved to $StderrLog]`n" + $stderrTrimmed.Substring($stderrTrimmed.Length - 4096)
}

$result = [PSCustomObject]@{
    Target          = $canonicalTarget
    Caller          = $callerHost
    CallChain       = $nextChain
    Mode            = $Mode
    Model           = if ([string]::IsNullOrWhiteSpace($Model)) { "default" } else { $Model }
    WorkingDir      = $resolvedWorkingDir
    Executable      = $resolvedAgent.Executable
    ExitCode        = $exitCode
    TimedOut        = $timedOut
    Success         = (-not $timedOut -and $exitCode -eq 0)
    DurationSeconds = [Math]::Round($stopwatch.Elapsed.TotalSeconds, 2)
    OutputFile      = if ([string]::IsNullOrWhiteSpace($OutputFile)) { $null } else { $OutputFile }
    StderrLog       = if ([string]::IsNullOrWhiteSpace($StderrLog)) { $null } else { $StderrLog }
    StderrTruncated = $stderrTruncated
    Output          = $finalOutput
    Stderr          = $stderrTrimmed
}

if ($AsJson) {
    $result | ConvertTo-Json -Depth 4
} else {
    $result
}

if (-not $result.Success) {
    exit 1
}
