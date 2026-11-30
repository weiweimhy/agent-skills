# 发布事故应急与回退指引 (Rollback & Yanking)

Git 标签与公开制品具有强公共缓存（Go Module Proxy、npm CDN、下游锁定等）。**严禁直接删除或强制覆盖远端公共 Git 标签**。出现故障版本时，按以下三级止损策略处理：

## 1. 优先策略：向前修复 (Roll-forward)

在大多数场景下，最安全的方式是**立即发布 Patch 补丁版本**（如 `v1.2.1` 修复 `v1.2.0`），并在新版本的 Release Notes 顶端标明修复了 `v1.2.0` 的重大缺陷，建议所有用户升级。

## 2. 包管理器废弃与下架 (Deprecate / Yank)

在不破坏已锁定下游构建的前提下，阻止新安装解析到故障版本：

- **npm**: 废弃故障版本，安装时给出警告：
  ```bash
  npm deprecate my-package@1.2.0 "存在关键缺陷，请升级至 >=1.2.1"
  ```
- **Cargo (Rust)**: 从 crates.io 撤包（已有 lockfile 可继续使用，阻止新项目依赖）：
  ```bash
  cargo yank --vers 1.2.0
  # 若误操作撤回：
  cargo yank --vers 1.2.0 --undo
  ```
- **PyPI (Python)**:
  通过 PyPI Web 控制台在版本管理中标记 **Yank Release** 并附带原因（pip 不会默认解析 yank 过的版本）。
- **Docker 镜像**:
  重新构建修复版本并把 `latest` 指针移动到正确版本，避免使用者拉取到带毒镜像。

## 3. GitHub Release 状态标记与说明更新

如果已在 GitHub 发布了 Release：

1. **编辑 Release 标题与正文**：
   - 标题前缀加入警告：`[YANKED / DO NOT USE] v1.2.0 - ...`
   - 在正文首行加入 GitHub Alert：
     ```markdown
     > [!CAUTION]
     > 本版本存在已知严重问题（见 #Issue），请直接使用 v1.2.1 或降级至 v1.1.0。
     ```
2. **勾选 Pre-release 或转为 Draft**：
   - 在 Release 编辑页面勾选 **Set as a pre-release**，避免其被 GitHub 标记为当前仓库的 `Latest` 发布。
