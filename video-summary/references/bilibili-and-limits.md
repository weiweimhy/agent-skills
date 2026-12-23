# B站零登录解析、低摩擦鉴权、双宿主能力路由与总结参考

## 1. B站零登录边界与低摩擦下载生态

### 默认零登录能力（内置纯标准库引擎，无需登录、无需 `BBDown`）

经实测，对于 **公开 UGC 投稿**（普通 UP 主视频，支持完整 URL、裸 `BV` 号与 `b23.tv`/`bili2233.cn` 短链），脚本内置引擎无需任何 Cookie 或第三方下载器即可直接获取：

1. **人工 CC 字幕与官方 AI 字幕（`ai-zh` / `ai-en` 等）**：通过 `GET https://api.bilibili.com/x/v2/dm/view?type=1&oid={cid}&pid={aid}` 直接拿到带有效 `auth_key` 的字幕 JSON 链接（比 `/x/player/wbi/v2` 在匿名态更完整）。
2. **完整全长 1080P30 视频 + 192kbps 音频**：通过 `GET https://api.bilibili.com/x/player/playurl?...&qn=120&fnval=4048&fourk=1&try_look=1&gaia_source=pre-load` 获取 DASH 流，强制附带 `Referer: https://www.bilibili.com/`，在 `[baseUrl] + backupUrl` 中**优先选择官方 `upos-*.bilivideo.com` 节点**避开慢速/不稳定的 PCDN/MCDN（`mcdn.bilivideo.cn`、`mountaintoys.cn`），最后用本地 `ffmpeg -c copy` 无损合流。
3. **多 P 与播放列表防护**：B站多 P 可通过 `-p <页码>` 或 URL `?p=N` 精确选取分 P；`yt-dlp` 默认附加 `--no-playlist` 防整单误拉（需整单请显式传 `--allow-playlist`）。

### 真正仍需登录态的边界与低摩擦方案

仅当目标属于以下范围时才需要登录态：
- **超高规格**：1080P 高码率（`112`）、1080P60（`116`）、4K（`120`）、HDR/杜比/8K、Hi-Res；
- **受限内容**：PGC 番剧（免费集匿名锁 480P、会员集仅试看）、PUGV 付费课程、充电专属视频、B站官方 AI 摘要接口。

低摩擦登录与日常生态推荐（注意：Windows Edge/Chrome 127+ 启用了 **App-Bound Encryption (ABE)**，会拦截 `yt-dlp --cookies-from-browser edge/chrome`）：

| 场景 | 推荐工具 / 方案 | 说明 |
| --- | --- | --- |
| **CLI 自动化（4K / 番剧 / YouTube 全站）** | **`yt-dlp`** + Firefox 登录一次 (`--cookies-from-browser firefox`) 或 Edge 扩展导出的 `cookies.txt` (`--cookies` / `VIDEO_SUMMARY_COOKIES`) | Firefox 不受 Chromium ABE 限制，一次登录长期复用；脚本检测到 `--cookies` 或 `--cookies-from-browser` 且已装 `yt-dlp` 时自动走 `yt-dlp` |
| **浏览器日常人工随手下载（零额外登录）** | Edge + Tampermonkey + **`the1812/Bilibili-Evolved`** | 直接复用网页登录态，网页能看 4K 就能下 4K |
| **桌面批量 GUI（含弹幕/字幕/MCP）** | **`ScottSloan/Bili23-Downloader`** | 活跃维护的开源跨平台 GUI，支持扫码/粘贴 Cookie 登录与内置 MCP Server |
| **历史遗留 CLI（不再默认推荐）** | `nilaoda/BBDown`（已于 2026-05 归档） | 停更且无自动续期，未登录退化 480P；仅保留 `--engine bbdown` 兼容已安装用户。若偏爱 BBDown 交互且需自动续期，可关注社区分支 `KaiHuaDou/BBDownNext`（带 `refresh_token` 续期，体量较小） |

- **安全边界**：绝不把 `cookies.txt`、`SESSDATA` 提交到任何 Git 仓库，也不在对话/日志中明文回显 Cookie 值。

## 2. Antigravity 与 Codex 双宿主能力与体积路由

| 宿主 / 入口 | 真实能力边界 | 推荐解析策略 |
| --- | --- | --- |
| **Antigravity Agent（原生 `read_file`）** | 单文件上限 **100 MB**；文本按行分窗（每次 800 行 / 46 KB）；视频原生支持 `VideoOptions`（`frames` / `audio` / `transcript` + 自定义 `FPS` 与时间窗）；音频原生支持 `AudioOptions`（单窗最长 30 分钟） | 优先 Tier 1 零登录字幕；无字幕且文件 ≤ 100 MB 时直接 `download --mode audio` 拉 192k 音轨并用 `read_file` 读音频层，不必强装 `faster-whisper` 或强压 18 MB；代码/PPT 细节再辅以 Tier 2 原画关键帧（**每轮 ≤ 4 张分批读图**） |
| **Codex CLI** | 无原生 MP4/音频读入能力，擅长读文本与图片 | 固定走 **Tier 1 字幕 / 本地 ASR 文本 + Tier 2 `keyframes` 原画关键帧**（同样遵守每轮 ≤ 4 张分批读图）；不要依赖整段压缩 MP4 |
| **UI 手动附件 / 旧版受限宿主** | 聊天附件常见限制：视频 ≤ 20 MB、文本 ≤ 1 MB | 使用 `split-text --max-text-kb 800` 按时间戳边界切分文本，或 `compress --max-mb 18` 压制并自动切分为 `*_part_001.mp4`...（`yuv420p`、不放大竖屏） |

## 3. 本地视频入口、ASR 兜底与缓存清理

- **本地视频探测与内嵌字幕提取**：
  - 使用 `probe --input "<LOCAL_VIDEO>"` 查看分辨率、像素格式、音轨与内嵌字幕流；
  - 若 MKV/MP4 内含文本字幕（SRT/VTT/ASS/mov_text），加 `--extract-sub` 直接无损拷贝导出并转为带时间戳 Markdown。
- **CPU 友好的本地 ASR 兜底（无字幕且需独立逐字稿时）**：

  ```powershell
  pip install faster-whisper
  python "<skill-dir>/scripts/video_pipeline.py" asr --input "<AUDIO_FILE>" --model small --device cpu --compute-type int8
  ```

  - `--language` 默认留空（自动检测语言，避免把英文教程误转中文），需锁语言时显式传 `--language zh` 或 `--language en`；可用 `--initial-prompt "Agent, MCP, Prompt, TypeScript"` 提升中英混讲术语准确率。
  - 若国内网络下载 HuggingFace 模型失败，可先配置 `HF_ENDPOINT=https://hf-mirror.com` 或将 `--model` 指向已下载的本地模型目录。
  - 运行 `doctor` 可顺带查看当前 Python 版本、CUDA 检测与 `ffmpeg_whisper_filter` 状态；脚本严禁静默安装任何依赖。
- **临时缓存治理**：
  - 所有默认下载、抽帧与压缩产物均落在系统临时目录 `video-summary` 下，不污染项目仓；定期用 `clean --older-than-days 7 --dry-run` 预览并清理过期大文件。

## 4. AI 使用类视频推荐总结模板

对话输出默认采用以下结构；用户确认沉淀到提笔书时，先读笔记库根 `AGENTS.md`，再交由 `tibishu-notes` 补齐标准 Blog front matter 并运行 `Validate-TibishuNote.ps1`（严禁在永久笔记中写入 `%TEMP%` 临时关键帧路径）：

```markdown
# <视频标题> - 要点总结

- **来源**：<B站 / YouTube / 本地视频> | [原视频链接](<URL>)
- **UP 主 / 频道**：<作者> | **时长**：<MM:SS> | **发布日期**：<YYYY-MM-DD>
- **证据来源**：<B站零登录 AI/CC 字幕 / yt-dlp 字幕 / 内嵌字幕 / 本地 ASR / 1080P 关键帧 N 张 / 原生视频音频层>

## 一句话核心结论

<2~3 句概括视频解决什么问题、核心方法是什么、值不值得复现>

## 提到的工具、模型与链接

- **工具/仓库名**：用途说明（附简介中的真实链接）

## 核心步骤 / 可复用 Prompt 与命令

1. ...

## 关键时间戳大纲

- `[00:00]` ...

## 适用边界、踩坑与待核实

- **视频原话提到的限制**：...
- **未在字幕/画面中确认的细节**：...
```

## 5. 调研参考（上游 GitHub 项目）

- [yt-dlp/yt-dlp](https://github.com/yt-dlp/yt-dlp)：跨站点元数据、字幕与音视频流下载底座（B站内置 `wbi/playurl + try_look=1`）。
- [ScottSloan/Bili23-Downloader](https://github.com/ScottSloan/Bili23-Downloader)：活跃的开源 B站跨平台 GUI 下载器（含字幕/弹幕与内置 MCP Server）。
- [the1812/Bilibili-Evolved](https://github.com/the1812/Bilibili-Evolved)：高活跃浏览器油猴脚本，复用网页态免额外登录。
- [Roxy-ljy/bilibili-video-summary-skill](https://github.com/Roxy-ljy/bilibili-video-summary-skill) / [RookieCuzz/codex-bilibili-skills](https://github.com/RookieCuzz/codex-bilibili-skills) / [JefferyHcool/BiliNote](https://github.com/JefferyHcool/BiliNote)：字幕时间戳对齐与关键帧辅助总结思路。
