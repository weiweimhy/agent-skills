import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import video_pipeline as vp  # noqa: E402


class VideoPipelineUnitTests(unittest.TestCase):
    def test_parse_vtt_deduplicates_rolling_captions(self) -> None:
        sample = """WEBVTT

00:00:01.000 --> 00:00:03.000
<c>大家好</c>

00:00:03.000 --> 00:00:05.000
大家好 今天讲 AI Agent

00:00:05.000 --> 00:00:07.000
大家好 今天讲 AI Agent
"""
        entries = vp.parse_vtt_or_srt(sample)
        self.assertEqual(entries, [(1.0, "大家好"), (3.0, "今天讲 AI Agent")])

    def test_parse_vtt_deduplicates_youtube_two_line_rolling_captions(self) -> None:
        sample = """WEBVTT

00:00:01.000 --> 00:00:02.000
Line A

00:00:02.000 --> 00:00:03.000
Line A
Line B

00:00:03.000 --> 00:00:04.000
Line B

00:00:04.000 --> 00:00:05.000
Line B
Line C

00:00:05.000 --> 00:00:06.000
Line C
"""
        entries = vp.parse_vtt_or_srt(sample)
        self.assertEqual(entries, [(1.0, "Line A"), (2.0, "Line B"), (4.0, "Line C")])

    def test_strip_subtitle_markup_preserves_code_generics_and_unescapes_html(self) -> None:
        raw = (
            "{\\an8}<c.colorE5E5E5>today</c> <00:00:01.200>we use "
            "<b>List<string></b> &amp; Vec<u8> when x < y and y > z, "
            "a<b and c>d, &lt;div&gt; &#39;ok&#39; &quot;hi&quot;"
        )
        cleaned = vp.strip_subtitle_markup(raw)
        self.assertEqual(
            cleaned,
            "today we use List<string> & Vec<u8> when x < y and y > z, a<b and c>d, <div> 'ok' \"hi\"",
        )

    def test_parse_bcc_json(self) -> None:
        sample = json.dumps(
            {
                "body": [
                    {"from": 12.5, "to": 15.0, "content": "第一句"},
                    {"from": 15.0, "to": 18.0, "content": "第一句"},
                    {"from": 65.0, "to": 70.0, "content": "第二句"},
                ]
            }
        )
        entries = vp.parse_bcc_json(sample)
        self.assertEqual(entries, [(12.5, "第一句"), (65.0, "第二句")])

    def test_parse_json3_and_subtitle_scoring(self) -> None:
        sample = json.dumps(
            {
                "events": [
                    {"tStartMs": 1500, "segs": [{"utf8": "Hello "}, {"utf8": "List<int>"}]},
                    {"tStartMs": 2000, "segs": [{"utf8": "\n"}]},
                    {"tStartMs": 4200, "segs": [{"utf8": "Second line"}]},
                ]
            }
        )
        entries = vp.parse_json3(sample)
        self.assertEqual(entries, [(1.5, "Hello List<int>"), (4.2, "Second line")])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "video.info.json").write_text("{}", encoding="utf-8")
            (root / "metadata.json").write_text("{}", encoding="utf-8")
            (root / "video.en.vtt").write_text("WEBVTT\n", encoding="utf-8")
            zh_srt = root / "video.中文.srt"
            zh_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8")
            self.assertEqual(vp.choose_best_subtitle_file(root), zh_srt)

            (root / "video.ai-zh.vtt").write_text("WEBVTT\n", encoding="utf-8")
            zh_hans = root / "video.zh-hans.vtt"
            zh_hans.write_text("WEBVTT\n", encoding="utf-8")
            self.assertEqual(vp.choose_best_subtitle_file(root), zh_hans)

            only_info = root / "only_info"
            only_info.mkdir()
            (only_info / "demo.info.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(vp.choose_best_subtitle_file(only_info))

    def test_extract_links_from_description(self) -> None:
        desc = "项目地址 https://github.com/example/demo，文档见 https://example.com/docs/。重复 https://github.com/example/demo"
        links = vp.extract_links_from_text(desc)
        self.assertEqual(links, ["https://github.com/example/demo", "https://example.com/docs/"])

    def test_extract_links_handles_chinese_brackets_and_balanced_parens(self) -> None:
        desc = (
            "仓库地址（https://github.com/foo/bar）和【https://example.com/a】"
            "以及 (https://en.wikipedia.org/wiki/C_(programming_language))."
        )
        links = vp.extract_links_from_text(desc)
        self.assertEqual(
            links,
            [
                "https://github.com/foo/bar",
                "https://example.com/a",
                "https://en.wikipedia.org/wiki/C_(programming_language)",
            ],
        )

    def test_extract_timestamp_range_supports_vtt_mm_ss(self) -> None:
        chunk = "01:23.456 --> 01:25.000\nhello\n02:30.123 --> 02:32.000\nworld\n"
        self.assertEqual(vp.extract_timestamp_range(chunk), {"start": "01:23.456", "end": "02:32.000"})

    def test_split_text_respects_utf8_byte_cap(self) -> None:
        lines = [f"- [{vp.format_timestamp(i * 10)}] 这是一段测试中文逐字稿内容第{i}行。\n" for i in range(120)]
        full = "".join(lines)
        chunks = vp.split_text_by_bytes(full, max_bytes=1024)
        self.assertGreater(len(chunks), 3)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 1024)
        self.assertEqual("".join(chunks), full)

    def test_split_text_cli_writes_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "long_audio.md"
            content = "".join(f"- [00:{i % 60:02d}] 测试音频转写文本内容段落 {i}\n" for i in range(200))
            src.write_text(content, encoding="utf-8")

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = vp.main(["split-text", "--input", str(src), "--max-text-kb", "2"])
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            self.assertTrue(res["chunked"])
            self.assertGreater(len(res["parts"]), 2)
            for part in res["parts"]:
                self.assertLessEqual(part["bytes"], 2048)
                self.assertTrue(Path(part["path"]).is_file())

    def test_split_text_same_dir_does_not_overwrite_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "orig.md"
            original_bytes = b"- [00:01] hello\r\n- [00:02] world\r\n"
            src.write_bytes(original_bytes)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = vp.main(["split-text", "--input", str(src), "--out-dir", str(root), "--max-text-kb", "800"])
            self.assertEqual(rc, 0)
            self.assertEqual(src.read_bytes(), original_bytes)
            res = json.loads(buf.getvalue())
            self.assertFalse(res["chunked"])
            self.assertEqual(Path(res["full_path"]).resolve(), src.resolve())

    def test_bilibili_auto_download_uses_zero_login_direct_without_login_gate(self) -> None:
        fake_tools = {
            "yt_dlp": {"installed": False, "path": None},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": False, "path": None},
            "bbdown": {"installed": False, "path": None},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": False,
        }
        with tempfile.TemporaryDirectory() as tmp:
            fake_out = Path(tmp) / "BV1xx411c7m9.mp4"
            fake_out.write_bytes(b"fake-1080p")
            direct_meta = {
                "bvid": "BV1xx411c7m9",
                "cid": 12345,
                "page": 1,
                "quality_id": 80,
                "quality_label": "1080P 高清",
                "audio_id": 30280,
                "cdn_hosts": {"video": "upos-sz-mirrorcoso1.bilivideo.com", "audio": "upos-sz-mirrorcos.bilivideo.com"},
            }
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools), mock.patch.object(
                vp, "find_cookie_file", return_value=None
            ), mock.patch.object(
                vp, "download_bilibili_direct", return_value=(fake_out, direct_meta, [], None)
            ) as dl_mock, redirect_stdout(buf):
                rc = vp.main(["download", "--url", "BV1xx411c7m9", "--out-dir", tmp, "--mode", "video"])
            self.assertEqual(rc, 0)
            dl_mock.assert_called_once()
            res = json.loads(buf.getvalue())
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["engine"], "bilibili_direct")
            self.assertEqual(res["bilibili_direct"]["quality_id"], 80)
            self.assertEqual(Path(res["primary_file"]).resolve(), fake_out.resolve())

    def test_rank_bilibili_stream_urls_prefers_upos_over_pcdn(self) -> None:
        stream_obj = {
            "baseUrl": "https://xy118x212x136x239xy.mcdn.bilivideo.cn:8082/v1/resource/a.m4s",
            "backupUrl": [
                "https://b-baaa91dk8.edge.mountaintoys.cn:4483/x.m4s",
                "https://cn-gd-cm-01-02.bilivideo.com/normal.m4s",
                "https://upos-sz-mirrorcoso1.bilivideo.com/upgcxcode/a.m4s",
                "https://upos-sz-mirrorzos.bilivideo.com/upgcxcode/b.m4s",
            ],
        }
        ranked = vp.rank_bilibili_stream_urls(stream_obj)
        self.assertEqual(
            ranked,
            [
                "https://upos-sz-mirrorcoso1.bilivideo.com/upgcxcode/a.m4s",
                "https://upos-sz-mirrorzos.bilivideo.com/upgcxcode/b.m4s",
                "https://cn-gd-cm-01-02.bilivideo.com/normal.m4s",
                "https://xy118x212x136x239xy.mcdn.bilivideo.cn:8082/v1/resource/a.m4s",
                "https://b-baaa91dk8.edge.mountaintoys.cn:4483/x.m4s",
            ],
        )

    def test_score_bilibili_subtitle_track_prefers_manual_zh_over_ai_and_en(self) -> None:
        tracks = [
            {"lan": "ai-en", "ai_type": 1, "subtitle_url": "//aisubtitle.hdslb.com/1"},
            {"lan": "en-US", "ai_type": 0, "subtitle_url": "//aisubtitle.hdslb.com/2"},
            {"lan": "ai-zh", "ai_type": 1, "subtitle_url": "//aisubtitle.hdslb.com/3"},
            {"lan": "zh-Hant", "ai_type": 0, "subtitle_url": "//aisubtitle.hdslb.com/4"},
            {"lan": "zh-CN", "ai_type": 0, "subtitle_url": "//aisubtitle.hdslb.com/5"},
        ]
        tracks.sort(key=vp._score_bilibili_subtitle_track, reverse=True)
        self.assertEqual([t["lan"] for t in tracks], ["zh-CN", "zh-Hant", "ai-zh", "en-US", "ai-en"])

    def test_bilibili_download_with_cookies_and_ytdlp_routes_to_ytdlp(self) -> None:
        fake_tools = {
            "yt_dlp": {"installed": True, "path": "yt-dlp"},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": False, "path": None},
            "bbdown": {"installed": False, "path": None},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": True,
        }
        seen_cmds: list[list[str]] = []

        def fake_run_cmd(cmd, cwd=None, timeout=300, env=None):
            seen_cmds.append(list(cmd))
            return 0, "ok", ""

        with tempfile.TemporaryDirectory() as tmp:
            cookie_f = Path(tmp) / "cookies.txt"
            cookie_f.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools), mock.patch.object(
                vp, "run_cmd", side_effect=fake_run_cmd
            ), redirect_stdout(buf):
                rc = vp.main(
                    [
                        "download",
                        "--url",
                        "BV1xx411c7m9",
                        "--out-dir",
                        tmp,
                        "--cookies",
                        str(cookie_f),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(seen_cmds), 1)
            self.assertEqual(seen_cmds[0][0], "yt-dlp")
            self.assertEqual(json.loads(buf.getvalue())["engine"], "yt-dlp")

    def test_edge_abe_error_detection(self) -> None:
        self.assertTrue(vp.is_edge_or_chrome_abe_error("ERROR: Failed to decrypt with DPAPI / App-Bound Encryption"))
        self.assertTrue(vp.is_edge_or_chrome_abe_error("ERROR: Permission denied accessing Edge cookie file"))
        self.assertFalse(vp.is_edge_or_chrome_abe_error("ERROR: Permission denied: /tmp/output.mp4"))
        self.assertFalse(vp.is_edge_or_chrome_abe_error("ERROR: Video unavailable"))

    def test_p0_3_validate_video_url_blocks_arg_injection_and_bad_schemes(self) -> None:
        self.assertEqual(
            vp.validate_video_url("https://www.bilibili.com/video/BV1xx411c7m9"),
            "https://www.bilibili.com/video/BV1xx411c7m9",
        )
        self.assertEqual(
            vp.validate_video_url("BV1xx411c7m9"),
            "https://www.bilibili.com/video/BV1xx411c7m9",
        )
        for bad_url in [
            "--exec=calc",
            "-o/tmp/pwn",
            "BV1short",
            "file:///etc/passwd",
            "ftp://example.com/v.mp4",
            "javascript:alert(1)",
            "https://example.com/a b",
            "https://example.com/\nevil",
            "",
        ]:
            with self.assertRaises(ValueError, msg=f"Should reject {bad_url!r}"):
                vp.validate_video_url(bad_url)

        for cli_args in [
            ["fetch", "--url=--exec=whoami"],
            ["fetch", "--url", "file:///etc/passwd"],
            ["download", "--url=--exec=whoami"],
        ]:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = vp.main(cli_args)
            self.assertEqual(rc, 1)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["status"], "error")

    def test_p1_2_is_bilibili_url_strict_hostname_matching(self) -> None:
        for good in [
            "https://www.bilibili.com/video/BV1xx411c7m9",
            "https://bilibili.com/video/BV1xx411c7m9",
            "https://m.bilibili.com/video/BV1xx411c7m9",
            "https://b23.tv/abc123",
            "http://sub.b23.tv/abc123",
            "https://bili2233.cn/xyz123",
        ]:
            self.assertTrue(vp.is_bilibili_url(good), f"Expected Bilibili URL: {good}")

        for bad in [
            "https://evil-bilibili.com/video/BV1xx411c7m9",
            "https://bilibili.com.evil.org/video/BV1xx411c7m9",
            "https://fakeb23.tv/abc",
            "https://b23.tv.attacker.com/abc",
            "file://www.bilibili.com/video/BV1xx411c7m9",
        ]:
            self.assertFalse(vp.is_bilibili_url(bad), f"Expected non-Bilibili URL: {bad}")

        self.assertEqual(vp.extract_video_id_hint("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(vp.extract_video_id_hint("https://youtu.be/dQw4w9WgXcQ?t=10"), "dQw4w9WgXcQ")
        self.assertEqual(vp.extract_video_id_hint("https://www.youtube.com/shorts/abcDEF12345"), "abcDEF12345")

    def test_p0_3_and_p1_2_bbdown_uses_double_dash_dfn_priority_and_option_terminator(self) -> None:
        fake_tools = {
            "yt_dlp": {"installed": True, "path": "yt-dlp"},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": False, "path": None},
            "bbdown": {"installed": True, "path": "BBDown"},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": False,
        }
        seen_cmds: list[list[str]] = []

        def fake_run_cmd(cmd, cwd=None, timeout=300, env=None):
            seen_cmds.append(list(cmd))
            return 0, "ok", ""

        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools), mock.patch.object(
                vp, "run_cmd", side_effect=fake_run_cmd
            ), redirect_stdout(buf):
                rc = vp.main(
                    [
                        "download",
                        "--url",
                        "https://www.bilibili.com/video/BV1xx411c7m9",
                        "--engine",
                        "bbdown",
                        "--out-dir",
                        tmp,
                        "--mode",
                        "video",
                        "-p",
                        "2",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(seen_cmds), 1)
            cmd = seen_cmds[0]
            self.assertIn("--dfn-priority", cmd)
            self.assertNotIn("-dfn-priority", cmd)
            self.assertIn("-p", cmd)
            self.assertEqual(cmd[cmd.index("-p") + 1], "2")
            self.assertEqual(cmd[-2:], ["--", "https://www.bilibili.com/video/BV1xx411c7m9"])

    def test_explicit_bbdown_engine_errors_when_missing(self) -> None:
        fake_tools = {
            "yt_dlp": {"installed": True, "path": "yt-dlp"},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": False, "path": None},
            "bbdown": {"installed": False, "path": None},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": False,
        }
        for subcmd in (
            ["fetch", "--url", "BV1xx411c7m9", "--engine", "bbdown"],
            ["download", "--url", "BV1xx411c7m9", "--engine", "bbdown"],
        ):
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools), redirect_stdout(buf):
                rc = vp.main(subcmd)
            self.assertEqual(rc, 1)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["status"], "error")
            self.assertIn("archived", res["error"])

    def test_fetch_bilibili_zero_login_direct_without_ytdlp_or_bbdown_cleans_stale_subs(self) -> None:
        fake_tools = {
            "yt_dlp": {"installed": False, "path": None},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": True, "path": "ffprobe"},
            "bbdown": {"installed": False, "path": None},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": False,
        }
        fake_meta = {
            "video_id": "BV1xx411c7m9",
            "aid": 170001,
            "cid": 279786,
            "page": 1,
            "pages_count": 1,
            "title": "B站零登录测试视频",
            "webpage_url": "https://www.bilibili.com/video/BV1xx411c7m9",
            "channel": "UP主",
            "duration_seconds": 120,
            "duration": "02:00",
            "upload_date": "20261223",
            "description": "仓库（https://github.com/org/repo）",
            "extracted_links": ["https://github.com/org/repo"],
            "extractor": "bilibili_direct",
        }

        def fake_direct_subs(aid, cid, bvid, sub_dir, cookie_file=None):
            # Verify stale subtitle was cleaned before fetching
            self.assertFalse((sub_dir / "stale.srt").exists())
            out = sub_dir / f"{bvid}.ai-zh.bcc.json"
            out.write_text(
                json.dumps({"body": [{"from": 1.0, "to": 3.0, "content": "使用 List<string> 演示"}]}),
                encoding="utf-8",
            )
            return out, [{"lan": "ai-zh", "lan_doc": "中文（自动生成）", "ai_type": 1}], None

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stale_dir = root / "raw_subtitles"
            stale_dir.mkdir(parents=True)
            (stale_dir / "stale.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nOLD\n", encoding="utf-8")

            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools), mock.patch.object(
                vp, "fetch_bilibili_view_info", return_value=(fake_meta, None)
            ), mock.patch.object(
                vp, "fetch_bilibili_subtitles_direct", side_effect=fake_direct_subs
            ), redirect_stdout(buf):
                rc = vp.main(["fetch", "--url", "BV1xx411c7m9", "--out-dir", tmp, "-p", "1"])
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["has_transcript"])
            self.assertEqual(res["transcript_source"], "bilibili_direct_subtitle")
            transcript_text = Path(res["transcript"]["full_path"]).read_text(encoding="utf-8")
            self.assertIn("List<string>", transcript_text)
            self.assertNotIn("OLD", transcript_text)

    def test_fetch_total_failure_returns_nonzero_error(self) -> None:
        fake_tools = {
            "yt_dlp": {"installed": True, "path": "yt-dlp"},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": False, "path": None},
            "bbdown": {"installed": False, "path": None},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": False,
        }

        def fake_run_cmd(cmd, cwd=None, timeout=300, env=None):
            return 1, "", "ERROR: Video unavailable"

        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools), mock.patch.object(
                vp, "run_cmd", side_effect=fake_run_cmd
            ), redirect_stdout(buf):
                rc = vp.main(["fetch", "--url", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "--out-dir", tmp])
            self.assertEqual(rc, 1)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["status"], "error")
            self.assertFalse(res["has_transcript"])

    def test_p0_3_ytdlp_download_and_fetch_include_double_dash_and_no_playlist(self) -> None:
        fake_tools = {
            "yt_dlp": {"installed": True, "path": "yt-dlp"},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": False, "path": None},
            "bbdown": {"installed": False, "path": None},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": False,
        }
        seen_cmds: list[list[str]] = []

        def fake_run_cmd(cmd, cwd=None, timeout=300, env=None):
            seen_cmds.append(list(cmd))
            if "-J" in cmd:
                return 0, json.dumps({"id": "vid1", "title": "Demo", "duration": 10}), ""
            return 0, "", ""

        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools), mock.patch.object(
                vp, "run_cmd", side_effect=fake_run_cmd
            ), redirect_stdout(buf):
                rc = vp.main(["fetch", "--url", "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123", "--out-dir", tmp])
            self.assertEqual(rc, 0)
            self.assertGreaterEqual(len(seen_cmds), 2)
            for cmd in seen_cmds:
                self.assertIn("--no-playlist", cmd)
                self.assertEqual(cmd[-2:], ["--", "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123"])

    def test_download_repeat_reuses_existing_and_audio_checks_ffmpeg(self) -> None:
        fake_tools_ok = {
            "yt_dlp": {"installed": True, "path": "yt-dlp"},
            "ffmpeg": {"installed": True, "path": "ffmpeg"},
            "ffprobe": {"installed": False, "path": None},
            "bbdown": {"installed": False, "path": None},
            "node": {"installed": True, "path": "node"},
            "faster_whisper": {"installed": False},
            "cookie_file_env_configured": False,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing = root / "dQw4w9WgXcQ.mp4"
            existing.write_bytes(b"fake-mp4-data")
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools_ok), mock.patch.object(
                vp, "run_cmd", return_value=(0, "Already downloaded", "")
            ), redirect_stdout(buf):
                rc = vp.main(["download", "--url", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "--out-dir", tmp])
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            self.assertEqual(Path(res["primary_file"]).resolve(), existing.resolve())
            self.assertTrue(res["reused_existing"])

        fake_tools_no_ffmpeg = dict(fake_tools_ok, ffmpeg={"installed": False, "path": None})
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with mock.patch.object(vp, "detect_tools", return_value=fake_tools_no_ffmpeg), redirect_stdout(buf):
                rc = vp.main(
                    ["download", "--url", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "--out-dir", tmp, "--mode", "audio"]
                )
            self.assertEqual(rc, 1)
            res = json.loads(buf.getvalue())
            self.assertIn("ffmpeg", res["error"])

    def test_asr_default_auto_language_and_error_handling(self) -> None:
        parser = vp.build_parser()
        ns = parser.parse_args(["asr", "--input", "demo.m4a"])
        self.assertEqual(ns.language, "")
        self.assertEqual(ns.initial_prompt, "")

        fake_fw = types.SimpleNamespace(WhisperModel=mock.MagicMock(side_effect=RuntimeError("HF connection failed")))
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "demo.m4a"
            audio.write_bytes(b"fake")
            buf = io.StringIO()
            with mock.patch.object(vp.importlib.util, "find_spec", return_value=object()), mock.patch.dict(
                sys.modules, {"faster_whisper": fake_fw}
            ), redirect_stdout(buf):
                rc = vp.main(["asr", "--input", str(audio), "--out-dir", tmp])
            self.assertEqual(rc, 1)
            res = json.loads(buf.getvalue())
            self.assertEqual(res["status"], "error")
            self.assertIn("HF_ENDPOINT", res["hint"])

    def test_clean_removes_only_temp_video_summary_items(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "video-summary"
            old_dir = cache_root / "old_vid"
            new_dir = cache_root / "new_vid"
            old_dir.mkdir(parents=True)
            new_dir.mkdir(parents=True)
            old_file = old_dir / "clip.mp4"
            new_file = new_dir / "clip.mp4"
            old_file.write_bytes(b"0" * 2048)
            new_file.write_bytes(b"1" * 2048)
            stale_ts = old_file.stat().st_mtime - 10 * 86400
            os.utime(old_file, (stale_ts, stale_ts))
            os.utime(old_dir, (stale_ts, stale_ts))

            buf_dry = io.StringIO()
            with mock.patch.object(vp.tempfile, "gettempdir", return_value=tmp), redirect_stdout(buf_dry):
                rc_dry = vp.main(["clean", "--older-than-days", "7", "--dry-run"])
            self.assertEqual(rc_dry, 0)
            res_dry = json.loads(buf_dry.getvalue())
            self.assertEqual(res_dry["removed_count"], 1)
            self.assertTrue(old_dir.exists())

            buf_real = io.StringIO()
            with mock.patch.object(vp.tempfile, "gettempdir", return_value=tmp), redirect_stdout(buf_real):
                rc_real = vp.main(["clean", "--older-than-days", "7"])
            self.assertEqual(rc_real, 0)
            self.assertFalse(old_dir.exists())
            self.assertTrue(new_dir.exists())

    def test_p1_2_run_cmd_catches_timeout_and_sanitizes_errors(self) -> None:
        with mock.patch.object(
            subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["yt-dlp"], timeout=5, output=b"", stderr=b"slow"),
        ):
            rc, out, err = vp.run_cmd(["yt-dlp", "--version"], timeout=5)
        self.assertEqual(rc, 124)
        self.assertEqual(out, "")
        self.assertIn("timed out after 5s", err)

        sanitized = vp.sanitize_error_text(
            "ERROR: --cookies /home/u/cookies.txt failed for https://x.test?token=secret123&SESSDATA=abc",
            cookie_file="/home/u/cookies.txt",
        )
        self.assertNotIn("/home/u/cookies.txt", sanitized)
        self.assertNotIn("secret123", sanitized)
        self.assertNotIn("SESSDATA=abc", sanitized)
        self.assertIn("<cookies-file>", sanitized)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
    def test_compress_split_keyframes_and_probe_with_real_ffmpeg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_video = root / "sample_1080p.mp4"
            # Generate a 12-second 1920x1080 synthetic video
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=1920x1080:rate=10:duration=12",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=12",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "26",
                    "-c:a",
                    "aac",
                    str(src_video),
                ],
                check=True,
                capture_output=True,
            )

            # 1) HD timestamp keyframes: invalid timestamp returns JSON error, out-of-range skips cleanly with contiguous index
            bad_buf = io.StringIO()
            with redirect_stdout(bad_buf):
                rc_bad = vp.main(["keyframes", "--input", str(src_video), "--mode", "timestamps", "--timestamps", "not-a-ts"])
            self.assertEqual(rc_bad, 1)
            self.assertEqual(json.loads(bad_buf.getvalue())["status"], "error")

            kf_dir = root / "kf"
            buf_kf = io.StringIO()
            with redirect_stdout(buf_kf):
                rc_kf = vp.main(
                    [
                        "keyframes",
                        "--input",
                        str(src_video),
                        "--out-dir",
                        str(kf_dir),
                        "--mode",
                        "timestamps",
                        "--timestamps",
                        "00:01,99:00,00:04",
                    ]
                )
            self.assertEqual(rc_kf, 0)
            kf_res = json.loads(buf_kf.getvalue())
            self.assertEqual(kf_res["frame_count"], 2)
            self.assertEqual([f["index"] for f in kf_res["frames"]], [1, 2])
            self.assertTrue(kf_res["warnings"])
            self.assertTrue(kf_res["preserved_original_resolution"])
            first_frame = Path(kf_res["frames"][0]["path"])
            frame_info = vp.probe_media(first_frame)
            self.assertEqual((frame_info["width"], frame_info["height"]), (1920, 1080))

            # 2) Scene mode works on FFmpeg 9.1 (-fps_mode vfr) + fallback uniform on static video
            scene_vid = root / "scene_cut.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=640x360:r=10:d=3",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=640x360:rate=10:duration=3",
                    "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                    "-map",
                    "[v]",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    str(scene_vid),
                ],
                check=True,
                capture_output=True,
            )
            buf_scene = io.StringIO()
            with redirect_stdout(buf_scene):
                rc_scene = vp.main(
                    [
                        "keyframes",
                        "--input",
                        str(scene_vid),
                        "--out-dir",
                        str(root / "kf_scene"),
                        "--mode",
                        "scene",
                        "--threshold",
                        "0.3",
                        "--min-gap",
                        "1",
                    ]
                )
            self.assertEqual(rc_scene, 0)
            scene_res = json.loads(buf_scene.getvalue())
            self.assertGreaterEqual(scene_res["frame_count"], 1)
            self.assertFalse(scene_res["fallback_uniform"])

            static_vid = root / "static.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=blue:s=320x180:r=5:d=4",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    str(static_vid),
                ],
                check=True,
                capture_output=True,
            )
            buf_static = io.StringIO()
            with redirect_stdout(buf_static):
                rc_static = vp.main(
                    [
                        "keyframes",
                        "--input",
                        str(static_vid),
                        "--out-dir",
                        str(root / "kf_static"),
                        "--mode",
                        "scene",
                        "--max-frames",
                        "3",
                    ]
                )
            self.assertEqual(rc_static, 0)
            static_res = json.loads(buf_static.getvalue())
            self.assertTrue(static_res["fallback_uniform"])
            self.assertEqual(static_res["frame_count"], 3)

            # 3) Compress with odd width=721 succeeds with even width=720 and yuv420p
            comp_dir = root / "comp"
            buf_c = io.StringIO()
            with redirect_stdout(buf_c):
                rc_c = vp.main(
                    [
                        "compress",
                        "--input",
                        str(src_video),
                        "--out-dir",
                        str(comp_dir),
                        "--width",
                        "721",
                        "--max-mb",
                        "18",
                    ]
                )
            self.assertEqual(rc_c, 0)
            c_res = json.loads(buf_c.getvalue())
            self.assertFalse(c_res["split"])
            self.assertTrue(c_res["all_parts_within_limit"])
            comp_detail = vp.probe_media_detailed(Path(c_res["compressed_path"]))
            self.assertEqual(comp_detail["width"], 720)
            self.assertEqual(comp_detail["pix_fmt"], "yuv420p")

            # 4) Compress vertical 360x640 video does NOT upscale to 720
            vert_vid = root / "vertical.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=360x640:rate=5:duration=3",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    str(vert_vid),
                ],
                check=True,
                capture_output=True,
            )
            buf_v = io.StringIO()
            with redirect_stdout(buf_v):
                rc_v = vp.main(["compress", "--input", str(vert_vid), "--out-dir", str(root / "comp_vert"), "--width", "720"])
            self.assertEqual(rc_v, 0)
            v_res = json.loads(buf_v.getvalue())
            self.assertEqual(vp.probe_media(Path(v_res["compressed_path"]))["width"], 360)

            # 5) Auto-split produces 1-indexed *_part_001.mp4
            tiny_cap = max(0.01, round(c_res["compressed_size_mb"] * 0.65, 3))
            split_dir = root / "comp_split"
            buf_s = io.StringIO()
            with redirect_stdout(buf_s):
                rc_s = vp.main(
                    [
                        "compress",
                        "--input",
                        str(src_video),
                        "--out-dir",
                        str(split_dir),
                        "--max-mb",
                        str(tiny_cap),
                    ]
                )
            self.assertEqual(rc_s, 0)
            s_res = json.loads(buf_s.getvalue())
            self.assertTrue(s_res["split"])
            self.assertGreaterEqual(len(s_res["parts"]), 2)
            self.assertTrue(Path(s_res["parts"][0]["path"]).name.endswith("_part_001.mp4"))
            for p in s_res["parts"]:
                self.assertTrue(Path(p["path"]).is_file())

            # 6) Probe + embedded SRT subtitle extraction on MKV
            srt_src = root / "embedded.srt"
            srt_src.write_text("1\n00:00:00,500 --> 00:00:02,500\nEmbedded List<int> line\n", encoding="utf-8")
            mkv_path = root / "with_sub.mkv"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(static_vid),
                    "-i",
                    str(srt_src),
                    "-c",
                    "copy",
                    str(mkv_path),
                ],
                check=True,
                capture_output=True,
            )
            buf_p = io.StringIO()
            with redirect_stdout(buf_p):
                rc_p = vp.main(["probe", "--input", str(mkv_path), "--extract-sub", "--out-dir", str(root / "probe_out")])
            self.assertEqual(rc_p, 0)
            p_res = json.loads(buf_p.getvalue())
            self.assertEqual(len(p_res["media_info"]["subtitle_streams"]), 1)
            self.assertTrue(p_res["media_info"]["subtitle_streams"][0]["is_text_subtitle"])
            self.assertIsNotNone(p_res["transcript"])
            extracted_md = Path(p_res["transcript"]["full_path"]).read_text(encoding="utf-8")
            self.assertIn("Embedded List<int> line", extracted_md)


if __name__ == "__main__":
    unittest.main()
