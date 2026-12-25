#requires -Version 7.0
$ErrorActionPreference = "Stop"

$validator = (Resolve-Path (Join-Path $PSScriptRoot "validate-skills.ps1")).Path
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("test-validate-skills-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null

$passed = 0
$failed = 0

function Invoke-Validator {
    param(
        [Parameter(Mandatory)][string]$RootPath,
        [switch]$SkipScriptSyntax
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
    $psi.ArgumentList.Add($validator)
    $psi.ArgumentList.Add("-Root")
    $psi.ArgumentList.Add($RootPath)
    if ($SkipScriptSyntax) { $psi.ArgumentList.Add("-SkipScriptSyntax") }

    $proc = [System.Diagnostics.Process]::new()
    $proc.StartInfo = $psi
    try {
        [void]$proc.Start()
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(30000)) {
            try { $proc.Kill($true) } catch {}
            throw "validate-skills.ps1 timed out"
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

function New-SkillFixture {
    param(
        [Parameter(Mandatory)][string]$CaseName,
        [Parameter(Mandatory)][string]$SkillMdContent
    )
    $dir = Join-Path $tempRoot $CaseName
    $skillDir = Join-Path $dir "demo-skill"
    New-Item -ItemType Directory -Force -Path $skillDir | Out-Null
    [System.IO.File]::WriteAllText((Join-Path $skillDir "SKILL.md"), $SkillMdContent, [System.Text.UTF8Encoding]::new($false))
    [System.IO.File]::WriteAllText(
        (Join-Path $dir "SKILLS.md"),
        "# Inventory`n`n- ``demo-skill`` - Demo skill.`n",
        [System.Text.UTF8Encoding]::new($false)
    )
    return $dir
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
    Assert-Test "Rejects unquoted colon mapping indicator in frontmatter description" {
        $fx = New-SkillFixture -CaseName "unquoted-colon" -SkillMdContent @"
---
name: demo-skill
description: Produce structured output: Mode A or Mode B.
---

# Demo
"@
        $res = Invoke-Validator -RootPath $fx -SkipScriptSyntax
        if ($res.ExitCode -eq 0) { throw "Expected failure for unquoted ': ' in description" }
        if ($res.StdOut -notmatch "unquoted ':' mapping indicator") {
            throw "Unexpected output: $($res.StdOut)"
        }
    }

    Assert-Test "Accepts double-quoted description containing colon" {
        $fx = New-SkillFixture -CaseName "quoted-colon" -SkillMdContent @"
---
name: demo-skill
description: "Produce structured output: Mode A or Mode B."
---

# Demo
"@
        $res = Invoke-Validator -RootPath $fx -SkipScriptSyntax
        if ($res.ExitCode -ne 0) { throw "Expected valid quoted description to pass: $($res.StdOut) $($res.StdErr)" }
    }

    Assert-Test "Rejects broken relative Markdown link in SKILL.md" {
        $fx = New-SkillFixture -CaseName "broken-link" -SkillMdContent @"
---
name: demo-skill
description: Demo skill for broken link check.
---

# Demo

See [missing guide](references/does-not-exist.md).
"@
        $res = Invoke-Validator -RootPath $fx -SkipScriptSyntax
        if ($res.ExitCode -eq 0) { throw "Expected broken relative link to fail" }
        if ($res.StdOut -notmatch "broken relative link") {
            throw "Unexpected output: $($res.StdOut)"
        }
    }

    Assert-Test "Rejects missing backticked local script reference in SKILL.md" {
        $fx = New-SkillFixture -CaseName "missing-script-ref" -SkillMdContent @"
---
name: demo-skill
description: Demo skill for missing script ref check.
---

# Demo

Run ``scripts/nonexistent.ps1`` to check.
"@
        $res = Invoke-Validator -RootPath $fx -SkipScriptSyntax
        if ($res.ExitCode -eq 0) { throw "Expected missing local script ref to fail" }
        if ($res.StdOut -notmatch "referenced local path not found") {
            throw "Unexpected output: $($res.StdOut)"
        }
    }

    Assert-Test "Rejects broken PSScriptRoot command example in SKILL.md" {
        $fx = New-SkillFixture -CaseName "psscriptroot-cmd" -SkillMdContent @"
---
name: demo-skill
description: Demo skill for PSScriptRoot check.
---

# Demo

``````powershell
& "`$PSScriptRoot\scripts\run.ps1"
``````
"@
        $res = Invoke-Validator -RootPath $fx -SkipScriptSyntax
        if ($res.ExitCode -eq 0) { throw "Expected PSScriptRoot example to fail" }
        if ($res.StdOut -notmatch "avoid \`$PSScriptRoot") {
            throw "Unexpected output: $($res.StdOut)"
        }
    }

    Assert-Test "Rejects PowerShell syntax error and invalid JSON inside skill" {
        $fx = New-SkillFixture -CaseName "bad-script-json" -SkillMdContent @"
---
name: demo-skill
description: Demo skill for syntax check.
---

# Demo
"@
        $scriptsDir = Join-Path $fx "demo-skill/scripts"
        $schemasDir = Join-Path $fx "demo-skill/schemas"
        New-Item -ItemType Directory -Force -Path $scriptsDir, $schemasDir | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $scriptsDir "broken.ps1"), "function Foo {`n  if (`$true) {`n", [System.Text.UTF8Encoding]::new($false))
        [System.IO.File]::WriteAllText((Join-Path $schemasDir "bad.json"), '{"a": [1, 2,}', [System.Text.UTF8Encoding]::new($false))

        $res = Invoke-Validator -RootPath $fx
        if ($res.ExitCode -eq 0) { throw "Expected broken script/JSON to fail" }
        if ($res.StdOut -notmatch "PowerShell syntax error" -or $res.StdOut -notmatch "invalid JSON") {
            throw "Expected both PS1 and JSON syntax errors, got: $($res.StdOut)"
        }
    }

    Assert-Test "Passes full validation on real repository root" {
        $res = Invoke-Validator -RootPath $repoRoot
        if ($res.ExitCode -ne 0) {
            throw "Expected real repo to pass validation: $($res.StdOut) $($res.StdErr)"
        }
    }
} finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Output "Summary: $passed passed, $failed failed."
if ($failed -gt 0) {
    exit 1
}
