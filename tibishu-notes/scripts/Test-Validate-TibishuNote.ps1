[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$validator = Join-Path $PSScriptRoot "Validate-TibishuNote.ps1"
$tempDir = Join-Path ([System.IO.Path]::GetTempPath()) "tibishu-validate-test-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Path $tempDir | Out-Null

try {
    $validNote = Join-Path $tempDir "valid.md"
    Set-Content -LiteralPath $validNote -Encoding utf8 -Value @'
---
title: "有效测试笔记"
description: ""
date: "2026-11-26"
image: ""
hidden: false
draft: false
categories: []
tags: []
---

# 有效测试笔记

正文内容。

```bash
# code comment should not count as H1
echo ok
```
'@
    $res = & $validator -Path $validNote -RequireBlogFrontMatter -SkipMarkdownLint
    if (-not $res.Passed) {
        throw "Expected valid note to pass, got issues: $($res.Issues -join '; ')"
    }

    # Regression: nested 3-backtick fence inside 4-backtick outer fence must not exit fence early
    $nestedFenceNote = Join-Path $tempDir "nested-fence.md"
    Set-Content -LiteralPath $nestedFenceNote -Encoding utf8 -Value @'
---
title: "嵌套代码围栏测试"
description: ""
date: "2026-12-26"
image: ""
hidden: false
draft: false
categories: []
tags: []
---

# 嵌套代码围栏测试

````markdown
```bash
# inside inner fence
```
# still inside 4-backtick outer fence (not a second H1)
````
'@
    $nestedRes = & $validator -Path $nestedFenceNote -RequireBlogFrontMatter -SkipMarkdownLint
    if (-not $nestedRes.Passed) {
        throw "Expected nested-fence note to pass, got issues: $($nestedRes.Issues -join '; ')"
    }

    $badNote = Join-Path $tempDir "bad.md"
    Set-Content -LiteralPath $badNote -Encoding utf8 -Value @'
---
title: ""
date: "2026/11/26"
---

# 标题一

# 标题二

这是 :highlight[非标准高亮]。
'@
    $badFailed = $false
    try {
        & $validator -Path $badNote -RequireBlogFrontMatter -SkipMarkdownLint | Out-Null
        if ($LASTEXITCODE -ne 0) {
            $badFailed = $true
        }
    } catch {
        $badFailed = $true
    }
    if (-not $badFailed) {
        throw "Expected invalid note to fail validation."
    }

    [PSCustomObject]@{
        Result = "PASS"
    }
} finally {
    if (Test-Path -LiteralPath $tempDir) {
        Remove-Item -LiteralPath $tempDir -Recurse -Force
    }
}
