# GitHub Release 实践清单与发布模板

当项目通过 GitHub Releases、GitHub CLI (`gh`) 或 GitHub Actions 发布时，遵循以下工程标准：

## 1. 确认发布模式与流水线

在执行发布前，检查 `.github/workflows/` 中是否存在发布相关的自动化流水线：
- **Tag 触发自动化（主流）**：推送符合模式的 Tag（如 `v*`）自动触发构建、打包、生成 Attestations/Provenance 并发布到包索引与 GitHub Release。此时**核心动作是打 Tag 并推送到远端**，切勿在本地执行 `publish`。
- **Release-please / Changesets PR 模式**：通过合并自动化版本 PR 触发打 Tag 与发版。此时**核心动作是核审并合并 Release PR**。
- **手工 / CLI 辅助发版**：项目无全自动流水线，需使用 `gh release` 或网页操作。

## 2. GitHub CLI (`gh release`) 安全发布规范

使用 `gh` CLI 时，优先使用 `--draft` 建立草稿，核验产物无误后再发布：

```bash
# 1. 创建草稿发布（带标题、指定提交与说明文件）
gh release create v1.2.0 --title "v1.2.0 - 简明标题" --notes-file RELEASE_NOTES.md --draft

# 2. 如果是 Alpha/Beta/RC 预发布版，必须附加 --prerelease，避免覆盖 latest 标签
gh release create v1.2.0-rc.1 --title "v1.2.0-rc.1" --notes-file RELEASE_NOTES.md --prerelease

# 3. 附带二进制产物与校验和
gh release create v1.2.0 ./dist/* --title "v1.2.0" --notes-file RELEASE_NOTES.md

# 4. 产物确认无误后，将草稿正式发布为公开 Release
gh release edit v1.2.0 --draft=false
```

## 3. 产物完整性与校验和 (Checksums)

当上传二进制、压缩包或安装包等 Release Assets 时，必须生成并上传 SHA256 校验和文件（如 `checksums.txt`）：

```powershell
# PowerShell 生成 sha256 校验清单
Get-FileHash -Algorithm SHA256 ./dist/* | ForEach-Object { "$($_.Hash.ToLower())  $([System.IO.Path]::GetFileName($_.Path))" } | Set-Content -Encoding UTF8 ./dist/checksums.txt
```

```bash
# Linux / macOS (Bash) 生成校验清单
cd dist && sha256sum * > checksums.txt
```

## 4. Release Notes 结构化模板

发布说明应当面向使用者与集成方，严禁直接复制未过滤的 Git Commit 列表：

```markdown
## 🚨 破坏性变更 (Breaking Changes) 与迁移指南
> 若无破坏性变更，此节可省略或标注无。

- **模块名**: 变更说明。
  - **迁移方式**: 原调用 `oldApi()` 替换为 `newApi({ opt: true })`。

## ✨ 新特性 (Features)
- 支持某某功能 (#PR编号) - 简要说明解决的问题与用法。

## 🐛 缺陷修复 (Bug Fixes)
- 修复某种边界情况下的崩溃 (#Issue编号)。

## 📝 文档与改进 (Docs & Improvements)
- 更新接入示例与性能基准。

## 👥 贡献者致谢 (Contributors)
- 感谢 @contributor 对本次发版的贡献！

---
**完整变更对比**: https://github.com/OWNER/REPO/compare/v1.1.0...v1.2.0
```
