---
name: tech-deepdive-note-workflow
description: Verification-focused audit workflow and deterministic repository-wide QA for multi-lesson deep technical principle, reverse engineering, or runtime source-analysis note series. Enforces empirical proof boundaries, anti-pseudo-closure audits, stop-loss freeze gates, and bulk Markdown/anchor/privacy/artifact/SVG-DOM QA while delegating single-SVG authoring to svg-craft.
---

# Tech Deepdive Note Workflow

用于多课深度原理、逆向工程与运行时源码解析系列笔记的**实证审阅、反“伪闭环”门禁、全库自动化工程 QA 与封版停笔判定**。本技能聚焦于**防止把未经验证的技术教程包装成已验证教材**，不重复定义通用写作套路、单图 SVG 设计系统（统一以全局 `svg-craft` 为唯一权威）或单一专栏的私有行号台账。

## 1. 何时触发

- **触发**：审阅、重构或封版**多篇成体系且附带真实代码/实验/图解**的深度技术专栏（如操作系统内核、逆向工程、编译器/虚拟机源码、图形与渲染原理），或对其执行全目录工程 QA。
- **不触发**：普通单篇读书笔记、不含实验代码的纯观点文章（走知识库常规规范即可）；单张原生 SVG 设计、配色与无头浏览器 PNG 实渲验收（直接走全局 `svg-craft`）。

## 2. 实证与反“伪闭环”核心底线

1. **严守写入边界与实验隔离**：先锁定唯一目标笔记目录与只读历史隔离区；所有临时复编、复跑验证一律在系统临时目录（如 `$env:TEMP`）独立子目录完成，汇报前删净并确认实验源码目录零构建产物残留。
2. **严守工具链实测边界**：先盘点本机可用工具与精确版本号（及锁定源码/样本校验和）；缺失工具严禁脑补或伪造输出；未亲手实拍截图的 GUI 调试步骤必须显式注明边界。
3. **拒绝四类“伪闭环”**：严禁标题越级而核心缺代码、脚本靠 `bytes.find()` 硬编码耦合样本特定机器码、用玩具签名补丁冒充通用能力，或将未在真实运行时执行过的脚本写成实操实战；源码/运行时解析额外遵守“禁纯上层输出冒充底层状态、区分语言语义/公开 API/私有实现三层边界、禁篡改内部状态造假现场”（详见 [审阅清单与封版准则](references/review-checklist-and-rubric.md)）。
4. **单章高信号核对点**：跨课触及同一机制时明确“同题异角”视角并互链；交互调试写清“停在哪 → 动作前看什么 → 动作后哪值变了 → 回答什么问题”；攻防/优化/内部状态专题须补齐正常场景防误判边界；单张技术图解遵守 `svg-craft` 的静态首帧完整、相对 `<animateMotion>` 与实渲看图闭环。

## 3. 全库自动化只读 QA 脚本

全目录审阅或封版收尾前，运行内置 PowerShell 7 只读体检脚本。**正式门禁验收必须显式传入 `-FailOnError`**（确保发现任意 Error 时以非零退出码阻断）：

```powershell
pwsh -NoProfile -File "<skill-dir>/scripts/Invoke-DeepdiveNoteQA.ps1" `
  -Root "<NOTES_SERIES_ROOT>" `
  -ExcludeDirRegex '\\(archive|legacy|docs)\\' `
  -ForbiddenTerms @('DEPRECATED_TERM') `
  -AllowedArtifactPaths @('module/sample.exe') `
  -FailOnError
```

### 覆盖范围与边界声明

- **独有核心检查**：跨文件 `#anchor` 标题锚点校验、含代码围栏在内的个人绝对路径隐私扫描（报告自动脱敏用户名）、可配置跨版本/旧术语 `-ForbiddenTerms` 扫描、实验目录编译产物与 `__pycache__` 残留白名单治理、可选 `-CheckDisasmAtnt` 汇编语法一致性提示，以及全库 SVG `[xml]` DOM 与 `<animateMotion>` 批量巡检。
- **元数据与排除规则**：默认对 `*-lab/README.md` 豁免 Frontmatter 检查（仍检查其链接、锚点与隐私路径，可通过 `-SkipFrontMatterPathRegex` 自定义）；仓库内部规划文档（如 `docs/`）请用 `-ExcludeDirRegex` 显式区分，不与公开正文混用同一发布口径。
- **不替代的下游工具**：本脚本不替代知识库专属分类/标签白名单检查（如库内 `Test-TibishuMetadata.ps1` / `Test-TibishuLinks.ps1`），也不替代 `svg-craft` 的单图视觉实渲验收；历史隔离区零变动需结合 `git status` 或前后目录快照核对。

## 4. 终审维度与封版判定

全系列主体完成后，按 [审阅清单与封版准则](references/review-checklist-and-rubric.md) 对照三个只读审阅维度（不绑死特定并行编排形式）执行核验，并严格按 **Blocker / Major / Minor** 分级签发：

1. **深度、能力树与伪闭环审计**：逐模块核查核心实验源码是否真打穿，套用“最佳封版点”停笔判定表防止 AI 沙盒边际收益归零后继续堆砌玩具实验。
2. **跨章连贯、同题异角与术语一致性审计**：核查总路线、模块导览与正文双向闭环、版本口径、未实拍 GUI 与正常场景防误判边界。
3. **真机复编复跑与全库 QA 复验**：在临时目录按原文命令独立复跑代表性源码并清理，结合 `Invoke-DeepdiveNoteQA.ps1 -FailOnError`（0 Error）与 `svg-craft` 抽检确认零阻断项后再封版。
