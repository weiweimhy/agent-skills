# 多 Roadmap、SVN 工作副本与独立模块作用域参考

本参考文档说明大型多 Roadmap 项目、SVN 托管仓库以及“工作区已有其他未提交改动、仅推进独立模块 Roadmap”场景的配置与运行细节。

## 1. 大型项目多 Roadmap 组织与定位

### 1.1 发现与显式指定目标 Roadmap

在大型仓库中可先只读列出所有候选 Roadmap（跳过构建/依赖目录，兼容 Git 与 SVN，不要求工作区干净）：

```powershell
python "<skill-root>\scripts\run_roadmap.py" --repo "<repo-abs-path>" --list-roadmaps
```

显式指定任意目标文档（支持仓库内相对路径或仓内绝对路径，CLI `--roadmap` 优先级高于 `.roadmap-runner.json` 中的 `roadmap`）：

```powershell
python "<skill-root>\scripts\run_roadmap.py" `
  --repo "<repo-abs-path>" `
  --roadmap "modules/inventory/Roadmap.md" `
  --lint
```

### 1.2 交接目录自动隔离与显式声明

不同 Roadmap 的交接文档按以下优先级解析目录（优先级由高到低）：

1. CLI `--handoff-dir <rel-path>`
2. Roadmap 头部声明：`交接目录：\`modules/inventory/handoff\`` 或 `交接目录：[handoff](handoff)`（亦支持 `Handoff Dir:`）
3. `.roadmap-runner.json` 中的 `"handoff_dir"`
4. 自动隔离默认值：
   - `docs/Roadmap.md` -> `docs/handoff`（保持经典兼容）
   - `<dir>/Roadmap.md` -> `<dir>/handoff`
   - `<dir>/<Roadmap-模块名>.md` -> `<dir>/handoff/<Roadmap-模块名>`（名称含需清洗字符时自动附 6 位哈希后缀避免碰撞；且交接目录仅授权直接子文件，防止 `docs/handoff` 越权改写子目录交接文档）

架构契约按「头部显式 `全局契约:` 链接 > 与 Roadmap 同目录的 `architecture.md` > `docs/architecture.md`」顺序解析。

## 2. 独立模块作用域隔离（兼容已有无关未提交改动）

当工作区已有其他模块或个人未提交改动、但本次 Roadmap 仅针对独立模块时，通过以下任一方式声明作用域（优先级：CLI `--scope` > Roadmap 头部 > 配置 `scope_paths`）：

- **CLI**：`--scope modules/inventory --scope tests/inventory`（可重复传入）
- **Roadmap 头部**（首个阶段行之前）：
  - ``作用范围：`modules/inventory`, `tests/inventory` ``（亦支持 `允许范围:` / `模块范围:` / `Scope:` / `Allowed Paths:`，支持逗号/分号分隔或相对 Roadmap 目录的 `./`、`../` 路径）
- **项目配置** `.roadmap-runner.json`：`"scope_paths": ["modules/inventory", "tests/inventory"]`

启用作用域隔离后的安全保障：

1. **有效可写白名单**：声明的 `scope_paths` + 目标 `roadmap` 文件本身 + 解析后的 `handoff_dir` 直接子文件（门禁 3 强制校验 `handoff_doc` 必须直接位于 `handoff_dir/` 内且属于本阶段实际变更；若 `[PLAN]` 阶段需写入外部 Spec 目录，请将该目录一并加入 `--scope` / `作用范围:`）；`forbid_paths` 与敏感文件红线始终优先于白名单。
2. **启动脏检查分级**：仅检查作用域内是否存在未提交改动；作用域外的已有改动自动隔离并记录基准快照（不阻止启动）。Git 自动提交模式下启用 `--resume-dirty` 会严格核对工作区与 HEAD（若文件已在 HEAD 追踪，读取失败直接 fail-closed 拒跑）的头部安全元数据一致性，再基于可信基线分类脏文件；SVN 与 Git `--no-commit` 本地推进模式则以当前工作区 Roadmap 为准。
3. **快照差分防越界**：每阶段启动前与验收后采集工作区状态、完整文件内容 SHA-256 及元数据签名（Git 额外采集 `git ls-files --stage` 暂存区签名，SVN 对属性变更条目采集 `svn proplist --xml --verbose` 哈希），仅将本阶段差分计入阶段变更；Worker 若修改、删除、还原或替换作用域外文件/暂存区/属性，门禁 2/5 立即拦截停机。
4. **头部防篡改与严校验**：Roadmap 头部 `作用范围:` / `交接目录:` 若缺少反引号或路径越界会在启动前直接拒跑（不静默退化为全仓模式）；启动后锁定基线，禁止 Worker 自行扩大可写范围。
5. **Git 定向提交**：在 Git 仓库启用作用域（或存在作用域外改动）时，门禁 5 使用 `--literal-pathspecs` 仅对本阶段作用域内变更执行 `git add -A -- <stage_files>` + `git commit --only -- <stage_files>`，避免通配符误匹配或混入作用域外未提交/已暂存改动。

## 3. SVN 仓库支持与本地推进模式

### 3.1 自动检测与子目录支持

- `--vcs` 默认为 `auto`：自动按最近 `.git` / `.svn` 标记识别仓库类型，也可显式指定 `--vcs svn` 或 `--vcs git`（SVN 可通过 `--svn-bin` 指定 `svn.exe` 路径）。
- **大型 SVN 单体仓子目录**：Git 保持要求传入仓库根目录；SVN 允许直接将 `--repo` 指向整个工作副本根目录，或直接指向某个模块子目录（`svn info`/`svn status`/`svn proplist` 均纯本地 `--non-interactive` 执行，不联网拉取远端日志；`--report-json` 会按整个 `wc_root` 拦截仓内写入）。若作用域外存在未加入 `svn:ignore` 且超过 5000 个文件的未版本控制目录，脚本会 fail-closed 拒跑以避免隔离盲区。
- **并发锁与基线校验**：SVN 锁文件写入系统临时目录（`%TEMP%\roadmap-runner-locks\`），不触碰 `.svn` 内部目录；基线版本检查覆盖入口目录、目标 Roadmap 与各已版本控制 `scope_paths` 根路径的 URL/revision（查询异常时 fail-closed 停机）。

### 3.2 不自动向远端 SVN 提交（安全底线）

- 因为 `svn commit` 会直接推送到远端中央服务器，**SVN 模式始终禁用自动提交**（等价于 `--no-commit`），绝不执行 `svn commit` / `svn update` / `svn switch`。
- 阶段 1–N 在本地工作副本内连续推进，每阶段仍严格执行门禁 1–4（含基线 URL/revision 防漂移、快照差分防越界、交接文档校验、独立验证命令与两轮止损）。
- 每阶段通过后，改动保留在本地工作副本并累计写入战报 `touched_files` 列表，方便人工 `svn diff` 复核后按清单手工提交。
- 若多批推进（例如跑完 `--max-stages 3` 尚未手工提交，准备继续跑下一批），直接追加 `--resume-dirty` 即可基于当前工作副本的 Roadmap 继续推进下一阶段。
- Git 仓库亦支持显式传入 `--no-commit`（或配置 `"no_commit": true`）开启同等本地不自动提交模式。

## 4. `.roadmap-runner.json` 扩展字段示例

```json
{
  "vcs": "auto",
  "roadmap": "modules/inventory/Roadmap.md",
  "handoff_dir": "modules/inventory/handoff",
  "scope_paths": ["modules/inventory", "tests/inventory"],
  "no_commit": false,
  "default_verify_cmd": "pytest tests/inventory",
  "forbid_paths": ["generated", "third_party"],
  "max_stages": 4,
  "timeout": 1200
}
```
