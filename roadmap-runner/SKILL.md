---
name: roadmap-runner
description: Draft, create, write, restructure, or split a persistent project Roadmap into a thin index and linked module/stage specs (excluding ad-hoc chat plans); list, lint, audit, or adapt any Roadmap document to match the roadmap-runner contract; or run multi-stage Roadmap automation in a Git or SVN repository via fresh stateless agy CLI workers with scope isolation, deterministic gates, and safe local commits (Git) or no-commit progression (SVN). Use when asked to author or split a persistent Roadmap, check/fix a Roadmap for compatibility, or auto-advance Roadmap stages.
---

# Roadmap Runner（Roadmap 编写、体检与自动推进）

覆盖持久化 Roadmap 的全生命周期：**薄索引 + `specs/` 分层起草**、多文档发现与 `--lint` 静态体检，以及基于外部 Python 编排脚本与独立无状态 `agy` 进程的多阶段自动推进（原生支持 **Git/SVN**、**多 Roadmap 交接隔离**与**模块作用域隔离**）。进阶说明见 [references/multi-roadmap-and-vcs.md](references/multi-roadmap-and-vcs.md)。

## 防递归硬规则（最高优先级）

- 若当前进程环境变量 `ROADMAP_RUNNER_ACTIVE=1`，**严禁**执行本 Skill 或再次启动 `run_roadmap.py`，必须直接按单阶段 Worker 指令完成当前阶段任务。

## 执行模式路由（按用户意图三选一）

- **模式 0（起草 / 分层拆分）**：当用户要求起草、新建、落盘或拆分重构持久化 Roadmap 时执行（普通临时对话计划不触发）；**只负责落盘文档，严禁顺手启动自动推进或自动提交**。
- **模式 A（发现 / 体检 / 适配修复）**：当用户要求列出多份 Roadmap、检查、审查或改造现有 Roadmap 以适配自动推进时执行，**严禁**顺手启动多阶段自动推进。
- **模式 B（多阶段自动推进）**：当用户明确要求开始自动推进、执行多个阶段或无人值守跑指定 Roadmap 时执行，**严禁**把多阶段代码改动拉回主会话亲自执行。

---

## 模式 0：Roadmap 起草与分层拆分

遵循**「按需建 Roadmap，建后必分层；按内容拆 Spec，不按数量凑文件」**（规划可完整，落盘必分层）：

1. **职责边界与模板**：参考 `templates/roadmap_template.md` 与 `templates/spec_template.md` 落盘，优先复用已有文档：
   - `Roadmap.md`（薄索引）：仅列总目标、头部契约、阶段 ID/状态/依赖、`Spec:` 链接、验收入口与下一步；**严禁在主文件堆砌模块设计、接口细则或长篇实现步骤**。
   - `specs/*.md`（细化文档）：承载范围与非目标、设计决策、接口/数据、实现步骤与测试验收细则；**允许多个阶段共用同一模块 Spec**，绝不机械一阶段一文件或建空壳 Spec。
   - `architecture.md` / `handoff/`：确有跨模块契约再建 `architecture.md`；`handoff/` 留待真实交接生成，**不提前建空目录/空壳**。
2. **落盘自检**：写完后执行只读 `--lint` 核验格式与链接（0 Error），再汇报清单与下一步，不自动推进。

## 模式 A：Roadmap 发现、体检与适配修复

### 1. 定位目标文档并运行确定性静态体检

大型项目若存在多份 Roadmap 且用户未给确切路径，先只读扫描并确认目标文档；确定后执行只读 `--lint`（支持 Git/SVN，不启动 `agy`、不改文件、不要求工作区干净）：

```powershell
# 可选：发现仓库内所有候选 Roadmap 及其进度/作用域
python "<skill-root>\scripts\run_roadmap.py" --repo "<repo-abs-path>" --list-roadmaps

# 指定具体 Roadmap 体检（省略 --roadmap 时默认按配置或 docs/Roadmap.md）
python "<skill-root>\scripts\run_roadmap.py" --repo "<repo-abs-path>" --roadmap "<roadmap-rel-path>" --lint
```

### 2. 结合仓库实情做语义审计

除脚本报出的带行号 `[ERROR]` / `[WARN]` 外，对照下方「Roadmap 格式与串联契约」检查：
1. 是否将依赖人工 GUI 操作、真机/实机交互、外部审批的事项混写成了 `- [ ] **ID**`；
2. 涉及未授权新依赖、持久化 Schema 迁移或互斥架构选型的大阶段，是否缺少前置 `[PLAN] [CHECKPOINT]`；
3. 单阶段粒度是否过大（预计超过 10–15 分钟 / `1200s`），需按垂直切片拆分并下沉细节到 Spec；
4. 头部 `全局契约`、`默认验证命令`、`作用范围`、`交接目录` 与行内 `Spec:` / `验收:` 是否与仓库 `AGENTS.md` 及真实路径/命令一致。

### 3. 按用户授权收口

- **仅要求检查 / 诊断**：严守只读，按「硬错误（带行号）/ 语义风险 / 建议改动」简洁输出清单，**不修改任何文件**。
- **要求修复 / 改造**：仅基于仓库真实事实就地修改目标 Roadmap，修改后必须复跑 `--lint` 与 `--dry-run`，确认 **0 Error** 且下一阶段解析、`resolved_verify_cmd`、`handoff_dir` 与 `scope_paths` 符合预期，再汇报 diff 并等待用户决定是否启动推进。

---

## 模式 B：多阶段自动推进（严格 3 步）

主会话触发本模式时**只负责前置检查、启动外部脚本、汇报精简战报**，严禁把多阶段代码改动拉回主会话亲自执行。

### 第 1 步：前置检查

在目标 Git 仓库或 SVN 工作副本内快速确认：

1. **确认具体 Roadmap 与配置**：优先使用用户指定的 `--roadmap`（支持仓内相对路径或绝对路径）；大型多 Roadmap 项目若用户未明确文档，先跑 `--list-roadmaps` 核对确认；配置按 `--config` > `.roadmap-runner.json` 解析，确认目标文档无未解除 `- [!]` 阻塞阶段；
2. **确认 VCS 与提交策略**：脚本 `--vcs auto` 自动识别 Git 或 SVN（SVN 支持指向整个工作副本或独立模块子目录，且**始终仅本地推进、绝不自动 `svn commit` 到远端**；Git 默认本地提交，也可传 `--no-commit`）；
3. **工作区脏状态与模块作用域隔离**：
   - 若工作区存在**其他模块的无关未提交改动**，务必通过 `--scope <模块路径>`（可重复）或在 Roadmap 头部声明 `作用范围:` 启用模块作用域隔离：作用域外改动自动保留并由快照差分（含文件内容、Git index 签名与 SVN 本地属性）校验防篡改；Git 下自动使用 `--literal-pathspecs` 执行 `git commit --only` 定向提交，避免混入作用域外未提交或已暂存改动；
   - 若**目标模块作用域内**（或未设作用域时的全仓）已有未提交改动（例如上次中断或 SVN 上一批未提交的本地推进），先向用户确认清理还是传入 `--resume-dirty`；
4. **分支与运行参数**：Git 自动提交态检查受保护分支（位于 `main`/`master` 且工作区干净时优先提议 `git switch -c auto/<stage-id>`，绝不主动诱导 `--allow-main`）；权限默认 `--inherit-host-permissions`（项目配置 `mode` 优先于宿主继承；用户显式指定权限模式时改传 `--mode` / `--dangerously-skip-permissions` 且去掉 `--inherit-host-permissions`）；其余参数 `max_stages`（默认 `3`，上限 `50`）、`timeout`、`max_duration`、`max_tokens`、`model`、`effort` 以 CLI > 项目配置生效。

### 第 2 步：启动外部 Python 编排引擎

先 `--dry-run` 核对 VCS、目标 Roadmap、交接目录、模块作用域、隔离的外部脏文件数、复验命令与 Prompt 预览无误，再以后台任务方式正式推进（若 `--dry-run` 报 `[LINT-ERROR]`，必须先按模式 A 修复）：

```powershell
# 1. 干跑核验（按需传入 --roadmap、--scope、--handoff-dir、--vcs）
python "<skill-root>\scripts\run_roadmap.py" `
  --repo "<repo-abs-path>" `
  --roadmap "<roadmap-rel-path>" `
  --scope "<module-rel-path>" `
  --inherit-host-permissions `
  --dry-run

# 2. 正式推进（日志落盘至 %TEMP%\roadmap-runner-logs\<repo-name>\，绝不写入目标仓库）
python "<skill-root>\scripts\run_roadmap.py" `
  --repo "<repo-abs-path>" `
  --roadmap "<roadmap-rel-path>" `
  --scope "<module-rel-path>" `
  --max-stages 4 `
  --inherit-host-permissions `
  --report-json "$env:TEMP\roadmap-runner-logs\<repo-name>\last-report.json"
```

### 第 3 步：输出精简汇总战报

脚本退出后，读取终端摘要或 `--report-json`，仅输出紧凑战报：
- **总体状态与模式**：`overall_status`、`vcs`（`git`/`svn`）、`roadmap`、`scope_paths`、`ignored_dirty_count`
- **已完成阶段清单**：阶段 ID、commit 短哈希（SVN / `--no-commit` 标为 `[uncommitted]` 并附 `touched_files` 汇总）、提交/变更标题、交接文档相对路径
- **验证与停机说明**：每阶段独立复验状态（`passed`/`skipped`）；若停机/阻塞，列出原因、日志路径、工作区 diff 提示与待决策选项

---

## Roadmap 格式与串联契约

- **头部元数据**（首个阶段行之前）：支持 `全局契约：[architecture.md](architecture.md)`、`默认验证命令：\`...\``、独立模块 `作用范围：\`mod/a\`, \`mod/b\``（或 `Scope:`）与 `交接目录：\`mod/a/handoff\``（或 `Handoff Dir:`）；启动时全部锁定为基线，禁止 Worker 篡改。
- **可执行阶段行格式**：严格使用 `- [ ] **<StageID>** [PLAN] [CHECKPOINT] 任务描述 | Spec: [文件名](相对路径) | 验收: \`命令\``（`<StageID>` 仅含 `A-Za-z0-9_.-` 且全文档唯一，`[PLAN]`/`[CHECKPOINT]` 区分大小写，`Spec:` 与 `验收:`/`Verify:` 必须写在同行）。
- **纯人工项与 `[PLAN] [CHECKPOINT]`**：依赖人工 GUI/真机/审批的项严禁写成 `- [ ] **ID**`；涉及新依赖、Schema 迁移或重大选型的大阶段应前置 `[PLAN] [CHECKPOINT]`。
- **多 Roadmap 交接隔离**：未显式声明交接目录时，`docs/Roadmap.md` 默认用 `docs/handoff`，`<dir>/Roadmap.md` 用 `<dir>/handoff`，`<dir>/<name>.md` 用 `<dir>/handoff/<name>`。

## 内置资源

- Schema：`schemas/stage_result.schema.json` | 模板：`templates/roadmap_template.md`、`templates/spec_template.md`、`templates/stage_prompt.md`、`templates/handoff_template.md`
- 编排脚本：`scripts/run_roadmap.py` | 进阶参考：`references/multi-roadmap-and-vcs.md`
