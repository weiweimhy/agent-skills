# `agent-skills` 全仓夜间工程化体检与加固报告（2026-12-26）

- **执行分支**：`auto/overnight-skills-hygiene-audit`（隔离 Git Worktree，仅本地提交，未执行 `git push`，未触碰主工作区与部署 clone）
- **基线提交**：`3d4a561`
- **体检范围**：全部 25 个一级技能目录、76 个 Markdown 文档、15 个 PowerShell 脚本、9 个 Python 脚本/测试、3 个 Node.js (`.mjs`) 脚本、JSON Schema/夹具、YAML 配置与 SVG 样例（共 118 个受管文件）

---

## 一、全仓静态扫描与基线体检结论

| 体检维度 | 扫描范围 | 基线发现 | 修复后状态 |
| --- | --- | --- | --- |
| YAML Frontmatter 规范性（严格 PyYAML + 规则校验） | 25 个 `*/SKILL.md` | **1 处严格 YAML 语法缺陷**：`session-handoff/SKILL.md` 的 `description` 含未加引号的 `: `，PyYAML 报 `mapping values are not allowed here`，原 `validate-skills.ps1` 漏检 | 25/25 通过严格 PyYAML 与加固版 `validate-skills.ps1` |
| 内部相对链接与资源引用 | 76 个 `.md`（跳过 `roadmap-runner/templates/` 模板占位链接） | 0 处真实断链、0 处悬空锚点、0 处悬空 `scripts/` / `references/` 引用；**2 处不可执行命令示例**（`session-handoff/SKILL.md` 与 `tibishu-notes/SKILL.md` 使用交互 Shell 中为空的 `$PSScriptRoot\scripts\...`） | 全部统一为 `pwsh -NoProfile -File "<skill-dir>/scripts/..."` |
| CLI 参数与文档漂移 | 全部 `.ps1` / `.py` / `.mjs` 脚本对比所属 `SKILL.md` 与 `references/` | 0 处参数漂移 | 保持 0 漂移 |
| 个人绝对路径与隐私泄露 | 全部 `.md` / `.yaml` / `.ps1` / `.py` / `.mjs` / `.json` | 0 处真实泄露（仅测试夹具含 `zhangsan`/`myprivuser`/`/home/u/cookies.txt` 合成用例） | 0 泄露，且 `validate-skills.ps1` 扫描范围扩展至 `references/**/*.md` |
| 不安全命令模式审查 | 全部 `.md` | 0 处越权或未加护栏的危险命令（`android-cli/references/commands.md` 的官方安装命令与 `find-skills/SKILL.md` 的条件限定提示均属合规说明） | 0 隐患 |
| 脚本语法与边界防呆 | 15 `.ps1` + 9 `.py` + 3 `.mjs` + 10 `.json` + 1 `.svg` | 0 处语法错误；发现 **4 处隐蔽边界 Bug**：(1) `Get-HandoffSnapshot.ps1` 缺 `-c core.quotepath=false` 与显式 UTF-8 管道解码导致中文文件名八进制转义；(2) `Validate-TibishuNote.ps1` 嵌套代码围栏（4 反引号包 3 反引号）误判重复 H1；(3) `Find-TibishuNotes.ps1` 降级 `Select-String` 缺 `-Encoding utf8`；(4) `connect-antigravity.ps1` 与 `sync-deployment.ps1` 比对 `skills.json` 路径未裁剪尾部分隔符 | 4 处全部精准修复并补齐回归测试 |
| UTF-8 编码规范 | 全部文本/脚本/数据文件 | 0 处非 UTF-8 文件；3 处 Python `.write_text()` 缺显式 `encoding="utf-8"`（`roadmap-runner/tests/test_run_roadmap.py`）；5 个 `.ps1` 含 UTF-8 BOM（其中 `tibishu-notes` 3 个无 `#requires -Version 7.0` 且含中文，保留 BOM 以兼容 PowerShell 5.1；其余 2 个带 `#requires -Version 7.0` 保持不动以控制 diff 范围） | Python 全仓 0 处隐式编码 |
| `SKILL.md` 篇幅预算 | 25 个 `*/SKILL.md` | 0 处超硬上限（220 行）；2 处超软预算（120 行）：`agent-evals/SKILL.md`（159 行）、`testing-setup/SKILL.md`（202 行，上游同步文件） | 记录为持续演进建议，不破坏上游与现有契约 |

### 需关注但本轮未擅改的 CI 覆盖缺口（待人工确认）

经核对 `.github/workflows/skills-quality.yml`，当前 CI 仅运行 `validate-skills.ps1`、`tibishu-notes`、`session-handoff`、`tech-deepdive-note-workflow`、`svg-craft`、`agent-evals` 及 `scripts/test_roadmap_runner_*.py`，**尚未纳管**仓内已有且本轮全部实测通过的 5 组测试：

- `scripts/Test-Validate-Skills.ps1`（本轮新增）
- `scripts/Test-Sync-Deployment.ps1`
- `cross-agent-invoke/scripts/Test-Invoke-CrossAgent.ps1`
- `roadmap-runner/tests`（103 个单测）
- `video-summary/tests`（28 个单测）

因修改 CI 工作流属于基础设施变更边界，本轮仅如实记录供主分支合入时一并评估；同时因 CI 已执行 `./scripts/validate-skills.ps1`，本轮对该脚本的加固会随合入自动生效。

---

## 二、本轮精准修复与校验加固清单

1. **修复严格 YAML Frontmatter 语法缺陷与失效命令示例**
   - `session-handoff/SKILL.md`：为含 `: ` 的 `description` 补齐双引号，消除 PyYAML 等严格解析器报错；将交互 Shell 中为空的 `& "$PSScriptRoot\scripts\Get-HandoffSnapshot.ps1"` 统一改为 `pwsh -NoProfile -File "<skill-dir>/scripts/Get-HandoffSnapshot.ps1"`。
   - `tibishu-notes/SKILL.md`：将 4 处 `& "$PSScriptRoot\scripts\..."` 统一改为 `pwsh -NoProfile -File "<skill-dir>/scripts/..."`，与 `cross-agent-invoke`、`tech-deepdive-note-workflow`、`svg-craft`、`video-summary` 保持一致。
2. **修复 `session-handoff` 中文路径转义与空仓库分支边界**
   - `session-handoff/scripts/Get-HandoffSnapshot.ps1`：`Invoke-Git` 改为 UTF-8 `ProcessStartInfo` 并显式传入 `-c core.quotepath=false`，防止中文/非 ASCII 文件名被 Git 八进制转义或受控制台代码页乱码影响；对无提交的 unborn HEAD 增加 `git branch --show-current` 兜底。
   - `session-handoff/scripts/Test-Get-HandoffSnapshot.ps1`：新增中文文件名（`中文变更.md`、`未跟踪中文.md`）与中文提交主题的回归断言。
3. **修复 `tibishu-notes` 嵌套代码围栏误报与降级搜索编码**
   - `tibishu-notes/scripts/Validate-TibishuNote.ps1`：按 CommonMark 规范追踪围栏字符（`` ` `` / `~`）与长度，解决 4 反引号外层围栏内嵌 3 反引号时提前退出代码围栏、将示例 `#` 误判为重复 H1 的 Bug。
   - `tibishu-notes/scripts/Test-Validate-TibishuNote.ps1`：新增嵌套代码围栏回归测试用例。
   - `tibishu-notes/scripts/Find-TibishuNotes.ps1`：无 `rg` 降级分支的 `Select-String` 补齐 `-Encoding utf8`。
4. **修复 Antigravity 清单路径尾部分隔符边界与测试显式 UTF-8**
   - `scripts/connect-antigravity.ps1`、`scripts/sync-deployment.ps1`：比对 `skills.json` 中 `item.path` 与本地根目录时统一 `.TrimEnd('\', '/')`，避免带尾部斜杠的已有注册项被误判为未注册。
   - `roadmap-runner/tests/test_run_roadmap.py`：为第 927、956、959 行的 `.write_text(...)` 补齐显式 `encoding="utf-8"`。
5. **加固 `scripts/validate-skills.ps1` 并新增自测 `scripts/Test-Validate-Skills.ps1`**
   - 保持全部既有参数与退出码兼容，新增 `-SkipScriptSyntax` 可选开关，并将 `"docs"` 加入保留目录；
   - 补齐 5 项原本漏检的一键全仓静态检查：
     1. Frontmatter 重复键检测与未引号标量安全校验（拦截未转义 `: `、` #` 与 YAML 指示符前缀）；
     2. 内部相对 Markdown 链接可达性检查（覆盖根文档、`*/SKILL.md`、`*/references/**/*.md`，自动跳过代码围栏、行内代码与 `templates/` 占位符）；
     3. `SKILL.md` 内本地资源路径引用存在性检查与失效 `$PSScriptRoot\scripts\` 示例拦截；
     4. 个人路径泄露扫描扩展至 `*/references/**/*.md`（带安全占位符过滤）；
     5. 全仓 `.ps1`（PowerShell AST）、`.json`、`python`（AST）、`node`（`--check`）语法与严格 UTF-8 解码校验。
   - 新增 `scripts/Test-Validate-Skills.ps1`（7 项临时夹具 + 真仓端到端回归），并同步更新 `README.md` 的校验项说明。

---

## 三、验证命令与实测结果

以下全部验证均在当前 Worktree 隔离分支修复完成后实测运行，退出码均为 `0`：

| 验证命令 | 实测结果 |
| --- | --- |
| `pwsh -NoProfile -File ./scripts/validate-skills.ps1` | `Skill validation passed (25 files checked, 37 script/data files syntax-checked).`（仅 2 条既有软预算提示） |
| `pwsh -NoProfile -File ./scripts/Test-Validate-Skills.ps1` | `Summary: 7 passed, 0 failed.` |
| `pwsh -NoProfile -File ./scripts/Test-Sync-Deployment.ps1` | `Summary: 4 passed, 0 failed.` |
| `pwsh -NoProfile -File ./session-handoff/scripts/Test-Get-HandoffSnapshot.ps1` | `Result: PASS`（含中文文件名/提交主题回归） |
| `pwsh -NoProfile -File ./tibishu-notes/scripts/Test-Find-TibishuNotes.ps1` | `Result: PASS` |
| `pwsh -NoProfile -File ./tibishu-notes/scripts/Test-Validate-TibishuNote.ps1` | `Result: PASS`（含 4 反引号嵌套围栏回归） |
| `pwsh -NoProfile -File ./tech-deepdive-note-workflow/scripts/Test-DeepdiveNoteQA.ps1` | `passed all assertions` |
| `pwsh -NoProfile -File ./cross-agent-invoke/scripts/Test-Invoke-CrossAgent.ps1` | `Summary: 15 passed, 0 failed.` |
| `node --test ./svg-craft/scripts/test-svg-craft.mjs` | `14 passed, 0 failed`（含无头浏览器 PNG 实渲端到端测试） |
| `python agent-evals/scripts/evaluate.py` | `Behavior: 6/6 (100.0%)`, `Routing: 2/2 (100.0%); 4 informational`, `Acceptance: PASS` |
| `python -m unittest discover -s agent-evals/tests` | `Ran 8 tests ... OK` |
| `python -m unittest scripts/test_roadmap_runner_lint_structure.py` | `Ran 15 tests ... OK` |
| `python -m unittest discover -s roadmap-runner/tests`（基线全量 + 改动后定向复跑 `test_preflight_and_path_policy` / `test_lock_owner_and_fallback`） | 基线 `Ran 103 tests ... OK`；修改 3 处 `encoding="utf-8"` 后定向 2/2 `OK` |
| `python -m unittest discover -s video-summary/tests` | `Ran 28 tests ... OK` |
| 严格 PyYAML 解析 25 份 `SKILL.md` + Python AST 显式 UTF-8 扫描 | `yaml_issues = 0`，`python_ast_encoding = 0`，`ps1_cli_drift = 0` |

---

## 四、后续值得新建 / 升级的技能与防线 Top 3 建议

1. **升级 `agent-evals`：正文瘦身至软预算内（≤120 行）并建设现役技能路由回归基准集**
   - **现状依据**：`agent-evals/SKILL.md` 当前 159 行（是唯一超软预算的自研技能），且 `examples/` 合成夹具仍沿用已退役的 `debugging`、`observability`、`security-baseline` 技能名。
   - **升级收益**：将“重复尝试与组间比较（可选）”的 JSON 契约细节下沉至 `agent-evals/references/repeat-comparison.md` 可将主文档压至 ~100 行内；再补充覆盖现役高频技能（`code-review` / `roadmap-runner` / `session-handoff` / `video-summary` / `svg-craft`）的 `natural_task` 与误触发对照案例，可在切换模型或改写 Skill 描述时提供真实回归保护。
2. **补齐跨机同步与 CI 全量测试防线（新建 `scripts/Test-Sync-Machine.ps1` + 补全 CI Job）**
   - **现状依据**：`scripts/sync-machine.ps1`（643 行）负责跨机拉取、Antigravity 清单注册以及多宿主 Directory Junction 增删清理，属于高影响文件系统脚本，但目前缺少与 `Test-Sync-Deployment.ps1` 同等级的隔离临时目录回归测试；同时 `.github/workflows/skills-quality.yml` 尚未接入仓内已有的 5 组关键单测。
   - **升级收益**：在隔离临时目录为 `sync-machine.ps1` 补齐 Junction 幂等同步、冲突保留、失效链清理及 `-WhatIf` 预演测试，并在人工确认后把全部测试并入 CI，可把“代码有单测但 CI 未跑”的盲区彻底封堵。
3. **升级 `unity-csharp` 与 `lua` 的高信号按需参考与确定性静态检查（不增顶层噪音）**
   - **现状依据**：`README.md` 明确将 Unity/C#/Lua 列为核心个人技术栈，但当前 `unity-csharp/SKILL.md`（24 行）与 `lua/SKILL.md`（23 行）仅含高层原则，相比 Web（`frontend-verify` + `agent-browser`）与 Android（5 个专项技能）缺少高频翻车点的确定性防呆资产。
   - **升级收益**：遵循 `retro-to-guardrail` “优先向已有技能的 `references/` 沉淀”原则，按需补充 Unity 序列化/GUID/Prefab 兼容检查清单与轻量只读扫描脚本（如检测未加 `[FormerlySerializedAs]` 的字段改名、Player 代码误引 `UnityEditor`、Lua 全局变量泄露），比泛泛的文字提示更能直接防住实机与热更事故。
