#!/usr/bin/env python3
"""
Local open-source video parsing, subtitle/transcript chunking, Antigravity-safe
compression/splitting, HD keyframe extraction, local media probing/cleanup, and
optional CPU ASR pipeline.

Zero third-party Python dependencies for core subcommands (stdlib only).
External CLI tools (yt-dlp, ffmpeg, ffprobe, optional BBDown) are discovered
at runtime and never bundled or silently installed.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import importlib.util
import json
import locale
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import parse_qs, urlparse


def configure_stdio() -> None:
    """Ensure UTF-8 output on Windows PowerShell terminals."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def decode_bytes(data: bytes) -> str:
    """Decode subprocess bytes robustly across Windows and Unix locales."""
    encodings = ["utf-8", locale.getpreferredencoding(False), "gb18030", "utf-8-sig"]
    seen = set()
    for enc in encodings:
        if not enc:
            continue
        low = enc.lower()
        if low in seen:
            continue
        seen.add(low)
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def run_cmd(
    cmd: Sequence[str],
    cwd: Optional[Path] = None,
    timeout: int = 300,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str]:
    """Run a subprocess and return (returncode, stdout_text, stderr_text)."""
    merged_env = os.environ.copy()
    merged_env.setdefault("PYTHONUTF8", "1")
    merged_env.setdefault("PYTHONIOENCODING", "utf-8")
    if env:
        merged_env.update(env)
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            timeout=timeout,
            env=merged_env,
        )
        return proc.returncode, decode_bytes(proc.stdout), decode_bytes(proc.stderr)
    except subprocess.TimeoutExpired as exc:
        out_bytes = (
            exc.stdout
            if isinstance(exc.stdout, bytes)
            else (exc.stdout.encode("utf-8", errors="replace") if isinstance(exc.stdout, str) else b"")
        )
        err_bytes = (
            exc.stderr
            if isinstance(exc.stderr, bytes)
            else (exc.stderr.encode("utf-8", errors="replace") if isinstance(exc.stderr, str) else b"")
        )
        err_text = decode_bytes(err_bytes).strip()
        timeout_msg = f"Command timed out after {timeout}s"
        combined_err = f"{timeout_msg}: {err_text}" if err_text else timeout_msg
        return 124, decode_bytes(out_bytes), combined_err


def find_bbdown() -> Optional[str]:
    """Locate BBDown via environment variable or PATH (case-insensitive)."""
    env_bin = os.environ.get("BBDOWN_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    for name in ("bbdown", "BBDown", "BBDown.exe", "bbdown.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def find_cookie_file(explicit: Optional[str]) -> Optional[str]:
    """Resolve explicit cookie file or user environment variable without exposing contents."""
    candidates = [
        explicit,
        os.environ.get("VIDEO_SUMMARY_COOKIES"),
        os.environ.get("BILIBILI_COOKIES_FILE"),
    ]
    for item in candidates:
        if item and Path(item).is_file():
            return str(Path(item).resolve())
    return None


BILIBILI_ALLOWED_HOSTS = frozenset({"bilibili.com", "b23.tv", "bili2233.cn"})
BARE_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
SELECT_PAGE_RE = re.compile(r"^[0-9A-Za-z,_:-]+$")
TEXT_SUBTITLE_CODECS = frozenset({"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text", "ttml"})


def validate_video_url(url: str) -> str:
    """Validate that a user-supplied video URL uses http/https (or strict bare BV ID) and cannot inject CLI flags."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("URL cannot be empty.")
    if cleaned.startswith("-"):
        raise ValueError("URL cannot start with '-' (potential CLI argument injection).")
    if re.search(r"[\s\x00-\x1f\x7f]", cleaned):
        raise ValueError("URL cannot contain whitespace or control characters.")
    if BARE_BVID_RE.fullmatch(cleaned):
        return f"https://www.bilibili.com/video/{cleaned}"
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{scheme or 'missing'}': only http and https are allowed.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL must include a valid hostname.")
    return cleaned


def validate_select_page(select_page: Optional[str]) -> Optional[str]:
    """Validate BBDown -p/--select-page selector to prevent argument injection."""
    if not select_page:
        return None
    cleaned = select_page.strip()
    if not cleaned:
        return None
    if cleaned.startswith("-") or not SELECT_PAGE_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid --select-page value: {select_page!r}")
    return cleaned


def is_bilibili_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    if (parsed.scheme or "").lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    return any(host == allowed or host.endswith(f".{allowed}") for allowed in BILIBILI_ALLOWED_HOSTS)


def sanitize_error_text(text: str, cookie_file: Optional[str] = None) -> str:
    """Redact cookie file paths, auth headers, and token query parameters from stderr snippets."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    if cookie_file:
        cleaned = cleaned.replace(cookie_file, "<cookies-file>")
        cleaned = cleaned.replace(cookie_file.replace("\\", "/"), "<cookies-file>")
    cleaned = re.sub(
        r"(?i)(--cookies(?:=|\s+))(?:\"[^\"]+\"|'[^']+'|\S+)",
        r"\1<cookies-file>",
        cleaned,
    )
    cleaned = re.sub(
        r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"'`]+",
        r"\1[REDACTED]",
        cleaned,
    )
    cleaned = re.sub(
        r"(?i)([?&](?:access_token|refresh_token|token|auth|api_key|key|sig|signature|secret|sessdata|bili_jct)=)[^&\s\"'`]+",
        r"\1[REDACTED]",
        cleaned,
    )
    cleaned = re.sub(
        r"(?i)\b(cookie\s*:\s*|sessdata=|bili_jct=)[^\r\n;\"']+",
        r"\1[REDACTED]",
        cleaned,
    )
    return cleaned


def extract_bvid(text: str) -> Optional[str]:
    match = re.search(r"(BV[0-9A-Za-z]{10})", text or "")
    return match.group(1) if match else None


def extract_youtube_id(url: str) -> Optional[str]:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    path_parts = [p for p in parsed.path.split("/") if p]
    yt_id_re = re.compile(r"^[0-9A-Za-z_-]{11}$")

    if host == "youtu.be" or host.endswith(".youtu.be"):
        if path_parts and yt_id_re.fullmatch(path_parts[0]):
            return path_parts[0]
        return None

    if host == "youtube.com" or host.endswith(".youtube.com"):
        v_vals = parse_qs(parsed.query).get("v") or []
        if v_vals and yt_id_re.fullmatch(v_vals[0]):
            return v_vals[0]
        if len(path_parts) >= 2 and path_parts[0] in ("shorts", "embed", "live", "v"):
            if yt_id_re.fullmatch(path_parts[1]):
                return path_parts[1]
    return None


def extract_video_id_hint(url: str) -> str:
    """Derive a collision-resistant directory slug for a video URL."""
    bvid = extract_bvid(url)
    if bvid:
        return bvid
    yt_id = extract_youtube_id(url)
    if yt_id:
        return yt_id
    digest = hashlib.sha1((url or "").encode("utf-8")).hexdigest()[:10]
    return f"url_{digest}"


def sanitize_filename(name: str, fallback: str = "video") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
    if not cleaned:
        return fallback
    return cleaned[:80]


def format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def parse_timestamp_to_seconds(ts: str) -> float:
    raw = ts.strip()
    if not raw:
        raise ValueError("Empty timestamp")
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return float(raw)
    parts = raw.split(":")
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    raise ValueError(f"Unsupported timestamp format: {ts}")


def format_ts_slug(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}h{minutes:02d}m{secs:02d}s"
    return f"{minutes:02d}m{secs:02d}s"


def extract_links_from_text(text: str) -> List[str]:
    """Extract deduplicated HTTP(S) links while respecting CJK punctuation and balanced parentheses."""
    if not text:
        return []
    raw_links = re.findall(r"https?://[^\s<>\[\]\"'，。；！？、（）【】《》“”‘’「」『』]+", text)
    seen = set()
    result: List[str] = []
    for link in raw_links:
        trimmed = link.rstrip(".,;:!?")
        while trimmed.endswith(")") and trimmed.count(")") > trimmed.count("("):
            trimmed = trimmed[:-1].rstrip(".,;:!?")
        if trimmed and trimmed not in seen:
            seen.add(trimmed)
            result.append(trimmed)
    return result


def is_edge_or_chrome_abe_error(stderr: str) -> bool:
    """Detect Windows Chromium App-Bound Encryption or locked cookie DB errors."""
    low = (stderr or "").lower()
    markers = (
        "app-bound",
        "failed to decrypt",
        "dpapi",
        "could not copy chrome cookie database",
        "could not copy edge cookie database",
        "could not find edge cookies",
        "cookie database",
    )
    if any(m in low for m in markers):
        return True
    if "cookie" in low and ("permission denied" in low or "access is denied" in low):
        return True
    return False


def make_bbdown_install_prompt(reason: str) -> Dict[str, Any]:
    return {
        "type": "optional_tool_install",
        "tool": "bbdown",
        "reason": reason,
        "install_commands": [
            "scoop install bbdown",
            "winget install nilaoda.BBDown",
        ],
        "login_command": "BBDown login",
        "alternative": "在 Edge 使用 Get cookies.txt LOCALLY 导出 cookies.txt 并通过 --cookies 或 VIDEO_SUMMARY_COOKIES 传入，或改用 Firefox (--cookies-from-browser firefox)。",
    }


def detect_ffmpeg_whisper_filter(ffmpeg_path: Optional[str]) -> bool:
    if not ffmpeg_path:
        return False
    rc, out, _err = run_cmd([ffmpeg_path, "-hide_banner", "-h", "filter=whisper"], timeout=10)
    return rc == 0 and "filter whisper" in out.lower()


def detect_tools() -> Dict[str, Any]:
    ytdlp = shutil.which("yt-dlp")
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    bbdown = find_bbdown()
    node = shutil.which("node")
    nvidia_smi = shutil.which("nvidia-smi")
    faster_whisper = importlib.util.find_spec("faster_whisper") is not None
    cookie_env = find_cookie_file(None)

    return {
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "yt_dlp": {"installed": bool(ytdlp), "path": ytdlp},
        "ffmpeg": {"installed": bool(ffmpeg), "path": ffmpeg},
        "ffprobe": {"installed": bool(ffprobe), "path": ffprobe},
        "ffmpeg_whisper_filter": detect_ffmpeg_whisper_filter(ffmpeg),
        "bbdown": {"installed": bool(bbdown), "path": bbdown},
        "node": {"installed": bool(node), "path": node},
        "cuda_gpu_detected": bool(nvidia_smi),
        "faster_whisper": {"installed": faster_whisper},
        "cookie_file_env_configured": bool(cookie_env),
    }


# Whitelist only real WebVTT / SRT / HTML subtitle formatting tags so code generics
# like List<string>, Vec<u8>, or comparisons like x < y and y > z are preserved intact.
SUBTITLE_SIMPLE_TAG_RE = re.compile(r"</?(?:i|b|u|ruby|rt)\s*>|<br\s*/?>", re.IGNORECASE)
SUBTITLE_ATTR_TAG_RE = re.compile(r"</?(?:c(?:\.[^>\s]+)?|v|lang|font|span)(?:\s[^>]*)?>", re.IGNORECASE)
VTT_INLINE_TS_RE = re.compile(r"<\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}>")


def strip_subtitle_markup(text: str) -> str:
    cleaned = re.sub(r"\{\\[^}]*\}", "", text)  # ASS override tags
    cleaned = VTT_INLINE_TS_RE.sub("", cleaned)  # WebVTT inline word timestamps
    cleaned = SUBTITLE_SIMPLE_TAG_RE.sub("", cleaned)
    cleaned = SUBTITLE_ATTR_TAG_RE.sub("", cleaned)
    cleaned = html.unescape(cleaned).replace("\xa0", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def parse_vtt_or_srt(content: str) -> List[Tuple[float, str]]:
    """Parse WebVTT or SRT subtitle text into deduplicated (start_seconds, text) tuples."""
    entries: List[Tuple[float, str]] = []
    blocks = re.split(r"\r?\n\r?\n+", content.strip())
    ts_pattern = re.compile(
        r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
    )
    prev_lines: List[str] = []
    last_text = ""

    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION", "KIND:", "LANGUAGE:")):
            continue

        ts_idx = -1
        start_sec = 0.0
        for idx, line in enumerate(lines):
            m = ts_pattern.search(line)
            if m:
                ts_idx = idx
                h = int(m.group(1) or 0)
                mi = int(m.group(2))
                s = int(m.group(3))
                ms = int(m.group(4))
                start_sec = h * 3600 + mi * 60 + s + ms / 1000.0
                break
        if ts_idx < 0:
            continue

        body_lines = lines[ts_idx + 1 :]
        cleaned_lines = [strip_subtitle_markup(ln) for ln in body_lines]
        cleaned_lines = [ln for ln in cleaned_lines if ln]
        if not cleaned_lines:
            continue

        joined = " ".join(cleaned_lines)
        if cleaned_lines == prev_lines or joined == last_text:
            continue

        # Handle YouTube-style multi-line rolling captions via longest suffix/prefix line overlap
        overlap = 0
        max_k = min(len(prev_lines), len(cleaned_lines))
        for k in range(max_k, 0, -1):
            if prev_lines[-k:] == cleaned_lines[:k]:
                overlap = k
                break

        if overlap > 0:
            remaining = cleaned_lines[overlap:]
            if remaining:
                # Handle progressive word expansion on the newest rolling line
                if prev_lines and remaining[0].startswith(prev_lines[-1]) and len(remaining[0]) > len(prev_lines[-1]):
                    delta = remaining[0][len(prev_lines[-1]) :].strip()
                    tail = ([delta] if delta else []) + remaining[1:]
                    emit_text = " ".join(tail).strip()
                else:
                    emit_text = " ".join(remaining).strip()
                if emit_text:
                    entries.append((start_sec, emit_text))
            prev_lines = cleaned_lines
            last_text = joined
            continue

        # Handle single-line incremental growth common in rolling auto-captions
        if len(cleaned_lines) == 1 and prev_lines and cleaned_lines[0].startswith(prev_lines[-1]):
            delta = cleaned_lines[0][len(prev_lines[-1]) :].strip()
            if delta:
                entries.append((start_sec, delta))
            prev_lines = cleaned_lines
            last_text = joined
            continue

        if last_text and joined.startswith(last_text) and len(joined) > len(last_text):
            delta = joined[len(last_text) :].strip()
            if delta:
                entries.append((start_sec, delta))
            prev_lines = cleaned_lines
            last_text = joined
            continue

        # Suppress bare suffix repeat when a multi-line caption collapses to its final line
        if last_text and last_text.endswith(joined) and len(joined) < len(last_text):
            prev_lines = cleaned_lines
            last_text = joined
            continue

        entries.append((start_sec, joined))
        prev_lines = cleaned_lines
        last_text = joined

    return entries


def parse_bcc_json(content: str) -> List[Tuple[float, str]]:
    """Parse Bilibili BCC JSON subtitle format."""
    data = json.loads(content)
    body = data.get("body") if isinstance(data, dict) else data
    if not isinstance(body, list):
        return []
    entries: List[Tuple[float, str]] = []
    last_text = ""
    for item in body:
        if not isinstance(item, dict):
            continue
        raw_text = item.get("content") or item.get("text") or ""
        text = strip_subtitle_markup(str(raw_text))
        if not text or text == last_text:
            continue
        start_sec = float(item.get("from", item.get("start", 0.0)) or 0.0)
        entries.append((start_sec, text))
        last_text = text
    return entries


def parse_json3(content: str) -> List[Tuple[float, str]]:
    """Parse YouTube JSON3 subtitle format."""
    data = json.loads(content)
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return []
    entries: List[Tuple[float, str]] = []
    last_text = ""
    for ev in events:
        if not isinstance(ev, dict):
            continue
        segs = ev.get("segs")
        if not isinstance(segs, list):
            continue
        raw_text = "".join(str(seg.get("utf8") or "") for seg in segs if isinstance(seg, dict))
        text = strip_subtitle_markup(raw_text)
        if not text or text == last_text:
            continue
        start_ms = float(ev.get("tStartMs") or 0.0)
        entries.append((start_ms / 1000.0, text))
        last_text = text
    return entries


def parse_ass(content: str) -> List[Tuple[float, str]]:
    """Parse ASS/SSA Dialogue events."""
    entries: List[Tuple[float, str]] = []
    last_text = ""
    for line in content.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        start_raw = parts[1].strip()
        try:
            start_sec = parse_timestamp_to_seconds(start_raw)
        except ValueError:
            start_sec = 0.0
        text = strip_subtitle_markup(parts[9].replace("\\N", " ").replace("\\n", " "))
        if not text or text == last_text:
            continue
        entries.append((start_sec, text))
        last_text = text
    return entries


def parse_subtitle_file(path: Path) -> List[Tuple[float, str]]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    suffix = path.suffix.lower()
    if suffix in (".vtt", ".srt"):
        return parse_vtt_or_srt(raw)
    if suffix == ".json3":
        try:
            return parse_json3(raw)
        except Exception:
            return []
    if suffix in (".bcc", ".json"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("events"), list):
                return parse_json3(raw)
            return parse_bcc_json(raw)
        except Exception:
            return []
    if suffix in (".ass", ".ssa"):
        return parse_ass(raw)
    # Fallback plain text lines
    return [(0.0, ln.strip()) for ln in raw.splitlines() if ln.strip()]


def render_transcript_markdown(
    entries: Sequence[Tuple[float, str]],
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    lines: List[str] = []
    if metadata:
        title = metadata.get("title") or "Untitled Video"
        lines.append(f"# {title}")
        lines.append("")
        if metadata.get("webpage_url"):
            lines.append(f"- URL: {metadata['webpage_url']}")
        if metadata.get("channel"):
            lines.append(f"- Channel: {metadata['channel']}")
        if metadata.get("duration"):
            lines.append(f"- Duration: {metadata['duration']}")
        if metadata.get("upload_date"):
            lines.append(f"- Upload Date: {metadata['upload_date']}")
        lines.append("")
        lines.append("## Transcript")
        lines.append("")
    for start_sec, text in entries:
        lines.append(f"- [{format_timestamp(start_sec)}] {text}")
    lines.append("")
    return "\n".join(lines)


def split_text_by_bytes(
    text: str,
    max_bytes: int,
    preserve_srt_blocks: bool = False,
) -> List[str]:
    """
    Split UTF-8 text into chunks each <= max_bytes at clean line or SRT block boundaries.
    Never slices inside a multi-byte UTF-8 character.
    """
    if max_bytes <= 0:
        return [text]
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return [text]

    if preserve_srt_blocks:
        units = [blk + "\n\n" for blk in re.split(r"\r?\n\r?\n+", text.strip()) if blk.strip()]
    else:
        units = text.splitlines(keepends=True)

    chunks: List[str] = []
    current: List[str] = []
    current_bytes = 0

    def flush() -> None:
        nonlocal current, current_bytes
        if current:
            chunks.append("".join(current))
            current = []
            current_bytes = 0

    for unit in units:
        unit_bytes = len(unit.encode("utf-8"))
        if unit_bytes > max_bytes:
            flush()
            # Character-safe split for an oversized single line
            buf: List[str] = []
            buf_bytes = 0
            for ch in unit:
                ch_b = len(ch.encode("utf-8"))
                if buf and buf_bytes + ch_b > max_bytes:
                    chunks.append("".join(buf))
                    buf = [ch]
                    buf_bytes = ch_b
                else:
                    buf.append(ch)
                    buf_bytes += ch_b
            if buf:
                chunks.append("".join(buf))
            continue

        if current and current_bytes + unit_bytes > max_bytes:
            flush()
        current.append(unit)
        current_bytes += unit_bytes

    flush()
    return chunks


def extract_timestamp_range(chunk_text: str) -> Dict[str, Optional[str]]:
    matches = re.findall(r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]|(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})", chunk_text)
    found = [m[0] or m[1] for m in matches if m[0] or m[1]]
    if not found:
        return {"start": None, "end": None}
    return {"start": found[0], "end": found[-1]}


def write_text_chunks(
    text: str,
    out_dir: Path,
    stem: str,
    suffix: str,
    max_text_kb: int,
    preserve_srt_blocks: bool = False,
    source_path: Optional[Path] = None,
) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n")
    full_path = (out_dir / f"{stem}{suffix}").resolve()
    same_as_source = source_path is not None and full_path == source_path.resolve()

    if same_as_source:
        total_bytes = source_path.stat().st_size
    else:
        full_path.write_text(normalized, encoding="utf-8", newline="\n")
        total_bytes = full_path.stat().st_size

    # Remove stale part files from earlier runs with the same stem
    for stale in out_dir.glob(f"{stem}_part_*{suffix}"):
        if source_path is None or stale.resolve() != source_path.resolve():
            stale.unlink(missing_ok=True)

    max_bytes = max_text_kb * 1024 if max_text_kb > 0 else 0
    if max_bytes <= 0 or total_bytes <= max_bytes:
        ts_range = extract_timestamp_range(normalized)
        return {
            "full_path": str(full_path),
            "total_bytes": total_bytes,
            "max_text_kb": max_text_kb,
            "chunked": False,
            "parts": [
                {
                    "index": 1,
                    "path": str(full_path),
                    "bytes": total_bytes,
                    "lines": len(normalized.splitlines()),
                    "time_range": ts_range,
                }
            ],
        }

    parts_text = split_text_by_bytes(normalized, max_bytes=max_bytes, preserve_srt_blocks=preserve_srt_blocks)
    parts_info: List[Dict[str, Any]] = []
    for idx, chunk in enumerate(parts_text, start=1):
        part_path = out_dir / f"{stem}_part_{idx:03d}{suffix}"
        part_path.write_text(chunk, encoding="utf-8", newline="\n")
        parts_info.append(
            {
                "index": idx,
                "path": str(part_path),
                "bytes": part_path.stat().st_size,
                "lines": len(chunk.splitlines()),
                "time_range": extract_timestamp_range(chunk),
            }
        )

    return {
        "full_path": str(full_path),
        "total_bytes": total_bytes,
        "max_text_kb": max_text_kb,
        "chunked": True,
        "parts": parts_info,
    }


def _parse_fps_ratio(raw: Optional[str]) -> Optional[float]:
    if not raw or raw in ("0/0", "N/A"):
        return None
    if "/" in raw:
        num_s, den_s = raw.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            return round(num / den, 3) if den != 0 else None
        except ValueError:
            return None
    try:
        return round(float(raw), 3)
    except ValueError:
        return None


def probe_media_detailed(path: Path) -> Dict[str, Any]:
    """Query full container, video, audio, and subtitle stream details via ffprobe."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe not found in PATH")
    rc, out, err = run_cmd(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        timeout=60,
    )
    if rc != 0:
        raise RuntimeError(f"ffprobe failed: {err[:300]}")
    data = json.loads(out)
    fmt = data.get("format") or {}
    duration = float(fmt.get("duration") or 0.0)
    video_streams: List[Dict[str, Any]] = []
    audio_streams: List[Dict[str, Any]] = []
    subtitle_streams: List[Dict[str, Any]] = []

    sub_idx = 0
    for st in data.get("streams") or []:
        ctype = st.get("codec_type")
        tags = st.get("tags") or {}
        if ctype == "video":
            video_streams.append(
                {
                    "index": st.get("index"),
                    "codec": st.get("codec_name"),
                    "width": st.get("width"),
                    "height": st.get("height"),
                    "pix_fmt": st.get("pix_fmt"),
                    "fps": _parse_fps_ratio(st.get("avg_frame_rate") or st.get("r_frame_rate")),
                }
            )
        elif ctype == "audio":
            audio_streams.append(
                {
                    "index": st.get("index"),
                    "codec": st.get("codec_name"),
                    "channels": st.get("channels"),
                    "sample_rate": st.get("sample_rate"),
                    "language": tags.get("language"),
                }
            )
        elif ctype == "subtitle":
            codec = (st.get("codec_name") or "").lower()
            subtitle_streams.append(
                {
                    "sub_index": sub_idx,
                    "stream_index": st.get("index"),
                    "codec": codec,
                    "language": tags.get("language"),
                    "title": tags.get("title"),
                    "is_text_subtitle": codec in TEXT_SUBTITLE_CODECS,
                }
            )
            sub_idx += 1

    primary_video = video_streams[0] if video_streams else {}
    file_bytes = path.stat().st_size
    return {
        "duration_seconds": duration,
        "duration": format_timestamp(duration),
        "width": primary_video.get("width"),
        "height": primary_video.get("height"),
        "pix_fmt": primary_video.get("pix_fmt"),
        "fps": primary_video.get("fps"),
        "bytes": file_bytes,
        "size_mb": round(file_bytes / (1024 * 1024), 3),
        "format_name": fmt.get("format_name"),
        "video_streams": video_streams,
        "audio_streams": audio_streams,
        "subtitle_streams": subtitle_streams,
    }


def probe_media(path: Path) -> Dict[str, Any]:
    """Query basic duration and video stream dimensions via ffprobe."""
    detailed = probe_media_detailed(path)
    return {
        "duration_seconds": detailed["duration_seconds"],
        "width": detailed["width"],
        "height": detailed["height"],
        "bytes": detailed["bytes"],
        "size_mb": detailed["size_mb"],
    }


def build_ytdlp_base_cmd(
    cookies: Optional[str],
    cookies_from_browser: Optional[str],
    allow_playlist: bool = False,
) -> List[str]:
    cmd = ["yt-dlp", "--no-warnings"]
    if not allow_playlist:
        cmd.append("--no-playlist")
    if shutil.which("node"):
        cmd.extend(["--js-runtimes", "node"])
    if cookies:
        cmd.extend(["--cookies", cookies])
    elif cookies_from_browser:
        cmd.extend(["--cookies-from-browser", cookies_from_browser])
    return cmd


def choose_best_subtitle_file(sub_dir: Path) -> Optional[Path]:
    exts = (".vtt", ".srt", ".json3", ".bcc", ".json", ".ass")
    excluded_names = {"metadata.json", "manifest.json", "split_manifest.json"}
    files = [
        p
        for p in sub_dir.rglob("*")
        if p.is_file()
        and p.suffix.lower() in exts
        and not p.name.lower().endswith(".info.json")
        and p.name.lower() not in excluded_names
    ]
    if not files:
        return None

    def score(p: Path) -> Tuple[int, int]:
        name = p.name.lower()
        is_ai = any(k in name for k in ("ai-zh", "ai-en", ".ai.", "_ai_", "-ai-"))
        if not is_ai and any(k in name for k in ("zh-cn", "zh-hans", ".zh.", "简体", "简中", "中文", "chinese")):
            lang_score = 50
        elif not is_ai and any(k in name for k in ("zh-tw", "zh-hk", "zh-hant", "繁体", "繁中")):
            lang_score = 45
        elif any(k in name for k in ("ai-zh", "zh-orig")):
            lang_score = 40
        elif "zh" in name:
            lang_score = 35
        elif not is_ai and any(k in name for k in (".en.", "en-", "english", "英文", "英语")):
            lang_score = 25
        elif "ai-en" in name:
            lang_score = 20
        else:
            lang_score = 10
        ext_priority = {".vtt": 6, ".srt": 5, ".json3": 4, ".bcc": 3, ".json": 2, ".ass": 1}.get(p.suffix.lower(), 0)
        return (lang_score, ext_priority)

    files.sort(key=score, reverse=True)
    return files[0]


BILIBILI_DIRECT_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
}
BILIBILI_QN_LABELS: Dict[int, str] = {
    127: "8K 超高清",
    126: "杜比视界",
    125: "HDR 真彩",
    120: "4K 超清",
    116: "1080P 60帧",
    112: "1080P 高码率",
    80: "1080P 高清",
    64: "720P 高清",
    32: "480P 清晰",
    16: "360P 流畅",
}


def load_bilibili_cookie_header(cookie_file: Optional[str]) -> Optional[str]:
    """Load bilibili.com cookies from a Netscape cookies.txt into a Cookie header value (never logged)."""
    if not cookie_file:
        return None
    path = Path(cookie_file)
    if not path.is_file():
        return None
    pairs: List[str] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or (stripped.startswith("#") and not stripped.startswith("#HttpOnly_")):
                continue
            if stripped.startswith("#HttpOnly_"):
                stripped = stripped[len("#HttpOnly_") :]
            parts = stripped.split("\t")
            if len(parts) < 7:
                continue
            domain = parts[0].lstrip(".").lower()
            if domain == "bilibili.com" or domain.endswith(".bilibili.com"):
                name, value = parts[5].strip(), parts[6].strip()
                if name:
                    pairs.append(f"{name}={value}")
    except OSError:
        return None
    return "; ".join(pairs) if pairs else None


def _bili_http_headers(cookie_file: Optional[str] = None) -> Dict[str, str]:
    headers = dict(BILIBILI_DIRECT_HEADERS)
    cookie_hdr = load_bilibili_cookie_header(cookie_file)
    if cookie_hdr:
        headers["Cookie"] = cookie_hdr
    return headers


def _bili_get_json(url: str, cookie_file: Optional[str] = None, timeout: int = 15) -> Dict[str, Any]:
    req = urllib_request.Request(url, headers=_bili_http_headers(cookie_file))
    with urllib_request.urlopen(req, timeout=timeout) as resp:
        return json.loads(decode_bytes(resp.read()))


def _parse_page_number(url: str, select_page: Optional[str]) -> int:
    if select_page:
        first_token = re.split(r"[,:-]", select_page.strip())[0]
        if first_token.isdigit() and int(first_token) >= 1:
            return int(first_token)
    p_vals = parse_qs(urlparse(url).query).get("p") or []
    if p_vals and p_vals[0].isdigit() and int(p_vals[0]) >= 1:
        return int(p_vals[0])
    return 1


def resolve_bilibili_bvid_and_page(
    url: str,
    select_page: Optional[str] = None,
    cookie_file: Optional[str] = None,
) -> Tuple[Optional[str], int, str]:
    """Resolve b23.tv/bili2233.cn short links if needed and return (bvid, page_num, resolved_url)."""
    resolved_url = url
    bvid = extract_bvid(url)
    if not bvid:
        try:
            req = urllib_request.Request(url, headers=_bili_http_headers(cookie_file))
            with urllib_request.urlopen(req, timeout=15) as resp:
                resolved_url = resp.geturl() or url
            bvid = extract_bvid(resolved_url)
        except (urllib_error.URLError, TimeoutError, OSError):
            bvid = None
    page_num = _parse_page_number(resolved_url, select_page)
    return bvid, page_num, resolved_url


def fetch_bilibili_view_info(
    url: str,
    select_page: Optional[str] = None,
    cookie_file: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Fetch Bilibili public UGC metadata (including aid/cid/page) with zero login."""
    bvid, page_num, resolved_url = resolve_bilibili_bvid_and_page(url, select_page=select_page, cookie_file=cookie_file)
    if not bvid:
        return None, f"无法从链接解析 B站 BV 号（番剧/课程等非 UGC 链接请使用 yt-dlp + Cookie）：{resolved_url}"

    api_url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    try:
        payload = _bili_get_json(api_url, cookie_file=cookie_file, timeout=15)
    except (urllib_error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return None, f"B站公开元数据接口请求失败：{sanitize_error_text(str(exc), cookie_file)}"

    if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
        code = payload.get("code") if isinstance(payload, dict) else "unknown"
        msg = payload.get("message") if isinstance(payload, dict) else ""
        return None, f"B站公开元数据接口返回异常 code={code} {msg}".strip()

    data = payload["data"]
    pages = data.get("pages") if isinstance(data.get("pages"), list) else []
    chosen_page: Dict[str, Any] = {}
    if pages:
        for pg in pages:
            if isinstance(pg, dict) and int(pg.get("page") or 0) == page_num:
                chosen_page = pg
                break
        if not chosen_page and isinstance(pages[0], dict):
            chosen_page = pages[0]
            page_num = int(chosen_page.get("page") or 1)

    cid = int(chosen_page.get("cid") or data.get("cid") or 0)
    aid = int(data.get("aid") or 0)
    duration = int(chosen_page.get("duration") or data.get("duration") or 0)
    desc = str(data.get("desc") or "")
    pubdate = data.get("pubdate")
    upload_date = ""
    if isinstance(pubdate, (int, float)) and pubdate > 0:
        upload_date = datetime.fromtimestamp(pubdate, tz=timezone.utc).strftime("%Y%m%d")
    owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
    resolved_bvid = str(data.get("bvid") or bvid)
    title = str(data.get("title") or "Unknown")
    page_part = str(chosen_page.get("part") or "").strip()
    if len(pages) > 1 and page_part and page_part != title:
        title = f"{title} [P{page_num}: {page_part}]"
    webpage_url = (
        f"https://www.bilibili.com/video/{resolved_bvid}?p={page_num}"
        if page_num > 1
        else f"https://www.bilibili.com/video/{resolved_bvid}"
    )

    return (
        {
            "video_id": resolved_bvid,
            "aid": aid,
            "cid": cid,
            "page": page_num,
            "pages_count": len(pages) or 1,
            "title": title,
            "webpage_url": webpage_url,
            "channel": str(owner.get("name") or "Unknown"),
            "duration_seconds": duration,
            "duration": format_timestamp(duration),
            "upload_date": upload_date,
            "description": desc,
            "extracted_links": extract_links_from_text(desc),
            "extractor": "bilibili_direct",
        },
        None,
    )


def _score_bilibili_subtitle_track(track: Dict[str, Any]) -> Tuple[int, int]:
    lan = str(track.get("lan") or "").lower()
    is_ai = lan.startswith("ai-") or int(track.get("ai_type") or 0) == 1
    if not is_ai and lan in ("zh-cn", "zh-hans", "zh"):
        lang_score = 50
    elif not is_ai and lan in ("zh-tw", "zh-hk", "zh-hant"):
        lang_score = 45
    elif lan in ("ai-zh", "zh-orig") or (is_ai and "zh" in lan):
        lang_score = 40
    elif "zh" in lan:
        lang_score = 35
    elif not is_ai and (lan == "en" or lan.startswith("en-")):
        lang_score = 25
    elif lan.startswith("ai-en"):
        lang_score = 20
    else:
        lang_score = 10
    has_url = 1 if track.get("subtitle_url") else 0
    return (has_url, lang_score)


def fetch_bilibili_subtitles_direct(
    aid: int,
    cid: int,
    bvid: str,
    sub_dir: Path,
    cookie_file: Optional[str] = None,
) -> Tuple[Optional[Path], List[Dict[str, Any]], Optional[str]]:
    """Fetch Bilibili CC & official AI subtitles with zero login via /x/v2/dm/view."""
    if not aid or not cid:
        return None, [], "缺少 B站 aid/cid，无法查询 /x/v2/dm/view 字幕。"

    dm_url = f"https://api.bilibili.com/x/v2/dm/view?type=1&oid={cid}&pid={aid}"
    try:
        payload = _bili_get_json(dm_url, cookie_file=cookie_file, timeout=15)
    except (urllib_error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return None, [], f"/x/v2/dm/view 请求失败：{sanitize_error_text(str(exc), cookie_file)}"

    if not isinstance(payload, dict) or payload.get("code") != 0:
        code = payload.get("code") if isinstance(payload, dict) else "unknown"
        return None, [], f"/x/v2/dm/view 返回异常 code={code}"

    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    sub_obj = data.get("subtitle") if isinstance(data.get("subtitle"), dict) else {}
    raw_tracks = sub_obj.get("subtitles") if isinstance(sub_obj.get("subtitles"), list) else []
    tracks = [t for t in raw_tracks if isinstance(t, dict) and t.get("subtitle_url")]
    track_summaries = [
        {"lan": str(t.get("lan") or ""), "lan_doc": str(t.get("lan_doc") or ""), "ai_type": int(t.get("ai_type") or 0)}
        for t in tracks
    ]
    if not tracks:
        return None, track_summaries, None

    tracks.sort(key=_score_bilibili_subtitle_track, reverse=True)
    chosen = tracks[0]
    raw_sub_url = str(chosen.get("subtitle_url") or "").strip()
    if raw_sub_url.startswith("//"):
        sub_url = "https:" + raw_sub_url
    elif raw_sub_url.startswith(("http://", "https://")):
        sub_url = raw_sub_url
    else:
        return None, track_summaries, f"不支持的字幕链接格式：{raw_sub_url[:80]}"

    try:
        req = urllib_request.Request(sub_url, headers=_bili_http_headers(cookie_file))
        with urllib_request.urlopen(req, timeout=20) as resp:
            sub_bytes = resp.read()
    except (urllib_error.URLError, TimeoutError, OSError) as exc:
        return None, track_summaries, f"下载 B站字幕文件失败：{sanitize_error_text(str(exc), cookie_file)}"

    safe_lan = sanitize_filename(str(chosen.get("lan") or "zh"), fallback="zh")
    sub_dir.mkdir(parents=True, exist_ok=True)
    out_path = sub_dir / f"{sanitize_filename(bvid)}.{safe_lan}.bcc.json"
    out_path.write_bytes(sub_bytes)
    return out_path, track_summaries, None


def rank_bilibili_stream_urls(stream_obj: Dict[str, Any]) -> List[str]:
    """Order candidate Bilibili DASH/DURL stream URLs preferring official UPOS CDN over PCDN/MCDN."""
    raw_urls: List[str] = []
    for key in ("baseUrl", "base_url", "url"):
        val = stream_obj.get(key)
        if isinstance(val, str) and val.strip():
            raw_urls.append(val.strip())
    for key in ("backupUrl", "backup_url"):
        vals = stream_obj.get(key)
        if isinstance(vals, list):
            for v in vals:
                if isinstance(v, str) and v.strip():
                    raw_urls.append(v.strip())

    deduped: List[str] = []
    seen = set()
    for u in raw_urls:
        if u not in seen:
            seen.add(u)
            deduped.append(u)

    def tier(u: str) -> int:
        parsed = urlparse(u)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        is_pcdn = (
            "mcdn." in host
            or ".pcdn." in host
            or "mountaintoys" in host
            or "szbdyd" in host
            or (port is not None and port not in (80, 443))
        )
        if is_pcdn:
            return 2
        if host.startswith("upos-") or host.endswith(".akamaized.net"):
            return 0
        if host.endswith(".bilivideo.com") or host.endswith(".hdslb.com"):
            return 1
        return 2

    indexed = list(enumerate(deduped))
    indexed.sort(key=lambda item: (tier(item[1]), item[0]))
    return [u for _idx, u in indexed]


def _download_bilibili_stream_file(
    candidate_urls: Sequence[str],
    dest_path: Path,
    cookie_file: Optional[str] = None,
    timeout: int = 60,
) -> Tuple[Optional[str], Optional[str]]:
    """Stream-download a Bilibili media track trying UPOS-first candidates with mandatory Referer."""
    last_err = "No candidate stream URLs."
    headers = _bili_http_headers(cookie_file)
    for url in candidate_urls:
        host = (urlparse(url).hostname or "unknown").lower()
        try:
            req = urllib_request.Request(url, headers=headers)
            with urllib_request.urlopen(req, timeout=timeout) as resp:
                written = 0
                with dest_path.open("wb") as fh:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        written += len(chunk)
            if written > 0:
                return host, None
            last_err = f"{host}: empty response body"
        except (urllib_error.URLError, TimeoutError, OSError) as exc:
            dest_path.unlink(missing_ok=True)
            last_err = f"{host}: {sanitize_error_text(str(exc), cookie_file)[:200]}"
    return None, last_err


def download_bilibili_direct(
    url: str,
    out_dir: Path,
    mode: str = "video",
    select_page: Optional[str] = None,
    cookie_file: Optional[str] = None,
) -> Tuple[Optional[Path], Dict[str, Any], List[str], Optional[str]]:
    """Zero-login Bilibili 1080P30 + 192k direct downloader using try_look=1, UPOS-first CDN, and ffmpeg -c copy."""
    warnings: List[str] = []
    view_info, view_err = fetch_bilibili_view_info(url, select_page=select_page, cookie_file=cookie_file)
    if not view_info:
        return None, {}, warnings, view_err or "Failed to query Bilibili video metadata."

    bvid = view_info["video_id"]
    cid = view_info["cid"]
    page_num = view_info["page"]
    playurl_api = (
        f"https://api.bilibili.com/x/player/playurl?"
        f"bvid={bvid}&cid={cid}&qn=120&fnval=4048&fnver=0&fourk=1&try_look=1&gaia_source=pre-load"
    )
    try:
        payload = _bili_get_json(playurl_api, cookie_file=cookie_file, timeout=20)
    except (urllib_error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return None, {}, warnings, f"B站 playurl 请求失败：{sanitize_error_text(str(exc), cookie_file)}"

    if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
        code = payload.get("code") if isinstance(payload, dict) else "unknown"
        msg = payload.get("message") if isinstance(payload, dict) else ""
        return None, {}, warnings, f"B站 playurl 返回异常 code={code} {msg}".strip()

    data = payload["data"]
    if data.get("is_preview"):
        warnings.append("该视频返回为试看片段（可能为大会员/付费/充电专属内容）；如需完整内容请提供登录 Cookie。")

    stem = f"{sanitize_filename(bvid)}_p{page_num}" if page_num > 1 else sanitize_filename(bvid)
    dash = data.get("dash") if isinstance(data.get("dash"), dict) else None
    durl = data.get("durl") if isinstance(data.get("durl"), list) else None

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_video = out_dir / f".{stem}.video.m4s"
    tmp_audio = out_dir / f".{stem}.audio.m4s"
    tmp_durl = out_dir / f".{stem}.durl.tmp"
    cdn_hosts: Dict[str, str] = {}
    selected_qn: Optional[int] = None
    selected_audio_id: Optional[int] = None

    try:
        if dash:
            video_list = [v for v in (dash.get("video") or []) if isinstance(v, dict)]
            audio_list = [a for a in (dash.get("audio") or []) if isinstance(a, dict)]
            # Prefer highest quality id, then AVC (7) > HEVC (12) > AV1 (13) for universal seek/decode speed
            codec_rank = {7: 3, 12: 2, 13: 1}

            if mode == "audio":
                if not audio_list:
                    return None, {}, warnings, "B站 DASH 响应中未找到音轨。"
                audio_list.sort(key=lambda a: (int(a.get("id") or 0), int(a.get("bandwidth") or 0)), reverse=True)
                best_audio = audio_list[0]
                selected_audio_id = int(best_audio.get("id") or 0)
                a_urls = rank_bilibili_stream_urls(best_audio)
                a_host, a_err = _download_bilibili_stream_file(a_urls, tmp_audio, cookie_file=cookie_file)
                if not a_host:
                    return None, {}, warnings, f"下载 B站音频流失败：{a_err}"
                cdn_hosts["audio"] = a_host

                target_path = out_dir / f"{stem}.m4a"
                rc, _out, err = run_cmd(
                    ["ffmpeg", "-y", "-i", str(tmp_audio), "-c", "copy", "-movflags", "+faststart", str(target_path)],
                    timeout=300,
                )
                if rc != 0 or not target_path.is_file():
                    return None, {}, warnings, f"ffmpeg 封装音频失败：{err[-300:]}"
            else:
                if not video_list:
                    return None, {}, warnings, "B站 DASH 响应中未找到视频流。"
                video_list.sort(
                    key=lambda v: (
                        int(v.get("id") or 0),
                        codec_rank.get(int(v.get("codecid") or 0), 0),
                        int(v.get("bandwidth") or 0),
                    ),
                    reverse=True,
                )
                best_video = video_list[0]
                selected_qn = int(best_video.get("id") or 0)
                v_urls = rank_bilibili_stream_urls(best_video)
                v_host, v_err = _download_bilibili_stream_file(v_urls, tmp_video, cookie_file=cookie_file)
                if not v_host:
                    return None, {}, warnings, f"下载 B站视频流失败：{v_err}"
                cdn_hosts["video"] = v_host

                has_audio = False
                if audio_list:
                    audio_list.sort(key=lambda a: (int(a.get("id") or 0), int(a.get("bandwidth") or 0)), reverse=True)
                    best_audio = audio_list[0]
                    selected_audio_id = int(best_audio.get("id") or 0)
                    a_urls = rank_bilibili_stream_urls(best_audio)
                    a_host, a_err = _download_bilibili_stream_file(a_urls, tmp_audio, cookie_file=cookie_file)
                    if not a_host:
                        return None, {}, warnings, f"下载 B站音频流失败：{a_err}"
                    cdn_hosts["audio"] = a_host
                    has_audio = True

                target_path = out_dir / f"{stem}.mp4"
                if has_audio:
                    mux_cmd = [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(tmp_video),
                        "-i",
                        str(tmp_audio),
                        "-c",
                        "copy",
                        "-movflags",
                        "+faststart",
                        str(target_path),
                    ]
                else:
                    mux_cmd = [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(tmp_video),
                        "-c",
                        "copy",
                        "-movflags",
                        "+faststart",
                        str(target_path),
                    ]
                rc, _out, err = run_cmd(mux_cmd, timeout=600)
                if rc != 0 or not target_path.is_file():
                    return None, {}, warnings, f"ffmpeg 合流 MP4 失败：{err[-300:]}"
        elif durl and isinstance(durl[0], dict):
            selected_qn = int(data.get("quality") or 0)
            d_urls = rank_bilibili_stream_urls(durl[0])
            d_host, d_err = _download_bilibili_stream_file(d_urls, tmp_durl, cookie_file=cookie_file)
            if not d_host:
                return None, {}, warnings, f"下载 B站单流视频失败：{d_err}"
            cdn_hosts["media"] = d_host
            if mode == "audio":
                target_path = out_dir / f"{stem}.m4a"
                rc, _out, err = run_cmd(
                    ["ffmpeg", "-y", "-i", str(tmp_durl), "-vn", "-c:a", "aac", "-b:a", "128k", str(target_path)],
                    timeout=300,
                )
            else:
                target_path = out_dir / f"{stem}.mp4"
                rc, _out, err = run_cmd(
                    ["ffmpeg", "-y", "-i", str(tmp_durl), "-c", "copy", "-movflags", "+faststart", str(target_path)],
                    timeout=600,
                )
            if rc != 0 or not target_path.is_file():
                return None, {}, warnings, f"ffmpeg 转封装单流失败：{err[-300:]}"
        else:
            return None, {}, warnings, "B站 playurl 响应既无 DASH 也无 DURL 流。"
    finally:
        for tmp_f in (tmp_video, tmp_audio, tmp_durl):
            tmp_f.unlink(missing_ok=True)

    direct_meta = {
        "bvid": bvid,
        "cid": cid,
        "page": page_num,
        "quality_id": selected_qn,
        "quality_label": BILIBILI_QN_LABELS.get(selected_qn or 0, str(selected_qn or "")),
        "audio_id": selected_audio_id,
        "cdn_hosts": cdn_hosts,
    }
    return target_path, direct_meta, warnings, None


def cmd_doctor(_args: argparse.Namespace) -> int:
    tools = detect_tools()
    tools["bilibili_direct_builtin"] = {
        "available": bool(tools["ffmpeg"]["installed"]),
        "capabilities": "零登录 B站公开 UGC 元数据、人工 CC / 官方 AI 字幕 (/x/v2/dm/view)、1080P30 + 192k 音频 (try_look=1 + UPOS优先)",
    }
    prompts: List[Dict[str, Any]] = []
    if not tools["ffmpeg"]["installed"]:
        prompts.append(
            {
                "type": "missing_core_tools",
                "missing": ["ffmpeg"],
                "install_commands": ["scoop install ffmpeg"],
            }
        )
    if not tools["yt_dlp"]["installed"]:
        prompts.append(
            {
                "type": "optional_tool_install",
                "tool": "yt-dlp",
                "reason": "B站公开 UGC 1080P 与字幕已由内置零登录引擎直接支持；如需解析 YouTube/多站点，或配合登录 Cookie 拉取 B站 4K/1080P60/番剧，建议安装 yt-dlp。",
                "install_commands": ["scoop install yt-dlp"],
            }
        )
    payload = {
        "status": "ok",
        "tools": tools,
        "prompts": prompts,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    try:
        url = validate_video_url(args.url)
        select_page = validate_select_page(getattr(args, "select_page", None))
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    bili = is_bilibili_url(url)
    if args.engine in ("bbdown", "direct") and not bili:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": f"{args.engine} engine only supports verified Bilibili URLs (bilibili.com / b23.tv / bili2233.cn).",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    tools = detect_tools()
    if args.engine == "bbdown" and not tools["bbdown"]["installed"]:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "BBDown not found in PATH (requested via --engine bbdown). Note: upstream nilaoda/BBDown is archived; use default --engine auto/direct for zero-login Bilibili.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    can_use_builtin_bili = bili and args.engine in ("auto", "direct")
    can_use_bbdown_only = bili and args.engine == "bbdown" and tools["bbdown"]["installed"]
    if not tools["yt_dlp"]["installed"] and not can_use_builtin_bili and not can_use_bbdown_only:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "yt-dlp not found in PATH",
                    "install_hint": "scoop install yt-dlp ffmpeg",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    cookie_file = find_cookie_file(args.cookies)
    browser = args.cookies_from_browser
    allow_playlist = bool(getattr(args, "allow_playlist", False))
    prompts: List[Dict[str, Any]] = []
    warnings: List[str] = []
    edge_abe_blocked = False
    metadata_ok = False
    bili_tracks: List[Dict[str, Any]] = []

    metadata: Dict[str, Any] = {
        "video_id": extract_video_id_hint(url),
        "title": "Unknown",
        "webpage_url": url,
        "channel": "Unknown",
        "duration_seconds": 0,
        "duration": "00:00",
        "upload_date": "",
        "description": "",
        "extracted_links": [],
        "is_bilibili": bili,
    }

    # Step 1: Fetch metadata (Bilibili direct first on Bilibili auto/direct; yt-dlp otherwise or on fallback)
    if bili and args.engine in ("auto", "direct"):
        direct_meta, direct_err = fetch_bilibili_view_info(url, select_page=select_page, cookie_file=cookie_file)
        if direct_meta:
            metadata.update(direct_meta)
            metadata_ok = True
        elif direct_err:
            warnings.append(f"B站零登录直连元数据查询失败：{direct_err[:260]}")

    if not metadata_ok and tools["yt_dlp"]["installed"] and args.engine in ("auto", "ytdlp"):
        meta_cmd = build_ytdlp_base_cmd(cookie_file, browser, allow_playlist=allow_playlist) + [
            "--skip-download",
            "-J",
            "--",
            url,
        ]
        rc, out, err = run_cmd(meta_cmd, timeout=90)

        if rc != 0 and browser and is_edge_or_chrome_abe_error(err):
            edge_abe_blocked = True
            warnings.append(
                f"yt-dlp 无法从 {browser} 直接解密 Cookie（Windows Edge/Chrome 127+ App-Bound Encryption 限制），已回退无 Cookie 元数据查询。"
            )
            meta_cmd = build_ytdlp_base_cmd(None, None, allow_playlist=allow_playlist) + [
                "--skip-download",
                "-J",
                "--",
                url,
            ]
            rc, out, err = run_cmd(meta_cmd, timeout=90)

        if rc == 0 and out.strip():
            try:
                info = json.loads(out)
                if isinstance(info, dict) and info.get("_type") == "playlist":
                    pl_entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
                    if pl_entries:
                        warnings.append("检测到播放列表元数据，已自动聚焦首个视频条目。")
                        info = pl_entries[0]
                duration = int(info.get("duration") or 0)
                desc = info.get("description") or ""
                metadata.update(
                    {
                        "video_id": str(info.get("id") or extract_video_id_hint(url)),
                        "title": info.get("title") or "Unknown",
                        "webpage_url": info.get("webpage_url") or url,
                        "channel": info.get("channel") or info.get("uploader") or "Unknown",
                        "duration_seconds": duration,
                        "duration": format_timestamp(duration),
                        "upload_date": info.get("upload_date") or "",
                        "description": desc,
                        "extracted_links": extract_links_from_text(desc),
                        "extractor": info.get("extractor_key") or info.get("extractor") or "",
                    }
                )
                metadata_ok = True
            except json.JSONDecodeError:
                warnings.append("yt-dlp 返回的元数据无法解析为 JSON。")
        else:
            warnings.append(f"yt-dlp 获取元数据失败：{sanitize_error_text(err, cookie_file)[:260]}")

    work_dir = (
        Path(args.out_dir).resolve()
        if args.out_dir
        else Path(tempfile.gettempdir()) / "video-summary" / sanitize_filename(metadata["video_id"])
    )
    work_dir.mkdir(parents=True, exist_ok=True)
    sub_dir = work_dir / "raw_subtitles"
    if sub_dir.exists():
        shutil.rmtree(sub_dir, ignore_errors=True)
    sub_dir.mkdir(parents=True, exist_ok=True)

    (work_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # Step 2: Fetch subtitles
    transcript_source: Optional[str] = None
    sub_file: Optional[Path] = None

    if bili and args.engine in ("auto", "direct") and metadata.get("aid") and metadata.get("cid"):
        sub_file, bili_tracks, sub_err = fetch_bilibili_subtitles_direct(
            aid=int(metadata["aid"]),
            cid=int(metadata["cid"]),
            bvid=str(metadata["video_id"]),
            sub_dir=sub_dir,
            cookie_file=cookie_file,
        )
        if sub_file:
            transcript_source = "bilibili_direct_subtitle"
        elif sub_err:
            warnings.append(f"B站零登录字幕接口未命中：{sub_err[:220]}")

    if not sub_file and bili and args.engine == "bbdown" and tools["bbdown"]["installed"]:
        bb_cmd = [
            tools["bbdown"]["path"],
            "--sub-only",
            "--skip-ai=false",
            "--work-dir",
            str(sub_dir),
        ]
        if select_page:
            bb_cmd.extend(["-p", select_page])
        bb_cmd.extend(["--", url])
        bb_rc, _bb_out, bb_err = run_cmd(bb_cmd, cwd=sub_dir, timeout=120)
        sub_file = choose_best_subtitle_file(sub_dir)
        if sub_file:
            transcript_source = "bbdown_subtitle"
        elif bb_rc != 0:
            warnings.append(f"BBDown 字幕拉取失败：{sanitize_error_text(bb_err, cookie_file)[:200]}")

    should_try_ytdlp_subs = (
        not sub_file
        and tools["yt_dlp"]["installed"]
        and (
            args.engine == "ytdlp"
            or (args.engine == "auto" and (not bili or bool(cookie_file) or bool(browser)))
        )
    )
    if should_try_ytdlp_subs:
        active_browser = None if edge_abe_blocked else browser
        sub_cmd = build_ytdlp_base_cmd(cookie_file, active_browser, allow_playlist=allow_playlist) + [
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs",
            args.sub_langs,
            "--sub-format",
            "vtt/srt/json3/best",
            "-o",
            str(sub_dir / "%(id)s.%(ext)s"),
            "--",
            url,
        ]
        s_rc, _s_out, s_err = run_cmd(sub_cmd, timeout=120)
        if s_rc != 0 and active_browser and is_edge_or_chrome_abe_error(s_err):
            edge_abe_blocked = True
            warnings.append(f"yt-dlp 拉字幕时被 {active_browser} App-Bound Encryption 拦截。")
        sub_file = choose_best_subtitle_file(sub_dir)
        if sub_file:
            transcript_source = "ytdlp_subtitle"

    entries: List[Tuple[float, str]] = []
    transcript_bundle: Optional[Dict[str, Any]] = None
    if sub_file:
        entries = parse_subtitle_file(sub_file)
        if entries:
            md_text = render_transcript_markdown(entries, metadata=metadata)
            transcript_bundle = write_text_chunks(
                md_text,
                out_dir=work_dir,
                stem="transcript",
                suffix=".md",
                max_text_kb=args.max_text_kb,
            )

    if not entries and bili and metadata_ok:
        warnings.append(
            "该 B站视频当前未返回公开/AI字幕轨道；可直接使用 download --mode audio 免登录下载 192k 音轨，在 Antigravity 用 read_file 读音频层或本地 ASR 转写。"
        )

    overall_ok = metadata_ok or bool(entries)
    manifest = {
        "status": "ok" if overall_ok else "error",
        "work_dir": str(work_dir),
        "metadata_path": str(work_dir / "metadata.json"),
        "metadata": {
            "video_id": metadata["video_id"],
            "title": metadata["title"],
            "channel": metadata["channel"],
            "duration": metadata["duration"],
            "upload_date": metadata["upload_date"],
            "webpage_url": metadata["webpage_url"],
            "extracted_links": metadata["extracted_links"],
        },
        "has_transcript": bool(entries),
        "transcript_source": transcript_source,
        "available_subtitle_tracks": bili_tracks,
        "raw_subtitle_file": str(sub_file) if sub_file else None,
        "transcript": transcript_bundle,
        "edge_abe_blocked": edge_abe_blocked,
        "warnings": warnings,
        "prompts": prompts,
    }
    if not overall_ok:
        manifest["error"] = "Failed to fetch both video metadata and subtitles."

    manifest_path = work_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0 if overall_ok else 1


def cmd_split_text(args: argparse.Namespace) -> int:
    in_path = Path(args.input).resolve()
    if not in_path.is_file():
        print(json.dumps({"status": "error", "error": f"Input file not found: {in_path}"}, ensure_ascii=False))
        return 1

    out_dir = Path(args.out_dir).resolve() if args.out_dir else in_path.parent / f"{in_path.stem}_parts"
    text = in_path.read_text(encoding="utf-8", errors="replace")
    preserve_srt = in_path.suffix.lower() in (".srt", ".vtt")
    bundle = write_text_chunks(
        text,
        out_dir=out_dir,
        stem=in_path.stem,
        suffix=in_path.suffix or ".txt",
        max_text_kb=args.max_text_kb,
        preserve_srt_blocks=preserve_srt,
        source_path=in_path,
    )
    result = {
        "status": "ok",
        "source": str(in_path),
        "out_dir": str(out_dir),
        **bundle,
    }
    (out_dir / "split_manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    tools = detect_tools()
    try:
        url = validate_video_url(args.url)
        select_page = validate_select_page(getattr(args, "select_page", None))
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    bili = is_bilibili_url(url)
    if args.engine in ("bbdown", "direct") and not bili:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": f"{args.engine} engine only supports verified Bilibili URLs (bilibili.com / b23.tv / bili2233.cn).",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    if args.engine == "bbdown" and not tools["bbdown"]["installed"]:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "BBDown not found in PATH (requested via --engine bbdown). Note: upstream nilaoda/BBDown is archived; use default --engine auto/direct for zero-login Bilibili 1080P.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    cookie_file = find_cookie_file(args.cookies)
    browser = args.cookies_from_browser
    allow_playlist = bool(getattr(args, "allow_playlist", False))
    video_id_hint = extract_video_id_hint(url)
    out_dir = (
        Path(args.out_dir).resolve()
        if args.out_dir
        else Path(tempfile.gettempdir()) / "video-summary" / sanitize_filename(video_id_hint)
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    before_mtimes = {p.resolve(): p.stat().st_mtime_ns for p in out_dir.rglob("*") if p.is_file()}
    engine_used = ""
    warnings: List[str] = []
    direct_meta: Optional[Dict[str, Any]] = None
    primary: Optional[Path] = None
    reused_existing = False

    # Prefer built-in zero-login direct engine for Bilibili unless user explicitly provides cookies/browser with yt-dlp
    use_bili_direct = bili and (
        args.engine == "direct"
        or (args.engine == "auto" and not ((cookie_file or browser) and tools["yt_dlp"]["installed"]))
    )

    if use_bili_direct:
        if not tools["ffmpeg"]["installed"]:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "error": "ffmpeg not found in PATH (required to mux Bilibili DASH 1080P/audio streams).",
                        "install_hint": "scoop install ffmpeg",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        d_path, d_meta, d_warnings, d_err = download_bilibili_direct(
            url=url,
            out_dir=out_dir,
            mode=args.mode,
            select_page=select_page,
            cookie_file=cookie_file,
        )
        warnings.extend(d_warnings)
        if d_path:
            engine_used = "bilibili_direct"
            primary = d_path
            direct_meta = d_meta
        elif args.engine == "direct" or not tools["yt_dlp"]["installed"]:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "engine": "bilibili_direct",
                        "error": d_err or "Bilibili direct download failed.",
                        "hint": "公开 UGC 默认零登录直出 1080P30；若是番剧(PGC)/付费课程(PUGV)/充电专属/4K，请安装 yt-dlp 并配合 Firefox (--cookies-from-browser firefox) 或 --cookies cookies.txt。",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        else:
            warnings.append(f"B站零登录直连下载失败，回退 yt-dlp：{d_err}")

    if not primary and bili and args.engine == "bbdown" and tools["bbdown"]["installed"]:
        engine_used = "bbdown"
        bb_cmd = [tools["bbdown"]["path"], "--work-dir", str(out_dir)]
        if args.mode == "audio":
            bb_cmd.append("--audio-only")
        elif args.quality:
            bb_cmd.extend(["--dfn-priority", args.quality])
        if select_page:
            bb_cmd.extend(["-p", select_page])
        bb_cmd.extend(["--", url])
        rc, out, err = run_cmd(bb_cmd, cwd=out_dir, timeout=1800)
        if rc != 0:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "engine": "bbdown",
                        "error": sanitize_error_text(err or out, cookie_file)[-400:],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1

    if not primary and engine_used != "bbdown":
        if not tools["yt_dlp"]["installed"]:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "error": "yt-dlp not found in PATH",
                        "install_hint": "scoop install yt-dlp",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        engine_used = "yt-dlp"
        dl_cmd = build_ytdlp_base_cmd(cookie_file, browser, allow_playlist=allow_playlist)
        if args.mode == "audio":
            if not tools["ffmpeg"]["installed"]:
                print(
                    json.dumps(
                        {
                            "status": "error",
                            "error": "ffmpeg not found in PATH (required by yt-dlp audio extraction).",
                            "install_hint": "scoop install ffmpeg",
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 1
            dl_cmd.extend(["-f", "bestaudio/best", "-x", "--audio-format", "m4a"])
        else:
            if tools["ffmpeg"]["installed"]:
                dl_cmd.extend(["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mp4"])
            else:
                warnings.append("未检测到 ffmpeg，已降级为单流 best[ext=mp4]/best 下载（可能低于 1080P）。")
                dl_cmd.extend(["-f", "best[ext=mp4]/best"])
        dl_cmd.extend(["-o", str(out_dir / "%(id)s.%(ext)s"), "--", url])
        rc, out, err = run_cmd(dl_cmd, timeout=1800)
        if rc != 0:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "engine": "yt-dlp",
                        "error": sanitize_error_text(err or out, cookie_file)[-400:],
                        "hint": (
                            f"检测到 {browser} Cookie 被 Windows App-Bound Encryption 拦截；请改用 Firefox (--cookies-from-browser firefox) 或导出 cookies.txt。"
                            if (browser and is_edge_or_chrome_abe_error(err))
                            else None
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1

    if not primary:
        media_exts = {".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".aac", ".flac", ".wav", ".opus"}
        all_files = [p.resolve() for p in out_dir.rglob("*") if p.is_file()]
        changed_files = [p for p in all_files if p not in before_mtimes or p.stat().st_mtime_ns != before_mtimes[p]]
        changed_media = [p for p in changed_files if p.suffix.lower() in media_exts]
        changed_media.sort(key=lambda p: p.stat().st_size, reverse=True)

        if changed_media:
            primary = changed_media[0]
        elif changed_files:
            primary = max(changed_files, key=lambda p: p.stat().st_size)
        else:
            existing_media = [p for p in all_files if p.suffix.lower() in media_exts]
            if existing_media:
                hint_matches = [p for p in existing_media if video_id_hint.lower() in p.name.lower()]
                pool = hint_matches if hint_matches else existing_media
                primary = max(pool, key=lambda p: p.stat().st_size)
                reused_existing = True

    media_info = probe_media(primary) if (primary and tools["ffprobe"]["installed"]) else None

    result: Dict[str, Any] = {
        "status": "ok",
        "engine": engine_used,
        "mode": args.mode,
        "out_dir": str(out_dir),
        "primary_file": str(primary) if primary else None,
        "reused_existing": reused_existing,
        "media_info": media_info,
        "warnings": warnings,
    }
    if direct_meta:
        result["bilibili_direct"] = direct_meta
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def split_mp4_to_max_mb(
    input_mp4: Path,
    out_dir: Path,
    stem: str,
    max_mb: float,
    gop_seconds: float = 5.0,
    fps: float = 1.0,
    crf: int = 30,
    preset: str = "veryfast",
    audio_bitrate: str = "32k",
) -> List[Dict[str, Any]]:
    """Split a compressed MP4 into 1-indexed segments each <= max_mb (stream copy first, re-encode GOP fallback if needed)."""
    info = probe_media(input_mp4)
    duration = info["duration_seconds"]
    actual_mb = info["size_mb"]
    if duration <= 0 or actual_mb <= max_mb:
        return [
            {
                "index": 1,
                "path": str(input_mp4),
                "size_mb": actual_mb,
                "bytes": info["bytes"],
                "duration_seconds": round(duration, 2),
            }
        ]

    safety = 0.88
    parts_meta: List[Dict[str, Any]] = []
    prev_seg_seconds: Optional[int] = None

    for attempt in range(4):
        for old in out_dir.glob(f"{stem}_part_*.mp4"):
            old.unlink(missing_ok=True)

        seg_count = max(2, math.ceil((actual_mb / (max_mb * safety))))
        seg_seconds = max(1, int(math.floor(duration / seg_count)))
        pattern = out_dir / f"{stem}_part_%03d.mp4"

        # If target segment duration is shorter than the fixed GOP interval (or stream-copy stalled),
        # re-encode keyframes at the smaller segment cadence so ffmpeg can actually cut cleanly.
        needs_reencode_cut = (seg_seconds < gop_seconds) or (attempt >= 2 and seg_seconds == prev_seg_seconds)
        prev_seg_seconds = seg_seconds

        if needs_reencode_cut:
            seg_gop = max(1, int(round(fps * seg_seconds)))
            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(input_mp4),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-sn",
                "-dn",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-g",
                str(seg_gop),
                "-keyint_min",
                str(seg_gop),
                "-sc_threshold",
                "0",
                "-crf",
                str(crf),
                "-preset",
                preset,
                "-c:a",
                "aac",
                "-ac",
                "1",
                "-b:a",
                audio_bitrate,
                "-f",
                "segment",
                "-segment_time",
                str(seg_seconds),
                "-segment_start_number",
                "1",
                "-reset_timestamps",
                "1",
                str(pattern),
            ]
        else:
            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(input_mp4),
                "-c",
                "copy",
                "-map",
                "0",
                "-f",
                "segment",
                "-segment_time",
                str(seg_seconds),
                "-segment_start_number",
                "1",
                "-reset_timestamps",
                "1",
                str(pattern),
            ]

        rc, _out, err = run_cmd(cmd, timeout=600)
        if rc != 0:
            raise RuntimeError(f"ffmpeg segment split failed: {err[:300]}")

        part_files = sorted(out_dir.glob(f"{stem}_part_*.mp4"))
        parts_meta = []
        oversized = False
        for idx, pf in enumerate(part_files, start=1):
            p_info = probe_media(pf)
            if p_info["size_mb"] > max_mb:
                oversized = True
            parts_meta.append(
                {
                    "index": idx,
                    "path": str(pf),
                    "size_mb": p_info["size_mb"],
                    "bytes": p_info["bytes"],
                    "duration_seconds": round(p_info["duration_seconds"], 2),
                }
            )
        if not oversized:
            break
        safety *= 0.72

    return parts_meta


def cmd_compress(args: argparse.Namespace) -> int:
    tools = detect_tools()
    if not tools["ffmpeg"]["installed"] or not tools["ffprobe"]["installed"]:
        print(json.dumps({"status": "error", "error": "ffmpeg/ffprobe not found in PATH"}, ensure_ascii=False))
        return 1

    in_path = Path(args.input).resolve()
    if not in_path.is_file():
        print(json.dumps({"status": "error", "error": f"Input video not found: {in_path}"}, ensure_ascii=False))
        return 1

    if args.width < 2 or args.fps <= 0:
        print(json.dumps({"status": "error", "error": "--width must be >= 2 and --fps must be > 0"}, ensure_ascii=False))
        return 1

    out_dir = Path(args.out_dir).resolve() if args.out_dir else in_path.parent / "ai_compressed"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = sanitize_filename(args.output_name or f"{in_path.stem}_ai_small")
    compressed_path = out_dir / f"{stem}.mp4"

    target_width = max(2, args.width - (args.width % 2))
    vf = f"fps={args.fps},scale='trunc(min({target_width},iw)/2)*2':-2"
    gop_seconds = 5.0
    gop = max(1, int(round(args.fps * gop_seconds)))
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(in_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-sn",
        "-dn",
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-g",
        str(gop),
        "-keyint_min",
        str(gop),
        "-sc_threshold",
        "0",
        "-crf",
        str(args.crf),
        "-preset",
        args.preset,
        "-c:a",
        "aac",
        "-ac",
        "1",
        "-b:a",
        args.audio_bitrate,
        "-movflags",
        "+faststart",
        str(compressed_path),
    ]
    rc, _out, err = run_cmd(cmd, timeout=1800)
    if rc != 0:
        print(json.dumps({"status": "error", "error": f"ffmpeg compress failed: {err[-400:]}"}, ensure_ascii=False))
        return 1

    orig_info = probe_media(in_path)
    comp_info = probe_media(compressed_path)
    warnings: List[str] = []
    split_needed = args.max_mb > 0 and comp_info["size_mb"] > args.max_mb
    if split_needed:
        parts = split_mp4_to_max_mb(
            compressed_path,
            out_dir,
            stem,
            args.max_mb,
            gop_seconds=gop_seconds,
            fps=args.fps,
            crf=args.crf,
            preset=args.preset,
            audio_bitrate=args.audio_bitrate,
        )
    else:
        for stale in out_dir.glob(f"{stem}_part_*.mp4"):
            stale.unlink(missing_ok=True)
        parts = [
            {
                "index": 1,
                "path": str(compressed_path),
                "size_mb": comp_info["size_mb"],
                "bytes": comp_info["bytes"],
                "duration_seconds": round(comp_info["duration_seconds"], 2),
            }
        ]

    all_within_limit = all((p["size_mb"] <= args.max_mb) for p in parts) if args.max_mb > 0 else True
    if not all_within_limit:
        warnings.append(
            f"部分切片仍超过 --max-mb ({args.max_mb} MB)，可提高 --crf、降低 --width 或适当放宽上限。"
        )

    result = {
        "status": "ok",
        "input": str(in_path),
        "input_size_mb": orig_info["size_mb"],
        "compressed_path": str(compressed_path),
        "compressed_size_mb": comp_info["size_mb"],
        "max_mb": args.max_mb,
        "split": split_needed,
        "all_parts_within_limit": all_within_limit,
        "ffmpeg_recipe": {
            "vf": vf,
            "pix_fmt": "yuv420p",
            "crf": args.crf,
            "preset": args.preset,
            "audio_channels": 1,
            "audio_bitrate": args.audio_bitrate,
        },
        "parts": parts,
        "warnings": warnings,
    }
    (out_dir / "compress_manifest.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _extract_single_keyframe(
    in_path: Path,
    secs: float,
    out_img: Path,
    scale_filter: Optional[str],
    quality: int,
) -> bool:
    cmd = ["ffmpeg", "-y", "-ss", str(secs), "-i", str(in_path), "-frames:v", "1"]
    if scale_filter:
        cmd.extend(["-vf", scale_filter])
    cmd.extend(["-q:v", str(quality), str(out_img)])
    rc, _out, _err = run_cmd(cmd, timeout=120)
    return rc == 0 and out_img.is_file() and out_img.stat().st_size > 0


def cmd_keyframes(args: argparse.Namespace) -> int:
    tools = detect_tools()
    if not tools["ffmpeg"]["installed"]:
        print(json.dumps({"status": "error", "error": "ffmpeg not found in PATH"}, ensure_ascii=False))
        return 1

    in_path = Path(args.input).resolve()
    if not in_path.is_file():
        print(json.dumps({"status": "error", "error": f"Input video not found: {in_path}"}, ensure_ascii=False))
        return 1

    out_dir = Path(args.out_dir).resolve() if args.out_dir else in_path.parent / "keyframes"
    out_dir.mkdir(parents=True, exist_ok=True)
    frames: List[Dict[str, Any]] = []
    warnings: List[str] = []
    fallback_uniform = False
    scale_filter = f"scale='trunc(min({args.max_width},iw)/2)*2':-2" if args.max_width > 0 else None

    if args.mode == "timestamps":
        if not args.timestamps:
            print(json.dumps({"status": "error", "error": "--timestamps is required in timestamps mode"}, ensure_ascii=False))
            return 1
        raw_ts = [t.strip() for t in re.split(r"[,\s]+", args.timestamps.strip()) if t.strip()]
        parsed_ts: List[Tuple[str, float]] = []
        for ts in raw_ts:
            try:
                parsed_ts.append((ts, parse_timestamp_to_seconds(ts)))
            except ValueError as exc:
                print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
                return 1

        for raw_label, secs in parsed_ts:
            next_idx = len(frames) + 1
            out_img = out_dir / f"frame_{next_idx:02d}_{format_ts_slug(secs)}.jpg"
            if not _extract_single_keyframe(in_path, secs, out_img, scale_filter, args.quality):
                out_img.unlink(missing_ok=True)
                warnings.append(f"时间戳 {raw_label} ({format_timestamp(secs)}) 未抽取到画面（可能超出视频时长），已跳过。")
                continue
            frames.append(
                {
                    "index": next_idx,
                    "timestamp": format_timestamp(secs),
                    "seconds": round(secs, 2),
                    "path": str(out_img),
                    "bytes": out_img.stat().st_size,
                }
            )
    else:
        # Scene-change detection with optional pre-sampling, timestamp logging, minimum gap dedupe, and hard cap
        sample_fps = float(getattr(args, "sample_fps", 1.0))
        vf_parts: List[str] = []
        if sample_fps > 0:
            vf_parts.append(f"fps={sample_fps}")
        vf_parts.append(f"select='gt(scene,{args.threshold})'")
        if scale_filter:
            vf_parts.append(scale_filter)
        vf_parts.append("showinfo")
        tmp_dir = out_dir / "_scene_candidates"
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        pattern = tmp_dir / "cand_%04d.jpg"
        rc, _out, err = run_cmd(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(in_path),
                "-vf",
                ",".join(vf_parts),
                "-fps_mode",
                "vfr",
                "-q:v",
                str(args.quality),
                str(pattern),
            ],
            timeout=900,
        )
        if rc != 0:
            err_low = err.lower()
            no_frames_matched = (
                "received no packets" in err_low
                or "nothing was encoded" in err_low
                or ("nothing was written into output file" in err_low)
            )
            if not no_frames_matched:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                print(json.dumps({"status": "error", "error": f"ffmpeg scene detection failed: {err[-400:]}"}, ensure_ascii=False))
                return 1

        pts_times = [float(m) for m in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", err)]
        cand_files = sorted(tmp_dir.glob("cand_*.jpg"))
        paired = []
        for idx, cf in enumerate(cand_files):
            ts_sec = pts_times[idx] if idx < len(pts_times) else 0.0
            paired.append((ts_sec, cf))

        # Apply minimum time gap filter
        filtered: List[Tuple[float, Path]] = []
        last_sec = -1e9
        for ts_sec, cf in paired:
            if ts_sec - last_sec >= args.min_gap:
                filtered.append((ts_sec, cf))
                last_sec = ts_sec

        # Uniformly cap to max_frames so context never explodes
        if args.max_frames > 0 and len(filtered) > args.max_frames:
            step = len(filtered) / args.max_frames
            filtered = [filtered[int(i * step)] for i in range(args.max_frames)]

        for idx, (ts_sec, cf) in enumerate(filtered, start=1):
            dest = out_dir / f"scene_{idx:02d}_{format_ts_slug(ts_sec)}.jpg"
            shutil.move(str(cf), str(dest))
            frames.append(
                {
                    "index": idx,
                    "timestamp": format_timestamp(ts_sec),
                    "seconds": round(ts_sec, 2),
                    "path": str(dest),
                    "bytes": dest.stat().st_size,
                }
            )
        shutil.rmtree(tmp_dir, ignore_errors=True)

        # Fallback to uniform sampling if scene detection yielded 0 frames (e.g. slow fades or static screen)
        if not frames and tools["ffprobe"]["installed"]:
            try:
                media_info = probe_media(in_path)
                duration = media_info["duration_seconds"]
            except Exception:
                duration = 0.0
            if duration > 0:
                fallback_uniform = True
                target_count = min(args.max_frames if args.max_frames > 0 else 4, 4)
                warnings.append(
                    f"场景切变阈值 {args.threshold} 未命中关键帧，已自动回退为等间隔抽样 {target_count} 张。"
                )
                for i in range(target_count):
                    secs = round(duration * (i + 0.5) / target_count, 2)
                    next_idx = len(frames) + 1
                    dest = out_dir / f"uniform_{next_idx:02d}_{format_ts_slug(secs)}.jpg"
                    if _extract_single_keyframe(in_path, secs, dest, scale_filter, args.quality):
                        frames.append(
                            {
                                "index": next_idx,
                                "timestamp": format_timestamp(secs),
                                "seconds": secs,
                                "path": str(dest),
                                "bytes": dest.stat().st_size,
                            }
                        )

    result = {
        "status": "ok",
        "mode": args.mode,
        "input": str(in_path),
        "out_dir": str(out_dir),
        "preserved_original_resolution": args.max_width == 0,
        "fallback_uniform": fallback_uniform,
        "frame_count": len(frames),
        "frames": frames,
        "warnings": warnings,
    }
    (out_dir / "keyframes_manifest.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def format_srt_ts(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def cmd_asr(args: argparse.Namespace) -> int:
    if importlib.util.find_spec("faster_whisper") is None:
        print(
            json.dumps(
                {
                    "status": "missing_dependency",
                    "missing": "faster-whisper",
                    "install_command": "pip install faster-whisper",
                    "note": "默认采用 CPU int8 量化，适配无 NVIDIA CUDA 的设备；请确认后再手动安装。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    in_path = Path(args.input).resolve()
    if not in_path.is_file():
        print(json.dumps({"status": "error", "error": f"Input audio/video not found: {in_path}"}, ensure_ascii=False))
        return 1

    out_dir = Path(args.out_dir).resolve() if args.out_dir else in_path.parent / "asr_output"
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        from faster_whisper import WhisperModel  # type: ignore

        model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type)
        transcribe_kwargs: Dict[str, Any] = {
            "language": args.language or None,
            "vad_filter": True,
        }
        if getattr(args, "initial_prompt", None):
            transcribe_kwargs["initial_prompt"] = args.initial_prompt
        segments, info = model.transcribe(str(in_path), **transcribe_kwargs)

        entries: List[Tuple[float, str]] = []
        srt_blocks: List[str] = []
        for idx, seg in enumerate(segments, start=1):
            text = strip_subtitle_markup(seg.text)
            if not text:
                continue
            entries.append((seg.start, text))
            srt_blocks.append(f"{idx}\n{format_srt_ts(seg.start)} --> {format_srt_ts(seg.end)}\n{text}\n")
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": f"faster-whisper transcription failed: {exc}",
                    "hint": "若因 HuggingFace 模型下载失败，可先设置环境变量 HF_ENDPOINT=https://hf-mirror.com 或通过 --model 传入已下载的本地模型目录。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    srt_path = out_dir / "asr.srt"
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")

    md_text = render_transcript_markdown(entries, metadata={"title": in_path.stem})
    bundle = write_text_chunks(
        md_text,
        out_dir=out_dir,
        stem="asr_transcript",
        suffix=".md",
        max_text_kb=args.max_text_kb,
    )
    result = {
        "status": "ok",
        "source": str(in_path),
        "language": getattr(info, "language", args.language or "auto"),
        "srt_path": str(srt_path),
        "segment_count": len(entries),
        "transcript": bundle,
    }
    (out_dir / "asr_manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    tools = detect_tools()
    if not tools["ffprobe"]["installed"]:
        print(json.dumps({"status": "error", "error": "ffprobe not found in PATH"}, ensure_ascii=False))
        return 1

    in_path = Path(args.input).resolve()
    if not in_path.is_file():
        print(json.dumps({"status": "error", "error": f"Input media not found: {in_path}"}, ensure_ascii=False))
        return 1

    try:
        media_info = probe_media_detailed(in_path)
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1

    warnings: List[str] = []
    extracted_sub_path: Optional[Path] = None
    transcript_bundle: Optional[Dict[str, Any]] = None

    if args.extract_sub:
        if not tools["ffmpeg"]["installed"]:
            print(json.dumps({"status": "error", "error": "ffmpeg not found in PATH (required for --extract-sub)"}, ensure_ascii=False))
            return 1
        sub_streams = media_info["subtitle_streams"]
        if not sub_streams:
            warnings.append("该媒体文件不包含内嵌字幕流。")
        elif args.sub_stream < 0 or args.sub_stream >= len(sub_streams):
            print(
                json.dumps(
                    {
                        "status": "error",
                        "error": f"--sub-stream {args.sub_stream} out of range (found {len(sub_streams)} subtitle stream(s)).",
                    },
                    ensure_ascii=False,
                )
            )
            return 1
        else:
            chosen = sub_streams[args.sub_stream]
            if not chosen["is_text_subtitle"]:
                warnings.append(
                    f"所选字幕流 #{args.sub_stream} 为位图/非文本字幕（codec={chosen['codec']}），无法直接导出 SRT 文本。"
                )
            else:
                out_dir = Path(args.out_dir).resolve() if args.out_dir else in_path.parent / f"{in_path.stem}_subtitles"
                out_dir.mkdir(parents=True, exist_ok=True)
                codec = chosen["codec"]
                if codec in ("subrip", "srt"):
                    ext, copy_args = ".srt", ["-c:s", "copy", "-f", "srt"]
                elif codec == "webvtt":
                    ext, copy_args = ".vtt", ["-c:s", "copy", "-f", "webvtt"]
                elif codec in ("ass", "ssa"):
                    ext, copy_args = ".ass", ["-c:s", "copy", "-f", "ass"]
                else:
                    ext, copy_args = ".srt", ["-f", "srt"]
                extracted_sub_path = out_dir / f"{in_path.stem}_sub_{args.sub_stream}{ext}"
                rc, _out, err = run_cmd(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(in_path),
                        "-map",
                        f"0:s:{args.sub_stream}",
                        *copy_args,
                        str(extracted_sub_path),
                    ],
                    timeout=180,
                )
                if rc != 0 or not extracted_sub_path.is_file():
                    warnings.append(f"内嵌字幕导出失败：{err[-300:]}")
                    extracted_sub_path = None
                else:
                    entries = parse_subtitle_file(extracted_sub_path)
                    if entries:
                        md_text = render_transcript_markdown(entries, metadata={"title": in_path.stem, "duration": media_info["duration"]})
                        transcript_bundle = write_text_chunks(
                            md_text,
                            out_dir=out_dir,
                            stem="embedded_transcript",
                            suffix=".md",
                            max_text_kb=args.max_text_kb,
                        )
                    else:
                        warnings.append("导出的内嵌字幕为空或无法解析。")

    result = {
        "status": "ok",
        "input": str(in_path),
        "media_info": media_info,
        "extracted_subtitle_path": str(extracted_sub_path) if extracted_sub_path else None,
        "transcript": transcript_bundle,
        "warnings": warnings,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _dir_size_bytes(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def _latest_mtime(path: Path) -> float:
    latest = path.stat().st_mtime
    if path.is_dir():
        for item in path.rglob("*"):
            try:
                mt = item.stat().st_mtime
                if mt > latest:
                    latest = mt
            except OSError:
                pass
    return latest


def cmd_clean(args: argparse.Namespace) -> int:
    cache_root = (Path(tempfile.gettempdir()) / "video-summary").resolve()
    if not cache_root.exists():
        print(
            json.dumps(
                {
                    "status": "ok",
                    "cache_root": str(cache_root),
                    "dry_run": bool(args.dry_run),
                    "removed_count": 0,
                    "freed_mb": 0.0,
                    "items": [],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    now = time.time()
    cutoff = now - max(0.0, float(args.older_than_days)) * 86400.0
    removed: List[Dict[str, Any]] = []
    freed_bytes = 0

    for entry in sorted(cache_root.iterdir()):
        try:
            entry_mtime = _latest_mtime(entry)
            size_b = _dir_size_bytes(entry)
        except OSError:
            continue
        if not args.all and entry_mtime > cutoff:
            continue
        removed.append(
            {
                "path": str(entry),
                "size_mb": round(size_b / (1024 * 1024), 3),
                "age_days": round(max(0.0, (now - entry_mtime) / 86400.0), 2),
            }
        )
        freed_bytes += size_b
        if not args.dry_run:
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)

    result = {
        "status": "ok",
        "cache_root": str(cache_root),
        "dry_run": bool(args.dry_run),
        "older_than_days": 0 if args.all else args.older_than_days,
        "removed_count": len(removed),
        "freed_mb": round(freed_bytes / (1024 * 1024), 3),
        "items": removed,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local video summary pipeline for Bilibili/YouTube/local videos.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check local CLI dependencies without installing anything.")
    p_doc.set_defaults(func=cmd_doctor)

    p_fetch = sub.add_parser("fetch", help="Fetch video metadata, links, and subtitles with auto text splitting.")
    p_fetch.add_argument("--url", required=True, help="Bilibili (or bare BV ID), b23.tv, YouTube, or yt-dlp supported URL.")
    p_fetch.add_argument("--out-dir", help="Output directory (defaults to system temp).")
    p_fetch.add_argument("--engine", choices=("auto", "direct", "ytdlp", "bbdown"), default="auto")
    p_fetch.add_argument("--cookies", help="Path to Netscape cookies.txt file.")
    p_fetch.add_argument("--cookies-from-browser", help="Browser name for yt-dlp (e.g. firefox, edge, chrome).")
    p_fetch.add_argument("--sub-langs", default="zh-Hans,zh-CN,zh-Hant,zh-TW,zh-HK,zh-orig,zh,ai-zh,en.*,en")
    p_fetch.add_argument("--select-page", "-p", help="Bilibili multi-page selector, e.g. 1 or 2.")
    p_fetch.add_argument("--allow-playlist", action="store_true", help="Allow yt-dlp playlist expansion (disabled by default).")
    p_fetch.add_argument("--max-text-kb", type=int, default=800, help="Split transcript above this KB cap (default 800KB < 1MB).")
    p_fetch.set_defaults(func=cmd_fetch)

    p_split = sub.add_parser("split-text", help="Split any large transcript/subtitle file below text size cap.")
    p_split.add_argument("--input", required=True, help="Path to .md/.txt/.srt/.vtt file.")
    p_split.add_argument("--out-dir", help="Output directory for parts.")
    p_split.add_argument("--max-text-kb", type=int, default=800, help="Max size per part in KB (default 800KB).")
    p_split.set_defaults(func=cmd_split_text)

    p_dl = sub.add_parser("download", help="Download HD video or audio track (zero-login Bilibili 1080P30 built-in).")
    p_dl.add_argument("--url", required=True)
    p_dl.add_argument("--out-dir", help="Output directory.")
    p_dl.add_argument("--mode", choices=("video", "audio"), default="video")
    p_dl.add_argument("--engine", choices=("auto", "direct", "ytdlp", "bbdown"), default="auto")
    p_dl.add_argument("--quality", default="1080P 高清,1080P 高码率,1080P 60帧,4K 超清", help="Legacy BBDown quality priority.")
    p_dl.add_argument("--select-page", "-p", help="Bilibili multi-page selector, e.g. 1 or 2.")
    p_dl.add_argument("--allow-playlist", action="store_true", help="Allow yt-dlp playlist expansion (disabled by default).")
    p_dl.add_argument("--cookies", help="Path to Netscape cookies.txt file.")
    p_dl.add_argument("--cookies-from-browser", help="Browser name for yt-dlp.")
    p_dl.add_argument("--fallback-unauth", action="store_true", help="Allow unauthenticated yt-dlp fallback on Bilibili.")
    p_dl.set_defaults(func=cmd_download)

    p_comp = sub.add_parser("compress", help="Compress video with low-fps ffmpeg recipe and auto-split <= max-mb.")
    p_comp.add_argument("--input", required=True)
    p_comp.add_argument("--out-dir")
    p_comp.add_argument("--output-name", help="Output filename stem.")
    p_comp.add_argument("--fps", type=float, default=1.0)
    p_comp.add_argument("--width", type=int, default=720)
    p_comp.add_argument("--crf", type=int, default=30)
    p_comp.add_argument("--preset", default="veryfast")
    p_comp.add_argument("--audio-bitrate", default="32k")
    p_comp.add_argument("--max-mb", type=float, default=18.0, help="Split compressed video if above MB cap (0=disable).")
    p_comp.set_defaults(func=cmd_compress)

    p_kf = sub.add_parser("keyframes", help="Extract original-resolution HD keyframes by timestamp or scene change.")
    p_kf.add_argument("--input", required=True)
    p_kf.add_argument("--out-dir")
    p_kf.add_argument("--mode", choices=("timestamps", "scene"), default="timestamps")
    p_kf.add_argument("--timestamps", help="Comma-separated timestamps, e.g. 01:23,05:40,12:08")
    p_kf.add_argument("--threshold", type=float, default=0.35, help="ffmpeg scene change threshold (0-1).")
    p_kf.add_argument("--sample-fps", type=float, default=1.0, help="Pre-sample FPS in scene mode for speed (0=every frame).")
    p_kf.add_argument("--max-frames", type=int, default=8, help="Hard cap on extracted scene frames.")
    p_kf.add_argument("--min-gap", type=float, default=5.0, help="Minimum seconds between scene frames.")
    p_kf.add_argument("--max-width", type=int, default=0, help="0 preserves original HD resolution.")
    p_kf.add_argument("--quality", type=int, default=2, help="JPEG quality 2-31 (2 is sharpest).")
    p_kf.set_defaults(func=cmd_keyframes)

    p_asr = sub.add_parser("asr", help="Optional local CPU ASR fallback using faster-whisper.")
    p_asr.add_argument("--input", required=True)
    p_asr.add_argument("--out-dir")
    p_asr.add_argument("--model", default="small")
    p_asr.add_argument("--device", default="cpu")
    p_asr.add_argument("--compute-type", default="int8")
    p_asr.add_argument("--language", default="", help="ISO language code (default empty = auto-detect).")
    p_asr.add_argument("--initial-prompt", default="", help="Optional prompt with technical terms to improve accuracy.")
    p_asr.add_argument("--max-text-kb", type=int, default=800)
    p_asr.set_defaults(func=cmd_asr)

    p_probe = sub.add_parser("probe", help="Inspect local video/audio metadata and optionally extract embedded text subtitles.")
    p_probe.add_argument("--input", required=True)
    p_probe.add_argument("--extract-sub", action="store_true", help="Extract embedded text subtitle stream to SRT and Markdown.")
    p_probe.add_argument("--sub-stream", type=int, default=0, help="0-based subtitle stream index for --extract-sub.")
    p_probe.add_argument("--out-dir", help="Output directory when extracting embedded subtitles.")
    p_probe.add_argument("--max-text-kb", type=int, default=800)
    p_probe.set_defaults(func=cmd_probe)

    p_clean = sub.add_parser("clean", help="Clean temporary cache directories under system temp video-summary.")
    p_clean.add_argument("--older-than-days", type=float, default=7.0, help="Remove cache items older than N days (default 7).")
    p_clean.add_argument("--all", action="store_true", help="Remove all cache items under temp video-summary.")
    p_clean.add_argument("--dry-run", action="store_true", help="Preview cache items to remove without deleting.")
    p_clean.set_defaults(func=cmd_clean)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
