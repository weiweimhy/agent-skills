#requires -Version 7.0
$ErrorActionPreference = "Stop"

$scriptPath = (Resolve-Path (Join-Path $PSScriptRoot "Invoke-CrossAgent.ps1")).Path
$nodeCmd = Get-Command -Name "node" -CommandType Application -ErrorAction Stop | Select-Object -First 1
$nodeExe = $nodeCmd.Source

$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("test-cross-agent-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null

$passed = 0
$failed = 0

function Invoke-CrossAgentIsolated {
    param(
        [Parameter(Mandatory)][string[]]$ScriptArgs,
        [hashtable]$EnvOverrides = @{},
        [string[]]$EnvRemove = @()
    )

    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = (Get-Process -Id $PID).Path
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.ArgumentList.Add("-NoProfile")
    $psi.ArgumentList.Add("-File")
    $psi.ArgumentList.Add($scriptPath)
    foreach ($a in $ScriptArgs) { $psi.ArgumentList.Add($a) }

    # Clean ambient host/cross-agent env vars for deterministic tests
    foreach ($k in @(
        "CROSS_AGENT_DEPTH", "CROSS_AGENT_MAX_DEPTH", "CROSS_AGENT_CHAIN",
        "CROSS_AGENT_CALLER", "CROSS_AGENT_MODE", "ROADMAP_RUNNER_ACTIVE",
        "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_AGENT",
        "CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_MANAGED_BY_NPM",
        "WORKBUDDY_SESSION_ID", "CODEBUDDY_SESSION_ID", "WORKBUDDY_HOME",
        "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
        "CROSS_AGENT_CODEX_BIN", "CROSS_AGENT_ANTIGRAVITY_BIN",
        "CROSS_AGENT_WORKBUDDY_BIN", "CROSS_AGENT_CLAUDE_BIN"
    )) {
        [void]$psi.Environment.Remove($k)
    }
    foreach ($k in $EnvRemove) {
        [void]$psi.Environment.Remove($k)
    }
    foreach ($kv in $EnvOverrides.GetEnumerator()) {
        $psi.Environment[$kv.Key] = [string]$kv.Value
    }

    $proc = [System.Diagnostics.Process]::new()
    $proc.StartInfo = $psi
    try {
        [void]$proc.Start()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(15000)) {
            try { $proc.Kill($true) } catch {}
            throw "Isolated pwsh test timed out"
        }
        return [PSCustomObject]@{
            ExitCode = $proc.ExitCode
            StdOut   = $outTask.Result
            StdErr   = $errTask.Result
        }
    } finally {
        $proc.Dispose()
    }
}

function Assert-Test {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][scriptblock]$Body
    )
    try {
        & $Body
        $script:passed += 1
        Write-Output "[PASS] $Name"
    } catch {
        $script:failed += 1
        Write-Output "[FAIL] $Name : $($_.Exception.Message)"
    }
}

try {
    # Prepare mock Node.js CLI and npm-style .cmd shim + unresolvable .cmd shim
    $mockJs = Join-Path $tempRoot "mock-cli.js"
    $mockJsCode = @'
const fs = require("node:fs");
const chunks = [];
process.stdin.on("data", (c) => chunks.push(c));
process.stdin.on("end", () => {
  const stdinText = Buffer.concat(chunks).toString("utf8");
  const payload = {
    argv: process.argv.slice(2),
    stdin: stdinText,
    envKeys: Object.keys(process.env).sort(),
    governance: {
      depth: process.env.CROSS_AGENT_DEPTH || null,
      maxDepth: process.env.CROSS_AGENT_MAX_DEPTH || null,
      chain: process.env.CROSS_AGENT_CHAIN || null,
      mode: process.env.CROSS_AGENT_MODE || null
    }
  };
  process.stdout.write(JSON.stringify(payload));
});
'@
    Set-Content -LiteralPath $mockJs -Value $mockJsCode -Encoding utf8NoBOM

    $npmShim = Join-Path $tempRoot "agy.cmd"
    $npmShimCode = @"
@ECHO off
SET dp0=%~dp0
"node" "%dp0%\mock-cli.js" %*
"@
    Set-Content -LiteralPath $npmShim -Value $npmShimCode -Encoding ascii

    $wbShim = Join-Path $tempRoot "codebuddy.cmd"
    $wbShimCode = @"
@ECHO off
"node" "%~dp0mock-cli.js" %*
"@
    Set-Content -LiteralPath $wbShim -Value $wbShimCode -Encoding ascii

    $badCmd = Join-Path $tempRoot "unsafe-wrapper.cmd"
    Set-Content -LiteralPath $badCmd -Value "@echo off`r`necho should never run" -Encoding ascii

    # Fake codex binary + companion host for DryRun / guard tests ONLY (never executed)
    $fakeCodex = Join-Path $tempRoot "codex.exe"
    $fakeCodexHost = Join-Path $tempRoot "codex-code-mode-host.exe"
    Set-Content -LiteralPath $fakeCodex -Value "placeholder" -Encoding ascii
    Set-Content -LiteralPath $fakeCodexHost -Value "placeholder" -Encoding ascii

    $markerFile = Join-Path $tempRoot "cmd-injection-marker.txt"
    $dangerousPrompt = "Line1 & echo INJECTED > `"$markerFile`" | whoami`nLine2 %TEMP% `"quoted`" && exit 99"

    Assert-Test "P0-1: npm .cmd shim unwraps directly to node without cmd.exe and delivers multiline antigravity prompt via stdin" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "codex", "-WorkingDir", $tempRoot,
            "-Prompt", $dangerousPrompt, "-RawPrompt", "-AsJson"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
            GH_TOKEN                    = "dummy-gh-secret"
            OPENAI_API_KEY              = "dummy-openai-secret"
            ANTHROPIC_API_KEY           = "dummy-anthropic-secret"
            AWS_SECRET_ACCESS_KEY       = "dummy-aws-secret"
        }
        if ($res.ExitCode -ne 0) { throw "Unexpected exit $($res.ExitCode): $($res.StdErr)" }
        if (Test-Path -LiteralPath $markerFile) { throw "Command injection marker file was created!" }

        $outer = $res.StdOut | ConvertFrom-Json
        if (-not $outer.Success) { throw "Invocation failed: $($outer.Stderr)" }
        $inner = $outer.Output | ConvertFrom-Json
        if ($inner.stdin -ne $dangerousPrompt) {
            throw "Multiline/metachar prompt mismatch via stdin: got '$($inner.stdin)'"
        }
        foreach ($arg in $inner.argv) {
            if ($arg -like "--print=*") { throw "antigravity should not pass prompt via --print=..." }
        }
        foreach ($forbiddenKey in @("GH_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY")) {
            if ($inner.envKeys -contains $forbiddenKey) {
                throw "Sensitive env var leaked to child process: $forbiddenKey"
            }
        }
        if ($inner.governance.depth -ne "1" -or $inner.governance.maxDepth -ne "1" -or $inner.governance.mode -ne "read-only") {
            throw "Governance env vars not propagated correctly: $($inner.governance | ConvertTo-Json -Compress)"
        }
    }

    Assert-Test "P0-1: workbuddy .cmd shim (%~dp0 without trailing slash) passes multiline/metachar prompt directly without cmd.exe" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "workbuddy", "-Caller", "codex", "-WorkingDir", $tempRoot,
            "-Prompt", $dangerousPrompt, "-RawPrompt", "-AsJson"
        ) -EnvOverrides @{
            CROSS_AGENT_WORKBUDDY_BIN = $wbShim
        }
        if ($res.ExitCode -ne 0) { throw "Unexpected exit $($res.ExitCode): $($res.StdErr)" }
        if (Test-Path -LiteralPath $markerFile) { throw "Command injection marker file was created!" }

        $outer = $res.StdOut | ConvertFrom-Json
        $inner = $outer.Output | ConvertFrom-Json
        $pIdx = [array]::IndexOf($inner.argv, "-p")
        if ($pIdx -lt 0 -or $inner.argv[$pIdx + 1] -ne $dangerousPrompt) {
            throw "workbuddy direct arg prompt mismatch: $($inner.argv | ConvertTo-Json -Compress)"
        }
    }

    Assert-Test "P0-1: unresolvable .cmd wrapper is refused instead of falling back to cmd.exe" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "codex", "-WorkingDir", $tempRoot,
            "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $badCmd
        }
        if ($res.ExitCode -eq 0) { throw "Expected unresolvable .cmd wrapper to be blocked" }
        if ($res.StdErr -notmatch "Refusing to execute batch wrapper") {
            throw "Unexpected error message: $($res.StdErr)"
        }
    }

    Assert-Test "P0-4: inherited CROSS_AGENT_MODE=read-only blocks -Mode workspace-write" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "codex", "-Mode", "workspace-write",
            "-WorkingDir", $tempRoot, "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
            CROSS_AGENT_MODE            = "read-only"
        }
        if ($res.ExitCode -eq 0) { throw "Expected read-only escalation to be blocked" }
        if ($res.StdErr -notmatch "Read-only escalation blocked") {
            throw "Unexpected error: $($res.StdErr)"
        }
    }

    Assert-Test "P0-4: inherited CODEX_SANDBOX=read-only blocks -Mode workspace-write" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Mode", "workspace-write",
            "-WorkingDir", $tempRoot, "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
            CODEX_SANDBOX               = "read-only"
        }
        if ($res.ExitCode -eq 0) { throw "Expected CODEX_SANDBOX=read-only escalation to be blocked" }
        if ($res.StdErr -notmatch "Read-only escalation blocked") {
            throw "Unexpected error: $($res.StdErr)"
        }
    }

    Assert-Test "P0-4: codex exec resume is hard-blocked in default read-only mode" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "codex", "-Caller", "antigravity", "-SessionId", "sess-123",
            "-WorkingDir", $tempRoot, "-Prompt", "review", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_CODEX_BIN = $fakeCodex
        }
        if ($res.ExitCode -eq 0) { throw "Expected codex resume in read-only mode to be blocked" }
        if ($res.StdErr -notmatch "Codex resume blocked in read-only mode") {
            throw "Unexpected error: $($res.StdErr)"
        }
    }

    Assert-Test "P0-4: read-only mode rejects sandbox override flags in -ExtraArgs" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "codex", "-Mode", "read-only",
            "-WorkingDir", $tempRoot, "-Prompt", "hello", "-ExtraArgs", "--mode=accept-edits", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
        }
        if ($res.ExitCode -eq 0) { throw "Expected ExtraArgs sandbox override to be blocked" }
        if ($res.StdErr -notmatch "Read-only sandbox override blocked") {
            throw "Unexpected error: $($res.StdErr)"
        }
    }

    Assert-Test "P1-1: non-numeric or negative CROSS_AGENT_DEPTH fails closed" {
        foreach ($badDepth in @("abc", "-1")) {
            $res = Invoke-CrossAgentIsolated -ScriptArgs @(
                "-Target", "antigravity", "-Caller", "codex", "-WorkingDir", $tempRoot,
                "-Prompt", "hello", "-DryRun"
            ) -EnvOverrides @{
                CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
                CROSS_AGENT_DEPTH           = $badDepth
            }
            if ($res.ExitCode -eq 0) { throw "Expected invalid depth '$badDepth' to fail closed" }
            if ($res.StdErr -notmatch "failed closed") {
                throw "Unexpected error for depth '$badDepth': $($res.StdErr)"
            }
        }
    }

    Assert-Test "P1-1: nested child cannot bypass depth limit with -MaxDepth 5 or -AllowLoop" {
        $res1 = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "workbuddy", "-Caller", "antigravity", "-MaxDepth", "5",
            "-WorkingDir", $tempRoot, "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_WORKBUDDY_BIN = $wbShim
            CROSS_AGENT_DEPTH         = "1"
            CROSS_AGENT_CHAIN         = "codex->antigravity"
        }
        if ($res1.ExitCode -eq 0) { throw "Expected nested -MaxDepth 5 to be blocked" }
        if ($res1.StdErr -notmatch "Cross-agent recursion blocked") {
            throw "Unexpected error: $($res1.StdErr)"
        }

        $res2 = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "codex", "-AllowLoop", "-WorkingDir", $tempRoot,
            "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_CODEX_BIN = $fakeCodex
            CROSS_AGENT_DEPTH     = "1"
            CROSS_AGENT_MAX_DEPTH = "2"
            CROSS_AGENT_CHAIN     = "codex->antigravity"
        }
        if ($res2.ExitCode -eq 0) { throw "Expected nested -AllowLoop to be blocked" }
    }

    Assert-Test "P1-1: caller spoofing (-Caller fake) cannot bypass self-invocation detection" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "fake", "-WorkingDir", $tempRoot,
            "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
            ANTIGRAVITY_AGENT           = "1"
        }
        if ($res.ExitCode -eq 0) { throw "Expected caller spoofing self-invocation to be blocked" }
        if ($res.StdErr -notmatch "Self-invocation blocked") {
            throw "Unexpected error: $($res.StdErr)"
        }
    }

    Assert-Test "P1-1: ROADMAP_RUNNER_ACTIVE=1 hard-blocks invocation even with -RawPrompt" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "codex", "-RawPrompt",
            "-WorkingDir", $tempRoot, "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
            ROADMAP_RUNNER_ACTIVE       = "1"
        }
        if ($res.ExitCode -eq 0) { throw "Expected ROADMAP_RUNNER_ACTIVE=1 to be hard-blocked" }
        if ($res.StdErr -notmatch "ROADMAP_RUNNER_ACTIVE=1") {
            throw "Unexpected error: $($res.StdErr)"
        }
    }

    Assert-Test "P1-New-1: read-only mode blocks short (-s/-c/-p) and equivalent escalation flags in -ExtraArgs" {
        $runnerScript = Join-Path $tempRoot "run-extra-args-cases.ps1"
        $runnerCode = @'
param(
    [Parameter(Mandatory)][string]$TargetScript,
    [Parameter(Mandatory)][string]$WorkDir
)
$ErrorActionPreference = "Stop"

$blockedCases = @(
    ,@("--sandbox", "workspace-write")
    ,@("--sandbox=workspace-write")
    ,@("-s", "workspace-write")
    ,@("-s=workspace-write")
    ,@("-sworkspace-write")
    ,@("--full-auto")
    ,@("--approve-for-me")
    ,@("--dangerously-bypass-approvals-and-sandbox")
    ,@("--dangerously-bypass-hook-trust")
    ,@("--trust")
    ,@("--config", 'sandbox_mode="danger-full-access"')
    ,@("--config=sandbox_mode=danger-full-access")
    ,@("-c", 'sandbox_mode="danger-full-access"')
    ,@("-c=sandbox_mode=danger-full-access")
    ,@("-csandbox_mode=danger-full-access")
    ,@("--profile", "dev")
    ,@("--profile=dev")
    ,@("-p", "dev")
    ,@("-p=dev")
    ,@("-pdev")
    ,@("--add-dir", ".")
    ,@("--add-dir=.")
    ,@("--mode", "accept-edits")
    ,@("--mode=accept-edits")
    ,@("--permission-mode", "acceptEdits")
    ,@("--permission-mode=acceptEdits")
    ,@("--dangerously-skip-permissions")
    ,@("--allow-dangerously-skip-permissions")
    ,@("--settings", "custom.json")
    ,@("--settings=custom.json")
)

foreach ($extra in $blockedCases) {
    $blocked = $false
    try {
        $null = & $TargetScript -Target codex -Caller antigravity -Mode read-only `
            -WorkingDir $WorkDir -Prompt "hello" -ExtraArgs $extra -DryRun
    } catch {
        if ($_.Exception.Message -match "Read-only sandbox override blocked") {
            $blocked = $true
        } else {
            throw "Unexpected error for [$($extra -join ' ')]: $($_.Exception.Message)"
        }
    }
    if (-not $blocked) {
        throw "Expected ExtraArgs [$($extra -join ' ')] to be blocked in read-only mode"
    }
}

# Verify benign flag in -ExtraArgs is still allowed in read-only mode
$dryOut = & $TargetScript -Target codex -Caller antigravity -Mode read-only `
    -WorkingDir $WorkDir -Prompt "hello" -ExtraArgs @("--color", "never") -DryRun -AsJson
$dryObj = $dryOut | ConvertFrom-Json
if (-not $dryObj.DryRun) {
    throw "Expected benign -ExtraArgs @('--color', 'never') to succeed in DryRun"
}
'@
        Set-Content -LiteralPath $runnerScript -Value $runnerCode -Encoding utf8NoBOM

        $psi = [System.Diagnostics.ProcessStartInfo]::new()
        $psi.FileName = (Get-Process -Id $PID).Path
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
        $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
        $psi.ArgumentList.Add("-NoProfile")
        $psi.ArgumentList.Add("-File")
        $psi.ArgumentList.Add($runnerScript)
        $psi.ArgumentList.Add("-TargetScript")
        $psi.ArgumentList.Add($scriptPath)
        $psi.ArgumentList.Add("-WorkDir")
        $psi.ArgumentList.Add($tempRoot)

        foreach ($k in @(
            "CROSS_AGENT_DEPTH", "CROSS_AGENT_MAX_DEPTH", "CROSS_AGENT_CHAIN",
            "CROSS_AGENT_CALLER", "CROSS_AGENT_MODE", "ROADMAP_RUNNER_ACTIVE",
            "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_AGENT",
            "CODEX_THREAD_ID", "CODEX_SANDBOX", "CODEX_MANAGED_BY_NPM",
            "WORKBUDDY_SESSION_ID", "CODEBUDDY_SESSION_ID", "WORKBUDDY_HOME",
            "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
            "CROSS_AGENT_CODEX_BIN", "CROSS_AGENT_ANTIGRAVITY_BIN",
            "CROSS_AGENT_WORKBUDDY_BIN", "CROSS_AGENT_CLAUDE_BIN"
        )) {
            [void]$psi.Environment.Remove($k)
        }
        $psi.Environment["CROSS_AGENT_CODEX_BIN"] = $fakeCodex

        $proc = [System.Diagnostics.Process]::new()
        $proc.StartInfo = $psi
        try {
            [void]$proc.Start()
            $outTask = $proc.StandardOutput.ReadToEndAsync()
            $errTask = $proc.StandardError.ReadToEndAsync()
            if (-not $proc.WaitForExit(15000)) {
                try { $proc.Kill($true) } catch {}
                throw "ExtraArgs regression runner timed out"
            }
            if ($proc.ExitCode -ne 0) {
                throw "ExtraArgs regression runner failed (exit $($proc.ExitCode)): $($errTask.Result)"
            }
        } finally {
            $proc.Dispose()
        }
    }

    Assert-Test "P1-New-2: .cmd shim unwrapping blocks path traversal (..\outside.exe, ..\mock-cli.js, %VAR%, drive prefix)" {
        $subDir = Join-Path $tempRoot "sub"
        $sub2Dir = Join-Path $tempRoot "sub2"
        New-Item -ItemType Directory -Force -Path $subDir, $sub2Dir | Out-Null

        $outsideExe = Join-Path $tempRoot "outside.exe"
        $sub2Exe = Join-Path $sub2Dir "evil.exe"
        Set-Content -LiteralPath $outsideExe -Value "placeholder" -Encoding ascii
        Set-Content -LiteralPath $sub2Exe -Value "placeholder" -Encoding ascii

        $evilCmds = @(
            @{ Name = "evil-traversal.cmd"; Content = "@echo off`r`n`"%~dp0\..\outside.exe`" %*" },
            @{ Name = "evil-sibling-prefix.cmd"; Content = "@echo off`r`n`"%~dp0\..\sub2\evil.exe`" %*" },
            @{ Name = "evil-js-traversal.cmd"; Content = "@echo off`r`n`"node`" `"%~dp0\..\mock-cli.js`" %*" },
            @{ Name = "evil-env-var.cmd"; Content = "@echo off`r`n`"%~dp0\%TEMP%\outside.exe`" %*" },
            @{ Name = "evil-drive.cmd"; Content = "@echo off`r`n`"%~dp0\C:\Windows\System32\cmd.exe`" %*" }
        )

        foreach ($item in $evilCmds) {
            $cmdFile = Join-Path $subDir $item.Name
            Set-Content -LiteralPath $cmdFile -Value $item.Content -Encoding ascii
            $res = Invoke-CrossAgentIsolated -ScriptArgs @(
                "-Target", "antigravity", "-Caller", "codex", "-WorkingDir", $tempRoot,
                "-Prompt", "hello", "-DryRun"
            ) -EnvOverrides @{
                CROSS_AGENT_ANTIGRAVITY_BIN = $cmdFile
            }
            if ($res.ExitCode -eq 0) {
                throw "Expected traversal/unsafe shim '$($item.Name)' to be blocked, got stdout: $($res.StdOut)"
            }
            if ($res.StdErr -notmatch "Refusing to execute batch wrapper") {
                throw "Unexpected error for '$($item.Name)': $($res.StdErr)"
            }
        }
    }

    Assert-Test "P1-New-2: npm shim with IF EXIST %dp0%\node.exe and no JS match fails closed; valid exe execution line still unwraps" {
        $shimDir = Join-Path $tempRoot "shim-node"
        $binDir = Join-Path $shimDir "bin"
        New-Item -ItemType Directory -Force -Path $binDir | Out-Null

        $fakeNode = Join-Path $shimDir "node.exe"
        $noExtCli = Join-Path $shimDir "cli"
        $validToolExe = Join-Path $binDir "real-tool.exe"
        Set-Content -LiteralPath $fakeNode -Value "placeholder" -Encoding ascii
        Set-Content -LiteralPath $noExtCli -Value "placeholder" -Encoding ascii
        Set-Content -LiteralPath $validToolExe -Value "placeholder" -Encoding ascii

        $npmNoExtCmd = Join-Path $shimDir "npm-noext.cmd"
        $npmNoExtCode = @"
@ECHO off
SET dp0=%~dp0
IF EXIST "%dp0%\node.exe" (
  SET "_prog=%dp0%\node.exe"
) ELSE (
  SET "_prog=node"
)
"%_prog%" "%dp0%\cli" %*
"@
        Set-Content -LiteralPath $npmNoExtCmd -Value $npmNoExtCode -Encoding ascii

        $npmDirectNodeCmd = Join-Path $shimDir "npm-direct-node.cmd"
        $npmDirectNodeCode = @"
@IF EXIST "%~dp0\node.exe" (
  "%~dp0\node.exe" "%~dp0\cli" %*
) ELSE (
  node "%~dp0\cli" %*
)
"@
        Set-Content -LiteralPath $npmDirectNodeCmd -Value $npmDirectNodeCode -Encoding ascii

        $ifExistOnlyCmd = Join-Path $shimDir "if-exist-only.cmd"
        $ifExistOnlyCode = @"
@ECHO off
SET dp0=%~dp0
IF EXIST "%dp0%\bin\real-tool.exe" (
  echo found
)
"@
        Set-Content -LiteralPath $ifExistOnlyCmd -Value $ifExistOnlyCode -Encoding ascii

        foreach ($blockedCmd in @($npmNoExtCmd, $npmDirectNodeCmd, $ifExistOnlyCmd)) {
            $res = Invoke-CrossAgentIsolated -ScriptArgs @(
                "-Target", "antigravity", "-Caller", "codex", "-WorkingDir", $tempRoot,
                "-Prompt", "hello", "-DryRun"
            ) -EnvOverrides @{
                CROSS_AGENT_ANTIGRAVITY_BIN = $blockedCmd
            }
            if ($res.ExitCode -eq 0) {
                throw "Expected '$blockedCmd' to fail closed, got stdout: $($res.StdOut)"
            }
            if ($res.StdErr -notmatch "Refusing to execute batch wrapper") {
                throw "Unexpected error for '$blockedCmd': $($res.StdErr)"
            }
        }

        $validExeCmd = Join-Path $shimDir "valid-exe-shim.cmd"
        $validExeCode = @"
@ECHO off
SET dp0=%~dp0
IF EXIST "%dp0%\node.exe" (
  REM ignore node.exe check
)
"%dp0%\bin\real-tool.exe" %*
"@
        Set-Content -LiteralPath $validExeCmd -Value $validExeCode -Encoding ascii

        $okRes = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "codex", "-WorkingDir", $tempRoot,
            "-Prompt", "hello", "-DryRun", "-AsJson"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $validExeCmd
        }
        if ($okRes.ExitCode -ne 0) {
            throw "Expected valid exe shim to unwrap cleanly: $($okRes.StdErr)"
        }
        $dryObj = $okRes.StdOut | ConvertFrom-Json
        $expectedToolPath = (Resolve-Path -LiteralPath $validToolExe).Path
        if ($dryObj.LaunchFileName -ne $expectedToolPath) {
            throw "Expected LaunchFileName '$expectedToolPath', got '$($dryObj.LaunchFileName)'"
        }
    }

    Assert-Test "P1-1: -Effort rejects arbitrary injected values outside ValidateSet" {
        $res = Invoke-CrossAgentIsolated -ScriptArgs @(
            "-Target", "antigravity", "-Caller", "codex", "-Effort", 'high";evil=1',
            "-WorkingDir", $tempRoot, "-Prompt", "hello", "-DryRun"
        ) -EnvOverrides @{
            CROSS_AGENT_ANTIGRAVITY_BIN = $npmShim
        }
        if ($res.ExitCode -eq 0) { throw "Expected invalid -Effort to be rejected" }
    }
} finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Output "Summary: $passed passed, $failed failed."
if ($failed -gt 0) {
    exit 1
}
