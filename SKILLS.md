# Skill Inventory

本文件是人工维护的通用技能清单，并与 `scripts/validate-skills.ps1` 自动对齐检查。每个技能遵循 Agent Skills 目录结构：`<skill-name>/SKILL.md`，frontmatter 仅包含 `name` 和 `description`。

本库只保留强前沿 Agent 依然需要的高信号能力：**私有资产与脚本、强个人工作流约束、高频翻车的领域防呆，以及可复现的验证/交接闭环**。

## Core Workflow & Verification

- `code-review` - 跨语言全栈代码审查唯一入口（覆盖 Diff 审查、全仓架构体检与方案评审），提供六大通用雷达与按需加载的 Go、Python、TypeScript/Web、Unity+Lua、Android、C/Native、安全及数据并发透镜。
- `git-workflow` - diff 总结、提交拆分、中文 Conventional Commit 信息与授权边界。
- `release` - 版本约定、Release Notes、标签、制品与消费者侧验证（含 Node.js 包/CLI 兼容参考）及回退说明。
- `frontend-verify` - 前端改动后的真实浏览器端到端验收闭环（真实交互、Console/Network、刷新回读与视口检查）。
- `agent-browser` - 跨宿主无头/有头浏览器自动化 CLI 工作流：基于 `snapshot -i` 与 `@eN` 的交互闭环、多子 Agent/多账号 `--session` 与 `state` 隔离，以及强制读图核查的前端视觉验收。
- `session-handoff` - 跨会话与跨宿主（Codex / Antigravity）结构化交接：支持 Git 工作区快照交接（模式 A）与阶段定稿 Spec 封板交接（模式 B）。
- `cross-agent-invoke` - 跨 Agent 交叉调用工作流：通过统一脚本在 Codex、Antigravity (`agy`)、WorkBuddy/CodeBuddy (`codebuddy`/`cbc`) 与 Claude Code 间进行非交互调用，含 CLI 自动发现、只读/写权限映射与防递归回环护栏。
- `find-skills` - 技能发现、评估与安全引入工作流：严格按 `项目目录 -> 全局目录 -> find-skills (skills.sh / vercel-labs/skills CLI) -> GitHub` 顺序检索并保护 Git 托管的全局部署目录。
- `retro-to-guardrail` - 人工纠正沉淀路由：按优先级将经验落入自动化测试、项目文档、共享 Skill 或评测回归集。
- `svg-craft` - 跨项目原生 SVG 制作与实渲验收工作流：提供三套语义主题、五大图表版式、24×24 工程图标库、交互分层与 SMIL `<animateMotion>` 动效规范，以及零依赖 XML/规范静态检查与无头 Edge/Chrome 高清实渲脚本。
- `tech-deepdive-note-workflow` - 长周期深度原理/源码解析/逆向笔记实证审阅与自动化全库 QA 工作流：聚焦反“伪闭环”审计、三维终审与“最佳封版点”判定，提供全库锚点/断链/隐私路径/禁用词/实验产物与 SVG DOM 批量体检脚本（单图 SVG 制作交 `svg-craft`）。
- `agent-evals` - 对照任务路由、行为与验收成本，用独立证据评估智能体与技能收益。
- `roadmap-runner` - 持久化 Roadmap 全生命周期技能：覆盖薄索引 + `specs/` 分层起草模板、静态体检（`--lint`）与每阶段独立 `agy` 进程的自动推进器，支持 Git/SVN、多 Roadmap 交接隔离、独立模块作用域隔离、五道门禁与 `.roadmap-runner.json` 配置。

## Project Setup & Personal Notes

- `project-standards-init` - 按仓库事实初始化或刷新“赋能型项目基座”（精悍 `AGENTS.md`、按需 `DESIGN.md`/子目录 `AGENTS.md`/专题文档与快速验证闭环），内置多领域基座手册、前端视觉基座与 Android 模板。
- `tibishu-notes` - 读写一体的个人笔记技能：分层只读检索、新建与整理、Blog front matter 与 markdownlint 确定性校验。
- `video-summary` - 本地开源视频解析与总结工作流：内置 B站零登录直连引擎（公开 UGC 1080P30 + 192k 音频 + 人工 CC/官方 AI 字幕，UPOS 优先避 PCDN，支持裸 BV 号）并兼容 YouTube/本地视频，支持原画关键帧（每轮 ≤ 4 图）、兼容压制切片、`probe`/`clean`、多宿主能力路由与提笔书入库衔接。

## Video Production & Visual Storytelling

- `ai-video-craft` - 面向技术科普、硬件造物与原理可视化的开放式 AI 视频主导演技能：遵循“唯一主导演 + 按镜头可组合工艺规则 + 共享底层设施”，约束默片空间因果、Diegetic 物理化、证据映射与视觉闭环，绝不锁死引擎或画风。
- `video-drama` - 面向 AI 漫剧、悬疑微短剧与剧情短片的视频主导演技能：沉淀自双场景实证，覆盖 Character & Voice Bible、三态资产治理、180° 轴线与双向 OTS 调度、Blender 2.5D 与多参音画视频混合成本路由、帧长-字数配比及本地单卡分批重启防呆。

## Specialized Game Client

- `unity-csharp` - Unity C# 生命周期、序列化与 Prefab/Scene 资产兼容性、热点性能与主线程边界。
- `lua` - Lua 模块导出、table 语义、协程生命周期、热点与宿主语言桥接边界。

## Android & Mobile

- `agent-device` - 跨平台设备自动化 CLI 工作流（来源 `callstack/agent-device`，MIT）：基于无障碍树 `@refs` 与增量 diff 驱动 Android/iOS/HarmonyOS/TV/桌面应用，覆盖安装、点击、输入、滚动、截图取证与无障碍审计。
- `android-emulator` - Android 模拟器专项验证与调试工作流（来源 `callstack/agent-device`，MIT）：通过 `agent-device` 启动应用、检查实时 UI、验证代码改动与收集失败证据。
- `dogfood` - 移动端探索性 QA 与 Bug 巡检路由（来源 `callstack/agent-device`，MIT）：结合 `agent-device help dogfood`、`audit` 无障碍检查与截图取证系统排查运行态问题。
- `testing-setup` - Android 官方测试体系分析与搭建指南（来源 `android/skills`，Apache-2.0）：覆盖单测、Robolectric、Compose UI 测试、截图测试与 E2E 策略及官方参考文档。
- `android-cli` - Android 官方 `android` CLI 使用指南（来源 `android/skills`，Apache-2.0）：覆盖 SDK 管理、AVD、APK 运行与分析、`layout`/`screen`/`input` 设备交互、Journey 测试、Compose Preview 渲染与官方文档检索（完整命令拆至 `references/commands.md`）。

## Not Included By Default

- `debugging`、`api-design`、`containers`、`nginx`、`observability`、`ci-cd`、`test-engineering`、`experiment`：前沿强模型已内化相关通用工程常识，作为常驻全局技能反而增加路由噪音与汇报仪式；具体项目约定写入各仓库 `AGENTS.md`。
- `security-baseline`、`database-migrations`、`redis`、`backend-patterns`：高危反直觉核查点已浓缩并入 `code-review/references/`（`security.md`、`data-and-concurrency.md`），不再单独占顶层入口。
- `nodejs`：包与 CLI 消费端兼容验证已下沉至 `release/references/npm-package.md`。
- `tibishu-note-search`：已合并进读写一体的 `tibishu-notes`。
- `skill-builder`：使用官方 `skill-creator` 替代。
- `git-commit`：已合并进 `git-workflow`。
- `mongodb-master`、`csharp-review`、`lua-review`：过窄或低频，按项目需要单独放入项目 `.agents/skills/`。
- PDF、Office、GitHub、宿主内置交互式 browser 插件、OpenAI docs 和普通 imagegen 等能力：使用系统或插件技能。
