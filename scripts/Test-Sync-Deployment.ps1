#requires -Version 7.0
$ErrorActionPreference = "Stop"

$syncScript = (Resolve-Path (Join-Path $PSScriptRoot "sync-deployment.ps1")).Path
$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("test-sync-deploy-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null

$passed = 0
$failed = 0

function Invoke-GitStrict {
    param(
        [Parameter(Mandatory)][string]$Repo,
        [Parameter(Mandatory)][string[]]$Args
    )
    $out = & git -c core.quotepath=false -C $Repo @Args 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "git $($Args -join ' ') failed in $Repo : $($out -join "`n")"
    }
    return $out
}

function New-SyncFixture {
    param([Parameter(Mandatory)][string]$CaseName)

    $caseDir = Join-Path $tempRoot $CaseName
    $remoteDir = Join-Path $caseDir "remote.git"
    $srcDir = Join-Path $caseDir "source"
    $depDir = Join-Path $caseDir "deploy"
    New-Item -ItemType Directory -Force -Path $caseDir | Out-Null

    $null = & git init --bare --initial-branch=main $remoteDir 2>&1
    if ($LASTEXITCODE -ne 0) { throw "git init --bare failed" }

    $null = & git clone $remoteDir $srcDir 2>&1
    if ($LASTEXITCODE -ne 0) { throw "git clone source failed" }
    Invoke-GitStrict -Repo $srcDir -Args @("config", "user.name", "Test User") | Out-Null
    Invoke-GitStrict -Repo $srcDir -Args @("config", "user.email", "test@example.com") | Out-Null

    Set-Content -LiteralPath (Join-Path $srcDir "notes.md") -Value "v1" -Encoding utf8NoBOM
    Set-Content -LiteralPath (Join-Path $srcDir "中文说明.md") -Value "初始内容" -Encoding utf8NoBOM
    Invoke-GitStrict -Repo $srcDir -Args @("add", "-A") | Out-Null
    Invoke-GitStrict -Repo $srcDir -Args @("commit", "-m", "init") | Out-Null
    Invoke-GitStrict -Repo $srcDir -Args @("push", "-u", "origin", "main") | Out-Null

    $null = & git clone $remoteDir $depDir 2>&1
    if ($LASTEXITCODE -ne 0) { throw "git clone deploy failed" }
    Invoke-GitStrict -Repo $depDir -Args @("config", "user.name", "Test User") | Out-Null
    Invoke-GitStrict -Repo $depDir -Args @("config", "user.email", "test@example.com") | Out-Null

    return [PSCustomObject]@{
        Remote = $remoteDir
        Source = $srcDir
        Deploy = $depDir
    }
}

function Invoke-SyncScript {
    param(
        [Parameter(Mandatory)][string]$SourceRepo,
        [Parameter(Mandatory)][string]$DeploymentClone,
        [switch]$RestoreIdentical
    )
    $pwsh = (Get-Process -Id $PID).Path
    $psi = [System.Diagnostics.ProcessStartInfo]::new()
    $psi.FileName = $pwsh
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.ArgumentList.Add("-NoProfile")
    $psi.ArgumentList.Add("-File")
    $psi.ArgumentList.Add($syncScript)
    $psi.ArgumentList.Add("-SourceRepo")
    $psi.ArgumentList.Add($SourceRepo)
    $psi.ArgumentList.Add("-DeploymentClone")
    $psi.ArgumentList.Add($DeploymentClone)
    if ($RestoreIdentical) { $psi.ArgumentList.Add("-RestoreIdentical") }

    $proc = [System.Diagnostics.Process]::new()
    $proc.StartInfo = $psi
    try {
        [void]$proc.Start()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(15000)) {
            try { $proc.Kill($true) } catch {}
            throw "sync-deployment.ps1 timed out"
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
    Assert-Test "P1-3: differing Chinese filename in deployment clone is NOT misjudged as identical" {
        $fx = New-SyncFixture -CaseName "chinese-diff"
        Set-Content -LiteralPath (Join-Path $fx.Source "中文说明.md") -Value "远端更新" -Encoding utf8NoBOM
        Invoke-GitStrict -Repo $fx.Source -Args @("add", "-A") | Out-Null
        Invoke-GitStrict -Repo $fx.Source -Args @("commit", "-m", "update zh") | Out-Null
        Invoke-GitStrict -Repo $fx.Source -Args @("push") | Out-Null

        # Modify Chinese file differently in deployment clone
        Set-Content -LiteralPath (Join-Path $fx.Deploy "中文说明.md") -Value "部署目录本地魔改" -Encoding utf8NoBOM

        $res = Invoke-SyncScript -SourceRepo $fx.Source -DeploymentClone $fx.Deploy -RestoreIdentical
        if ($res.ExitCode -eq 0) { throw "Expected differing Chinese file to abort sync" }
        if ($res.StdErr -notmatch "Aborted without modifying deployment clone") {
            throw "Unexpected error: $($res.StdErr)"
        }
        $preserved = (Get-Content -LiteralPath (Join-Path $fx.Deploy "中文说明.md") -Raw -Encoding utf8).Trim()
        if ($preserved -ne "部署目录本地魔改") {
            throw "Local change in deployment clone was overwritten!"
        }
    }

    Assert-Test "P1-3: staged rename differing from source aborts without modifying deployment clone" {
        $fx = New-SyncFixture -CaseName "rename-diff"
        Invoke-GitStrict -Repo $fx.Deploy -Args @("mv", "notes.md", "local-renamed.md") | Out-Null

        $res = Invoke-SyncScript -SourceRepo $fx.Source -DeploymentClone $fx.Deploy -RestoreIdentical
        if ($res.ExitCode -eq 0) { throw "Expected differing staged rename to abort sync" }
        if ($res.StdErr -notmatch "Aborted without modifying deployment clone") {
            throw "Unexpected error: $($res.StdErr)"
        }
        if (-not (Test-Path -LiteralPath (Join-Path $fx.Deploy "local-renamed.md"))) {
            throw "Renamed file was unexpectedly removed!"
        }
    }

    Assert-Test "P1-3: staged rename identical to pushed source restores cleanly with -RestoreIdentical" {
        $fx = New-SyncFixture -CaseName "rename-identical"
        Invoke-GitStrict -Repo $fx.Source -Args @("mv", "notes.md", "重命名文档.md") | Out-Null
        Invoke-GitStrict -Repo $fx.Source -Args @("commit", "-m", "rename to zh") | Out-Null
        Invoke-GitStrict -Repo $fx.Source -Args @("push") | Out-Null

        # Same rename staged locally in deployment clone before pull
        Invoke-GitStrict -Repo $fx.Deploy -Args @("mv", "notes.md", "重命名文档.md") | Out-Null

        $res = Invoke-SyncScript -SourceRepo $fx.Source -DeploymentClone $fx.Deploy -RestoreIdentical
        if ($res.ExitCode -ne 0) {
            throw "Expected identical rename restore+pull to succeed: $($res.StdErr)`n$($res.StdOut)"
        }
        if (-not (Test-Path -LiteralPath (Join-Path $fx.Deploy "重命名文档.md"))) {
            throw "Renamed file missing after fast-forward"
        }
        $statusAfter = Invoke-GitStrict -Repo $fx.Deploy -Args @("status", "--porcelain=v1")
        if ($statusAfter) { throw "Deployment clone not clean after sync: $statusAfter" }
    }

    Assert-Test "P1-3: clean fast-forward with Chinese filename works end-to-end" {
        $fx = New-SyncFixture -CaseName "clean-ff"
        Set-Content -LiteralPath (Join-Path $fx.Source "新文件_中文.md") -Value "内容" -Encoding utf8NoBOM
        Invoke-GitStrict -Repo $fx.Source -Args @("add", "-A") | Out-Null
        Invoke-GitStrict -Repo $fx.Source -Args @("commit", "-m", "add zh file") | Out-Null
        Invoke-GitStrict -Repo $fx.Source -Args @("push") | Out-Null

        $res = Invoke-SyncScript -SourceRepo $fx.Source -DeploymentClone $fx.Deploy
        if ($res.ExitCode -ne 0) {
            throw "Expected clean sync to succeed: $($res.StdErr)`n$($res.StdOut)"
        }
        if (-not (Test-Path -LiteralPath (Join-Path $fx.Deploy "新文件_中文.md"))) {
            throw "New Chinese file missing after fast-forward"
        }
    }
} finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Output "Summary: $passed passed, $failed failed."
if ($failed -gt 0) {
    exit 1
}
