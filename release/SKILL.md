---
name: release
description: Release workflow guidance for project version conventions, release notes, tags, artifacts, consumer verification, and rollback. Use when preparing or validating a release, package publish, tag, or release checklist.
---

# 发布版本 Skill

按仓库和发布生态已有的版本、标签、构建及分发约定准备发布。语义化版本只在项目采用该约定或其消费者依赖该约定时使用。

## 触发条件

- “准备发版 / 发布 Release”
- “生成 Release Notes / 更新 Changelog”
- “帮我打标签发布 / 创建 GitHub Release”
- “检查这个版本号怎么升”
- “发版后出问题怎么回退或下架”

## 发布流程

1. **确认发布目标与流水线。**
   - 检查当前分支、提交历史、近期发布标签、版本字段（如 `package.json`, `Cargo.toml`, `pyproject.toml`）及已有 Changelog。
   - **优先检测 CI/CD 发布模式**：检查 `.github/workflows/` 是否存在由 Tag 触发的发布工作流（如 Goreleaser、npm OIDC、PyPI trusted publishing）或 Release-please PR 模式。若存在自动化流水线，发布的核心动作是合入 Release PR 或推送标准 Git Tag，严禁在本地执行有安全风险的裸发布。
   - 确定上一个发布比对基线与标签命名风格（如 `v1.2.0` vs `1.2.0` 或 monorepo `@pkg@1.2.0`）；无明确约定时说明假设。

2. **建议版本并整理说明 (Release Notes)。**
   - 依据项目规则及相对上一版的兼容性变化确定版本号（Major / Minor / Patch / Pre-release）。
   - 按 [GitHub Release 清单与模板](references/github-release-checklist.md) 整理面向使用者的发布说明：
     - **破坏性变更与迁移指南置顶**：必须清晰说明影响范围及具体的调用替换代码；
     - 分类整理新特性、缺陷修复与文档改进，关联 PR/Issue 编号；
     - 附上代码全量对比链接（`compare/v1.0.0...v1.1.0`）；杜绝直接堆砌未过滤的原始 Git 提交流水账。

3. **核实发布前状态与产物完整性。**
   - 从仓库脚本或 CI 确认构建、测试与质量门禁全部通过，工作区干净无未提交脏代码。
   - 若发布包含独立二进制或打包制品，确认生成了对应的 SHA256 校验和（`checksums.txt`）及必需的签名/凭据。

4. **执行已授权的发布动作。**
   - 遵循用户显式授权边界：单一发布动作的授权不自动扩展到其他远程或破坏性操作。
   - **使用 GitHub CLI (`gh release`) 时**：对于重要发布或需上传产物的项目，优先使用 `--draft` 建立草稿，检查产物齐全后再正式发布；预发布版显式增加 `--prerelease`，避免覆盖 `latest`。

5. **验证消费者实际可用。**
   - 除检查远程 Tag 与 Release 页面外，按生态验证新版本能否被目标消费者拉取与执行（如包索引可解析、二进制可运行、容器镜像可拉取）。
   - 发布 Node.js 包或 CLI 时，依据 [Node.js 包与 CLI 兼容性检查](references/npm-package.md) 在临时隔离目录验证打包制品。索引存在传播延迟时明确标注为待验证。

6. **制定回退与应急预案。**
   - Git 标签与公共制品具有强缓存，**禁止随意删除或强制覆盖远端公共 Git 标签**。
   - 出现故障版本时，依照 [发布事故应急与回退指引](references/rollback-and-yanking.md) 执行：
     - **向前修复优先 (Roll-forward)**：快速发布 Patch 补丁修复并建议用户升级；
     - **包索引废弃/下架 (Deprecate / Yank)**：如 `npm deprecate`、`cargo yank` 阻止新依赖解析；
     - **Release 状态标记**：在 GitHub Release 标题添加 `[YANKED]` 警告并转为 Pre-release / Draft。

## 交付

给出版本建议及依据、面向用户的结构化发布说明、实际使用的发布前检查与 CI 流水线状态、标签/制品/消费者验证结果，以及未验证项与回退影响分析。未获授权执行远程推送时，明确输出为发布计划与操作清单。

## 参考

- [Semantic Versioning 2.0.0](https://semver.org/)
- [GitHub Releases 官方文档](https://docs.github.com/en/repositories/releasing-projects-on-github)
- [GitHub Release 清单与发布模板](references/github-release-checklist.md)
- [发布事故应急与回退指引 (Rollback & Yanking)](references/rollback-and-yanking.md)
- [Node.js 包与 CLI 兼容性检查](references/npm-package.md)

## Related Skills

- [git-workflow](../git-workflow/SKILL.md)：整理待发布变更与提交历史。
