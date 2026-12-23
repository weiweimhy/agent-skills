---
name: video-summary
description: Extract metadata, subtitles, transcripts, compressed video chunks, local embedded subtitles, and HD keyframes from Bilibili (zero-login 1080P30 & CC/AI subtitles, including bare BV IDs), b23.tv, YouTube, or local videos for structured AI summarization and optional Tibishu note archival. Use when summarizing video URLs or local video/audio transcripts, especially AI/coding tutorials needing HD code or PPT inspection across Codex and Antigravity.
---

# Video Summary（本地开源视频解析与总结）

以纯本地开源工具流（内置零登录 B站直连引擎 + `ffmpeg`/`ffprobe` + 按需 `yt-dlp` 及可选本地 CPU ASR）完成视频证据采集与结构化总结，按 **Antigravity 原生 `read_file`**、**UI 手动附件**与 **Codex CLI** 三类宿主能力分层路由；默认先在对话中输出总结，经用户确认后再衔接 `tibishu-notes` 入库。

## 核心护栏

- **严禁把二进制或凭据放进技能库**：不内置 `yt-dlp`、`ffmpeg`、`cookies.txt` 或登录缓存，也不静默安装包。
- **B站默认零登录直出**：公开 UGC 投稿已由脚本内置纯标准库引擎直接零登录获取 **人工 CC / 官方 AI 字幕**（`/x/v2/dm/view`）与 **1080P30 + 192k 音频**（`try_look=1` + 优先官方 `upos` 节点避开 PCDN），不再要求安装或扫码登录已归档的 `BBDown`。仅当目标为 4K/1080P60/番剧(PGC)/付费课(PUGV)/充电专属时，才提示用户按需提供 Cookie（如 Firefox 登录一次 + `yt-dlp --cookies-from-browser firefox` 或 Edge 导出 `cookies.txt`）。
- **绝不靠浏览器拖进度条盲截几十张图**：先拿逐字稿/字幕，再按需精准抽少量原画帧或读取视频窗。
- **单轮读图 ≤ 4 张**：抽帧上限默认 8 张，但读取关键帧时必须**每轮 ≤ 4 张分批读图并沉淀文字结论**。
- **严禁凭标题脑补内容**：若字幕、ASR 与画面采集均失败，如实报告缺口并请用户补充字幕或凭据。

## 宿主能力路由（先选路径再执行）

- **Antigravity Agent（原生 `read_file`）**：单文件上限 100 MB，文本自动按行分窗，音视频支持 `VideoOptions`（`frames` / `audio` / `transcript`）与 `AudioOptions`（单窗 30 分钟）；无字幕视频可直接读 `download --mode audio` 拉取的 192k 音轨，无需强装 `faster-whisper` 或强压 18 MB。
- **Codex CLI**：无原生 MP4 读入能力，固定走「Tier 1 字幕/ASR 文本 + Tier 2 `keyframes` 原画关键帧」。
- **UI 手动附件 / 受限环境**：保留 `split-text`（`800 KB`）与 `compress`（`18 MB`）兼容切分。

## 执行工作流

所有命令统一通过内置脚本调用（默认输出到系统临时目录 `video-summary` 下，不污染当前代码仓）：

### 1. 环境预检与本地媒体探测（按需）

```powershell
# 检查本机内置 B站引擎 / ffmpeg / ffprobe / yt-dlp / Python / ffmpeg whisper 滤镜
python "<skill-dir>/scripts/video_pipeline.py" doctor

# 本地视频探测流信息，并可选直接提取内嵌文本字幕（MKV/MP4）
python "<skill-dir>/scripts/video_pipeline.py" probe --input "<LOCAL_VIDEO>" --extract-sub
```

### 2. Tier 1：抓元数据、简介链接与字幕（默认首选）

支持完整 URL 与裸 `BV` 号；B站默认零登录直连 `/x/web-interface/view` + `/x/v2/dm/view`（即使未装 `yt-dlp` 也能直接拿到人工 CC 与 `ai-zh` AI 字幕）；多 P 可传 `-p <页码>`，YouTube/多站点走 `yt-dlp` 并默认 `--no-playlist`：

```powershell
python "<skill-dir>/scripts/video_pipeline.py" fetch --url "<VIDEO_URL_OR_BVID>" --max-text-kb 800
```

- 已有超大本地字幕/转写文本需切分（不覆写原文件）：

```powershell
python "<skill-dir>/scripts/video_pipeline.py" split-text --input "<TRANSCRIPT_FILE>" --max-text-kb 800
```

### 3. Tier 2：高清代码 / PPT 画面解析（原画精准抽帧）

需看清代码、命令、Prompt 或架构图时，下载高清视频（B站默认零登录直出 1080P30 MP4；提供 `--cookies`/`--cookies-from-browser` 且已装 `yt-dlp` 时自动切 `yt-dlp` 解锁 4K/大会员），再抽 **原分辨率 JPG**（最多 8 张，分批每轮 ≤ 4 张读图）：

```powershell
python "<skill-dir>/scripts/video_pipeline.py" download --url "<VIDEO_URL_OR_BVID>" --mode video

# 优先：按逐字稿时间戳精准截原画
python "<skill-dir>/scripts/video_pipeline.py" keyframes --input "<HD_MP4>" --mode timestamps --timestamps "02:15,06:40,11:05"

# 备选：场景切变自动抽原画（默认 1fps 预采样提速；渐变无切变时自动等间隔兜底）
python "<skill-dir>/scripts/video_pipeline.py" keyframes --input "<HD_MP4>" --mode scene --threshold 0.35 --max-frames 8
```

### 4. Tier 3：整段视频多模态压缩与切片（兼容 20 MB 上传上限）

需要低体积 MP4（如 UI 手动上传或超 100 MB 源视频压小）时，使用兼容 `yuv420p` 配方压缩（不放大竖屏，超 `18 MB` 自动切分为 1 起始 `*_part_001.mp4`...）：

```powershell
python "<skill-dir>/scripts/video_pipeline.py" compress --input "<HD_MP4>" --max-mb 18
```

### 5. 无字幕兜底（可选 CPU ASR）与缓存清理

仅在非 Antigravity 宿主或需本地可复用逐字稿时触发 ASR（默认自动检测语言，可用 `--initial-prompt` 注入专有术语；缺包不静默安装）：

```powershell
python "<skill-dir>/scripts/video_pipeline.py" asr --input "<AUDIO_FILE>" --model small --device cpu --compute-type int8 --max-text-kb 800

# 按需清理系统临时目录 video-summary 下过期大文件（先 --dry-run 预览）
python "<skill-dir>/scripts/video_pipeline.py" clean --older-than-days 7 --dry-run
```

## 总结输出与提笔书入库

1. **默认先在对话中输出中文结构化总结**，明确标出证据来源（B站零登录 AI/CC 字幕、`yt-dlp` 字幕、内嵌字幕、ASR、高清关键帧或音频流），严禁混同视频原话与外部补充。
2. 针对 **AI 使用 / 编程教程类视频**，固定提炼：**一句话核心结论**、**视频信息与简介工具/仓库链接**、**核心方法 / 实操步骤 / 可复用 Prompt 或命令**、**关键时间戳大纲**、**适用边界、踩坑点与待核实项**。
3. **仅在用户确认存入笔记库后**，先读取笔记库根目录 `AGENTS.md`（遵循目录与受控标签规范），再调用 `tibishu-notes` 补齐 Blog front matter 并运行 `Validate-TibishuNote.ps1`；**严禁在永久笔记中引用 `%TEMP%` 下的临时关键帧路径**。

## 按需参考

- B站零登录边界、UPOS/PCDN 策略、低摩擦登录与生态工具对照、双宿主路由、ASR 排障与总结模板：见 [B站高清解析与宿主限制参考](references/bilibili-and-limits.md)。
