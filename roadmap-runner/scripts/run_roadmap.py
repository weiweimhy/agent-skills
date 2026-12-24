#!/usr/bin/env python3
"""Antigravity Roadmap 自动推进器外部编排引擎（仅依赖 Python 3.10+ 标准库）。"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import datetime
import errno
import fnmatch
import hashlib
import json
import locale
import os
import random
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Mapping

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_SCHEMA_PATH = SKILL_ROOT / "schemas" / "stage_result.schema.json"
DEFAULT_PROMPT_TEMPLATE_PATH = SKILL_ROOT / "templates" / "stage_prompt.md"
DEFAULT_HANDOFF_TEMPLATE_PATH = SKILL_ROOT / "templates" / "handoff_template.md"

MAX_STAGES_HARD_LIMIT = 50
MIN_HANDOFF_BYTES = 100
TRANSIENT_BACKOFF_SECONDS = (30, 90, 240)
TRANSIENT_JITTER_MAX_SECONDS = 15
PROTECTED_BRANCHES = frozenset({"main", "master"})
MODES = ("accept-edits", "auto", "plan")
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
VCS_TYPES = ("auto", "git", "svn")
DURATION_PART_RE = re.compile(r"(\d+)\s*([hms])", re.IGNORECASE)
DURATION_FULL_RE = re.compile(r"^(?:\d+\s*[hms]\s*)+$", re.IGNORECASE)
DURATION_UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1}
UNVERSIONED_OUT_OF_SCOPE_DIR_CAP = 5000
DISCOVERY_SKIP_DIRS = frozenset({
    ".git",
    ".svn",
    ".hg",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    "Library",
    "Temp",
    "Obj",
    "Logs",
    ".vs",
    ".idea",
    ".gradle",
    ".pytest_cache",
})
RUNTIME_DEFAULTS = {
    "roadmap": "docs/Roadmap.md",
    "vcs": "auto",
    "handoff_dir": None,
    "no_commit": False,
    "max_stages": 3,
    "timeout": 1200,
    "max_duration": None,
    "max_tokens": None,
    "mode": "accept-edits",
    "model": None,
    "effort": None,
}

SAFE_ENV_TEMPLATE_RE = re.compile(r"(^|/)\.env\.(example|sample|template)$", re.IGNORECASE)
SENSITIVE_PATTERNS = (
    re.compile(r"(^|/)\.env[^/]*$", re.IGNORECASE),
    re.compile(r"(^|/)\.ssh(/|$)", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx|crt)$", re.IGNORECASE),
    re.compile(
        r"(^|/)(id_rsa|id_ed25519|id_ecdsa|id_dsa|\.npmrc|\.pypirc|\.netrc|"
        r"oauth_creds\.json|auth\.json|credentials\.json|cookies\.txt)$",
        re.IGNORECASE,
    ),
)

LOG_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.IGNORECASE,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[^\s\"'`]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-+/=]{16,}"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)([?&](?:access_token|refresh_token|api_key|apikey|token|secret|signature|sig|key|auth|sessdata|bili_jct)=)[^&\s\"'`]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b((?:OPENAI|ANTHROPIC|GEMINI|GOOGLE|GITHUB|GH|AWS_SECRET_ACCESS|SLACK|NPM|PYPI)[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)\s*[:=]\s*[\"']?)[^\s\"'`,;]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b(cookie\s*:\s*|sessdata=|bili_jct=)[^\r\n;\"']+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_\-]{20,}|xox[baprs]-[0-9A-Za-z\-]{10,}|AKIA[0-9A-Z]{16})\b"),
        "[REDACTED_TOKEN]",
    ),
)


def _redact_sensitive_text(text: str) -> str:
    """对落盘日志中的常见密钥、Token、私钥与 Cookie 片段做最小脱敏。"""
    if not text:
        return text
    redacted = text
    for pattern, repl in LOG_REDACTION_PATTERNS:
        redacted = pattern.sub(repl, redacted)
    return redacted

TRANSIENT_HINTS = (
    "rate limit",
    "too many requests",
    "resource_exhausted",
    "eof",
    "connection reset",
    "timed out",
    "temporarily unavailable",
    "service unavailable",
    "econnreset",
    "network error",
    "deadline_exceeded",
)

TRANSIENT_HTTP_CODES = ("429", "502", "503", "504")
FATAL_AUTH_HTTP_CODES = ("401", "403")

TOOL_PERMISSION_DENIED_HINTS = (
    "permission denied",
    "tool permission denied",
    "denied by policy",
)

HOST_CONFIG_MAX_BYTES = 1024 * 1024
HOST_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
HOST_TURBO_VALUES = frozenset({
    "AGENT_PERMISSION_PRESET_TURBO",
    "CASCADE_COMMANDS_AUTO_EXECUTION_EAGER",
    "always-proceed",
})
HOST_AUTO_VALUES = frozenset({
    "AGENT_PERMISSION_PRESET_AUTO",
    "CASCADE_COMMANDS_AUTO_EXECUTION_AUTO",
    "auto",
})
REPORT_REPLACE_MAX_ATTEMPTS = 5

FATAL_AUTH_HINTS = (
    "unauthorized",
    "invalid api key",
    "quota exceeded",
    "authentication failed",
    "permission denied",
    "tool permission denied",
    "denied by policy",
    "not logged in",
)

JSON_ERROR_ENVELOPE_KEYS = frozenset({
    "error",
    "err",
    "code",
    "status_code",
    "statuscode",
    "message",
    "detail",
    "reason",
})

HTTP_CODE_PREFIX_RE = re.compile(
    r"(?:https?(?:/\d(?:\.\d)?)?|status(?:[_ ]?code)?|error(?:[_ ]?code)?|err|code|response|returned|got)"
    r"[\s:=/\"'-]{0,6}\b(?P<code>401|403|429|502|503|504)\b"
)
HTTP_CODE_SUFFIX_RE = re.compile(
    r"\b(?P<code>401|403|429|502|503|504)\b[\s:=-]{1,4}"
    r"(?:unauthorized|forbidden|too many requests|rate limit|bad gateway|service unavailable|gateway timeout|deadline[_ ]?exceeded|error)"
)
HTTP_CODE_STANDALONE_RE = re.compile(r"(?m)^[ \t]*(?P<code>401|403|429|502|503|504)[ \t]*$")
PRINT_TIMEOUT_MARKER_RE = re.compile(
    r"(?:--print-timeout|print timeout)[^\n]{0,40}(?:expired|exceeded|reached|timed?[ -]?out|超时)"
    r"|(?:expired|exceeded|reached|timed?[ -]?out|超时)[^\n]{0,40}(?:--print-timeout|print timeout)"
)
UPSTREAM_TRANSIENT_DEADLINE_RE = re.compile(
    r"\b(?:504|502|503|grpc|rpc\s+error|upstream|gateway|client\.timeout|http)\b"
)

STAGE_BLOCKED_RE = re.compile(
    r"^[ \t]*-[ \t]+\[!\][ \t]+\*\*(?P<id>[A-Za-z0-9_.-]+)\*\*[ \t]*(?P<desc>\S.*?)[ \t]*$",
    re.MULTILINE,
)
STAGE_PENDING_RE = re.compile(
    r"^[ \t]*-[ \t]+\[ \][ \t]+\*\*(?P<id>[A-Za-z0-9_.-]+)\*\*[ \t]+(?P<desc>\S.*?)[ \t]*$",
    re.MULTILINE,
)
STAGE_INACTIVE_RE = re.compile(
    r"^[ \t]*-[ \t]+\[[xX-]\][ \t]+\*\*(?P<id>[A-Za-z0-9_.-]+)\*\*(?:[ \t]|$)"
)
UNSUPPORTED_VERIFY_LABEL_RE = re.compile(
    r"(?<!默认)(?:验证|测试命令)\s*[：:]",
)
CHECKBOX_LINE_RE = re.compile(r"^(?P<indent>\s*)(?P<bullet>[-*+])\s+\[(?P<mark>.?)\](?P<rest>.*)$")
FENCE_OPEN_RE = re.compile(
    r"^(?P<prefix>[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?)(?P<marker>`{3,}|~{3,})(?P<info>.*)$"
)
BOLD_TOKEN_RE = re.compile(r"^\s*\*\*(?P<token>[^*]+)\*\*(?P<after>.*)$")
INLINE_CODE_RE = re.compile(r"(`+)(?!`)(.*?)(?<!`)\1(?!`)")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*\)")
STAGE_FLAG_RE = re.compile(r"\[(plan|checkpoint)\]", re.IGNORECASE)
DEFAULT_VERIFY_LABEL_RE = re.compile(
    r"(?:默认验证命令|\bDefault\s+Verify(?:\s+Command)?)\s*[：:]",
    re.IGNORECASE,
)
DEFAULT_VERIFY_RE = re.compile(
    r"(?:默认验证命令|\bDefault\s+Verify(?:\s+Command)?)\s*[：:]\s*`([^`]+)`",
    re.IGNORECASE,
)
STAGE_VERIFY_LABEL_RE = re.compile(
    r"(?:验收|\bVerify)\s*[：:]",
    re.IGNORECASE,
)
STAGE_VERIFY_RE = re.compile(
    r"(?:验收|\bVerify)\s*[：:]\s*`([^`]+)`",
    re.IGNORECASE,
)
STAGE_SPEC_LABEL_RE = re.compile(
    r"\bSpec\s*[：:]",
    re.IGNORECASE,
)
STAGE_SPEC_LINK_RE = re.compile(
    r"\bSpec\s*[：:]\s*\[[^\]]*\]\(([^)]+)\)",
    re.IGNORECASE,
)
ARCH_LABEL_RE = re.compile(
    r"(?:全局契约|\bArchitecture(?:\s+Doc)?)\s*[：:]",
    re.IGNORECASE,
)
ARCH_LINK_RE = re.compile(
    r"(?:全局契约|\bArchitecture(?:\s+Doc)?)\s*[：:]\s*\[[^\]]*\]\(([^)]+)\)",
    re.IGNORECASE,
)
SCOPE_LABEL_RE = re.compile(
    r"(?:作用范围|允许范围|模块范围|\bScope|\bAllowed\s+Paths?)\s*[：:]",
    re.IGNORECASE,
)
HANDOFF_DIR_LABEL_RE = re.compile(
    r"(?:交接目录|\bHandoff\s+Dir(?:ectory)?)\s*[：:]",
    re.IGNORECASE,
)
HANDOFF_DIR_LINK_RE = re.compile(
    r"(?:交接目录|\bHandoff\s+Dir(?:ectory)?)\s*[：:]\s*\[[^\]]*\]\(([^)]+)\)",
    re.IGNORECASE,
)
MANUAL_HINT_RE = re.compile(
    r"(?:手动|人工操作|人工点击|人工登录|人工确认|人工审批|肉眼|目测|截图核对|真机|实机|扫码|弹窗确认|点击界面|\bGUI\b|\bmanual(?:ly)?\b|\bhuman\s+approval\b)",
    re.IGNORECASE,
)
NO_SPEC_COVERAGE_MIN_STAGES = 3
ROADMAP_STAGE_DETAIL_LINE_THRESHOLD = 30
MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}(?:\s|$)")
MD_THEMATIC_BREAK_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
MD_SETEXT_UNDERLINE_RE = re.compile(r"^\s{0,3}(?:=+|-+)\s*$")
MD_NON_SETEXT_TEXT_RE = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|>|#{1,6}(?:\s|$)|<!--)")


@dataclasses.dataclass
class LintIssue:
    severity: str  # "error" | "warning"
    code: str
    line: int  # 1-based; 0 表示文档级问题
    message: str
    snippet: str = ""


@dataclasses.dataclass
class StageInfo:
    state: str  # "pending" | "blocked_existing" | "all_done"
    stage_id: str = ""
    line: str = ""
    desc: str = ""
    spec_path: str = ""
    verify_cmd: str = ""
    is_plan: bool = False
    is_checkpoint: bool = False


@dataclasses.dataclass
class RoadmapMeta:
    default_verify_cmd: str = ""
    architecture_path: str = ""
    scope_paths: list[str] = dataclasses.field(default_factory=list)
    handoff_dir: str = ""
    next_stage: StageInfo = dataclasses.field(default_factory=lambda: StageInfo(state="all_done"))


@dataclasses.dataclass
class VcsInfo:
    vcs_type: str  # "git" | "svn"
    root: Path
    wc_root: Path
    git_dir: Path | None = None
    svn_bin: str = "svn"


@dataclasses.dataclass(frozen=True)
class FileFingerprint:
    exists: bool
    kind: str  # "file" | "dir" | "symlink" | "missing" | "unreadable"
    size: int
    digest: str


@dataclasses.dataclass
class WorktreeSnapshot:
    status_map: dict[str, str]
    fingerprints: dict[str, FileFingerprint]
    meta_signatures: dict[str, str] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    duration_seconds: float = 0.0


def normalize_rel_path(path_str: str) -> str:
    cleaned = path_str.strip().strip('"').strip("'").replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _normalize_vcs_path(path_str: str) -> str:
    """规范化 VCS 原始输出路径：仅在 Windows 统一反斜杠并剥离前导 ./，不剥离真实文件名中的空格或引号。"""
    cleaned = path_str.replace("\\", "/") if os.name == "nt" else path_str
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _path_cmp_key(path_str: str) -> str:
    """跨平台路径比较键：Windows/macOS 使用 1-to-1 lower() 避免 Unicode casefold() 折叠失真。"""
    return path_str.lower() if _is_case_insensitive_fs() else path_str


def normalize_forbid_path(path_str: str) -> str | None:
    cleaned = normalize_rel_path(path_str)
    if not cleaned or cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        return None
    parts = [part for part in cleaned.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        process_query_limited_info = 0x1000
        still_active = 259
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        handle = ctypes.c_void_p(handle)
        try:
            exit_code = ctypes.c_ulong()
            if kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == still_active
            return True
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


class RepoLock:
    """防并发文件锁：Git 使用 .git/roadmap-runner.lock，SVN 使用系统临时目录锁（不污染工作副本）。"""

    def __init__(self, lock_dir: Path, lock_name: str = "roadmap-runner.lock") -> None:
        self.lock_path = lock_dir / lock_name
        self.pid = os.getpid()
        self.acquired = False

    @contextmanager
    def _gc_guard(self):
        path = self.lock_path.with_name(f".{self.lock_path.name}.gc")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.time() - path.stat().st_mtime <= 10:
                raise RuntimeError(f"仓库锁正在维护：{path}")
            path.unlink()
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        try:
            yield
        finally:
            path.unlink(missing_ok=True)

    @staticmethod
    def _metadata(raw: bytes) -> dict:
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.token = uuid.uuid4().hex
        payload = json.dumps({"pid": self.pid, "token": self.token,
                              "started_at": datetime.datetime.now().isoformat()})
        tmp = tempfile.NamedTemporaryFile(dir=self.lock_path.parent, delete=False)
        try:
            with tmp:
                tmp.write(payload.encode())
                tmp.flush()
            for _ in range(3):
                try:
                    try:
                        os.link(tmp.name, self.lock_path)
                    except OSError as exc:
                        if exc.errno not in (errno.ENOTSUP, errno.EPERM, errno.ENOSYS, errno.EXDEV) and getattr(exc, "winerror", 0) not in (1, 50):
                            raise
                        with self._gc_guard(), self.lock_path.open("x", encoding="utf-8") as handle:
                            handle.write(payload)
                    self.acquired = True
                    return
                except FileExistsError:
                    try:
                        raw = self.lock_path.read_bytes()
                        pid = self._metadata(raw).get("pid")
                        if type(pid) is int and is_pid_alive(pid):
                            raise RuntimeError(f"仓库已有存活的 roadmap-runner 进程 (PID={pid})")
                        with self._gc_guard():
                            if self.lock_path.read_bytes() == raw and not (
                                type(pid) is int and is_pid_alive(pid)
                            ):
                                self.lock_path.unlink()
                    except FileNotFoundError:
                        continue
            raise RuntimeError(f"无法获取仓库锁：{self.lock_path}")
        except OSError as exc:
            raise RuntimeError(f"无法获取仓库锁：{exc}") from exc
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def release(self) -> None:
        if not self.acquired:
            return
        try:
            data = self._metadata(self.lock_path.read_bytes())
            if (data["token"] == self.token if "token" in data else data.get("pid") == self.pid):
                self.lock_path.unlink()
        except FileNotFoundError:
            pass
        finally:
            self.acquired = False

    def __enter__(self) -> "RepoLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


def safe_print(
    *args: Any,
    sep: str = " ",
    end: str = "\n",
    file: Any = None,
    flush: bool = False,
) -> None:
    """编码容错控制台输出：遇不可编码字符自动降级 errors='replace'，杜绝 Windows GBK 管道崩溃。"""
    target = sys.stdout if file is None else file
    text = sep.join(str(item) for item in args) + end
    try:
        target.write(text)
    except UnicodeEncodeError:
        enc = getattr(target, "encoding", None) or locale.getpreferredencoding(False) or "ascii"
        safe_text = text.encode(enc, errors="replace").decode(enc, errors="replace")
        target.write(safe_text)
    if flush:
        target.flush()


def _configure_stdio() -> None:
    """在 CLI 入口为标准流配置 UTF-8 / replace 编码容错，避免非 UTF-8 管道触发 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError, LookupError):
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def decode_output(value: bytes | str | None) -> str:
    if not isinstance(value, bytes):
        return value or ""
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        preferred = locale.getpreferredencoding(False) or "utf-8"
        if preferred.lower().replace("-", "") != "utf8":
            try:
                return value.decode(preferred)
            except UnicodeDecodeError:
                return value.decode(preferred, errors="replace")
            except LookupError:
                pass
        return value.decode("utf-8", errors="replace")


def run_git(
    repo: Path,
    args: list[str],
    timeout: int = 120,
    *,
    input_bytes: bytes | None = None,
    literal_pathspecs: bool = False,
) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if literal_pathspecs:
        cmd.append("--literal-pathspecs")
    cmd.extend(["-c", "core.quotepath=false", *args])
    try:
        result = subprocess.run(
            cmd,
            cwd=repo,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        return subprocess.CompletedProcess(
            cmd, result.returncode, decode_output(result.stdout), decode_output(result.stderr)
        )
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, "", f"无法执行 git：{exc}")
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(cmd, 124, decode_output(exc.stdout), decode_output(exc.stderr))


def run_svn(
    repo: Path,
    args: list[str],
    *,
    svn_bin: str = "svn",
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    cmd = [svn_bin, "--non-interactive", *args]
    try:
        result = subprocess.run(cmd, cwd=repo, capture_output=True, timeout=timeout)
        return subprocess.CompletedProcess(
            cmd, result.returncode, decode_output(result.stdout), decode_output(result.stderr)
        )
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, "", f"无法执行 {svn_bin}：{exc}")
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(cmd, 124, decode_output(exc.stdout), decode_output(exc.stderr))


def get_svn_info(repo: Path, *, svn_bin: str = "svn") -> dict[str, str]:
    proc = run_svn(repo, ["info", "--xml"], svn_bin=svn_bin)
    if proc.returncode != 0:
        if proc.returncode == 127:
            raise RuntimeError(
                f"未找到 SVN 命令行工具 `{svn_bin}`（{proc.stderr.strip()}）。"
                "若使用 TortoiseSVN，请勾选安装 Command Line Client Tools，或通过 --svn-bin 指定路径。"
            )
        raise RuntimeError(f"目标路径不是有效的 SVN 工作副本：{repo} ({proc.stderr.strip() or proc.stdout.strip()})")
    try:
        root_elem = ET.fromstring(proc.stdout)
    except ET.ParseError as exc:
        raise RuntimeError(f"无法解析 svn info --xml 输出：{exc}") from exc
    entry = root_elem.find("entry")
    if entry is None:
        raise RuntimeError(f"svn info --xml 缺少 entry 节点：{repo}")
    return {
        "revision": (entry.attrib.get("revision") or "").strip(),
        "url": (entry.findtext("url") or "").strip(),
        "relative_url": (entry.findtext("relative-url") or "").strip(),
        "wc_root": (entry.findtext("wc-info/wcroot-abspath") or "").strip(),
    }


def _find_nearest_vcs_marker(repo: Path) -> str | None:
    cur = repo.resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return "git"
        if (candidate / ".svn").is_dir():
            return "svn"
    return None


def detect_vcs(repo: Path, requested_vcs: str = "auto", *, svn_bin: str = "svn") -> VcsInfo:
    mode = (requested_vcs or "auto").strip().lower()
    if mode not in VCS_TYPES:
        raise ValueError(f"不支持的 --vcs 类型：{requested_vcs}（可选：auto / git / svn）")

    def _init_git() -> VcsInfo:
        toplevel = get_git_toplevel(repo)
        if repo.resolve() != toplevel:
            raise ValueError(f"请传入仓库根目录：{toplevel}")
        git_dir = get_git_dir(repo)
        return VcsInfo(vcs_type="git", root=toplevel, wc_root=toplevel, git_dir=git_dir, svn_bin=svn_bin)

    def _init_svn() -> VcsInfo:
        info = get_svn_info(repo, svn_bin=svn_bin)
        wc_root = Path(info["wc_root"]).resolve() if info.get("wc_root") else repo.resolve()
        return VcsInfo(vcs_type="svn", root=repo.resolve(), wc_root=wc_root, git_dir=None, svn_bin=svn_bin)

    if mode == "git":
        return _init_git()
    if mode == "svn":
        return _init_svn()

    marker = _find_nearest_vcs_marker(repo)
    if marker == "git":
        return _init_git()
    if marker == "svn":
        return _init_svn()

    try:
        return _init_git()
    except RuntimeError as git_err:
        try:
            return _init_svn()
        except RuntimeError as svn_err:
            raise RuntimeError(
                f"目标路径既不是有效的 Git 仓库，也不是有效的 SVN 工作副本：{repo}"
                f"（git: {git_err}；svn: {svn_err}）"
            ) from svn_err


def build_vcs_lock(vcs: VcsInfo) -> RepoLock:
    if vcs.vcs_type == "git" and vcs.git_dir is not None:
        return RepoLock(vcs.git_dir)
    key_source = _path_cmp_key(str(vcs.wc_root.resolve()))
    digest = hashlib.sha256(key_source.encode("utf-8")).hexdigest()[:16]
    lock_dir = Path(tempfile.gettempdir()) / "roadmap-runner-locks"
    return RepoLock(lock_dir, lock_name=f"svn-{digest}.lock")


def get_vcs_branch(vcs: VcsInfo) -> str:
    if vcs.vcs_type == "git":
        return get_current_branch(vcs.root)
    info = get_svn_info(vcs.root, svn_bin=vcs.svn_bin)
    return info.get("relative_url") or info.get("url") or "svn"


def get_vcs_head_state(vcs: VcsInfo, *, targets: list[str] | None = None) -> str:
    if vcs.vcs_type == "git":
        return get_head_commit(vcs.root)
    root_info = get_svn_info(vcs.root, svn_bin=vcs.svn_bin)
    root_url = root_info.get("relative_url") or root_info.get("url") or ""
    root_rev = root_info.get("revision") or ""
    entries: list[str] = [f".={root_url}@r{root_rev}" if root_rev else f".={root_url}"]
    existing_paths: list[str] = []
    seen: set[str] = {"."}
    for raw in targets or []:
        rel = _normalize_vcs_path(raw)
        if not rel or rel in seen:
            continue
        seen.add(rel)
        if (vcs.root / rel).exists():
            existing_paths.append(rel)
        else:
            entries.append(f"{rel}=<absent>")
    if existing_paths:
        proc = run_svn(vcs.root, ["info", "--xml", "--", *existing_paths], svn_bin=vcs.svn_bin)
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                root_elem = ET.fromstring(proc.stdout)
            except ET.ParseError as exc:
                raise RuntimeError(f"无法解析目标路径的 svn info --xml 输出：{exc}") from exc
            parsed_targets = 0
            for entry in root_elem.findall("entry"):
                p = _normalize_vcs_path(entry.attrib.get("path") or "")
                u = (entry.findtext("relative-url") or entry.findtext("url") or "").strip()
                r = (entry.attrib.get("revision") or "").strip()
                if p:
                    parsed_targets += 1
                    entries.append(f"{p}={u}@r{r}" if r else f"{p}={u}")
            if parsed_targets == 0:
                raise RuntimeError("svn info --xml 未返回任何目标路径基线信息，拒绝继续。")
        else:
            # 批量查询失败时逐路径核实：仅放行明确未版本控制的合法新目录，其余错误一律 fail-closed
            for rel in existing_paths:
                one = run_svn(vcs.root, ["info", "--xml", "--", rel], svn_bin=vcs.svn_bin)
                if one.returncode == 0 and one.stdout.strip():
                    try:
                        root_elem = ET.fromstring(one.stdout)
                    except ET.ParseError as exc:
                        raise RuntimeError(f"无法解析 `{rel}` 的 svn info --xml 输出：{exc}") from exc
                    entry = root_elem.find("entry")
                    if entry is None:
                        raise RuntimeError(f"`{rel}` 的 svn info --xml 缺少 entry 节点。")
                    u = (entry.findtext("relative-url") or entry.findtext("url") or "").strip()
                    r = (entry.attrib.get("revision") or "").strip()
                    entries.append(f"{rel}={u}@r{r}" if r else f"{rel}={u}")
                else:
                    err_text = f"{one.stderr}\n{one.stdout}".lower()
                    if (
                        "w155010" in err_text
                        or "not under version control" in err_text
                        or "not a versioned resource" in err_text
                    ):
                        entries.append(f"{rel}=<unversioned>")
                    else:
                        raise RuntimeError(
                            f"校验 SVN 目标基线 `{rel}` 失败（exit={one.returncode}）："
                            f"{one.stderr.strip() or one.stdout.strip()}"
                        )
    return "|".join(sorted(entries))


def get_vcs_recent_commits(vcs: VcsInfo, count: int = 3) -> str:
    if vcs.vcs_type == "git":
        return get_recent_commits(vcs.root, count=count)
    try:
        info = get_svn_info(vcs.root, svn_bin=vcs.svn_bin)
        loc = info.get("relative_url") or info.get("url") or "svn"
        rev = info.get("revision") or "unknown"
        return f"（SVN 工作副本 {loc} @ r{rev}，本地运行不联网拉取远端日志）"
    except RuntimeError:
        return "（SVN 工作副本，本地运行不联网拉取远端日志）"


def get_git_toplevel(repo: Path) -> Path:
    proc = run_git(repo, ["rev-parse", "--show-toplevel"])
    if proc.returncode:
        raise RuntimeError(f"目标路径不是有效的 Git 仓库：{repo} ({proc.stderr.strip()})")
    return Path(proc.stdout.rstrip("\r\n")).resolve()


def get_head_commit(repo: Path) -> str:
    proc = run_git(repo, ["rev-parse", "--verify", "HEAD"])
    return "" if proc.returncode else proc.stdout.strip()


def get_git_dir(repo: Path) -> Path:
    proc = run_git(repo, ["rev-parse", "--git-dir"])
    if proc.returncode != 0:
        raise RuntimeError(f"目标路径不是有效的 Git 仓库：{repo} ({proc.stderr.strip()})")
    raw = proc.stdout.strip()
    git_dir = Path(raw)
    if not git_dir.is_absolute():
        git_dir = (repo / git_dir).resolve()
    return git_dir


def get_current_branch(repo: Path) -> str:
    proc = run_git(repo, ["symbolic-ref", "--short", "HEAD"])
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    fallback = run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if fallback.returncode == 0 and fallback.stdout.strip():
        return fallback.stdout.strip()
    return "HEAD"


def get_recent_commits(repo: Path, count: int = 3) -> str:
    proc = run_git(repo, ["log", f"-n{count}", "--oneline"])
    if proc.returncode != 0 or not proc.stdout.strip():
        return "（尚无历史提交记录）"
    return proc.stdout.strip()


def get_git_status_map(repo: Path) -> dict[str, str]:
    proc = run_git(repo, ["status", "--porcelain=v1", "-uall", "-z"])
    if proc.returncode != 0:
        raise RuntimeError(f"执行 git status 失败：{proc.stderr.strip()}")
    status_map: dict[str, str] = {}
    records = iter(proc.stdout.split("\x00"))
    for record in records:
        if len(record) >= 4:
            xy = record[:2]
            path = _normalize_vcs_path(record[3:])
            if path:
                status_map[path] = xy
            if "R" in xy or "C" in xy:
                old_path = _normalize_vcs_path(next(records, ""))
                if old_path:
                    status_map[old_path] = f"{xy}:from"
    return status_map


def get_git_index_signatures(repo: Path, paths: list[str]) -> dict[str, str]:
    """读取指定路径在 Git index 中的 mode/blob/stage 签名，防止暂存区内容被隐蔽替换。"""
    if not paths:
        return {}
    buckets: dict[str, list[str]] = {}
    chunk: list[str] = []
    chunk_len = 0

    def _flush(batch: list[str]) -> None:
        if not batch:
            return
        proc = run_git(repo, ["ls-files", "--stage", "-z", "--", *batch], literal_pathspecs=True)
        if proc.returncode != 0:
            raise RuntimeError(f"执行 git ls-files --stage 失败：{proc.stderr.strip()}")
        for record in proc.stdout.split("\x00"):
            if not record or "\t" not in record:
                continue
            meta_part, raw_path = record.split("\t", 1)
            rel = _normalize_vcs_path(raw_path)
            if rel:
                buckets.setdefault(rel, []).append(meta_part.strip())

    for path in paths:
        if chunk and chunk_len + len(path) + 1 > 8000:
            _flush(chunk)
            chunk = []
            chunk_len = 0
        chunk.append(path)
        chunk_len += len(path) + 1
    _flush(chunk)
    return {rel: ";".join(sorted(entries)) for rel, entries in buckets.items()}


def get_changed_files(repo: Path) -> list[str]:
    return list(get_git_status_map(repo).keys())


def _expand_unversioned_dir(
    repo: Path,
    dir_rel: str,
    *,
    cap: int | None = None,
) -> list[str]:
    """展开 SVN 未版本控制目录中的文件列表（类似 git status -uall），不跟随符号链接；超上限则 fail-closed。"""
    repo_root = repo.resolve()
    target_dir = repo_root / dir_rel
    if _is_reparse_or_symlink(target_dir) or not target_dir.is_dir():
        return [dir_rel]
    found: list[str] = []
    stack: list[Path] = [target_dir]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.name in (".svn", ".git"):
                        continue
                    entry_path = Path(entry.path)
                    try:
                        rel = entry_path.relative_to(repo_root).as_posix()
                    except ValueError:
                        continue
                    if _is_reparse_or_symlink(entry_path):
                        found.append(rel)
                    elif entry.is_dir(follow_symlinks=False):
                        stack.append(entry_path)
                    else:
                        found.append(rel)
                    if cap is not None and len(found) > cap:
                        raise RuntimeError(
                            f"SVN 工作副本在作用域外存在超过 {cap} 个未版本控制文件的目录（{dir_rel}），"
                            "为避免作用域隔离出现盲区已拒绝继续；请先将该目录加入 svn:ignore，或将 --repo 直接指向独立模块子目录。"
                        )
        except OSError as exc:
            raise RuntimeError(f"无法扫描 SVN 未版本控制目录 {dir_rel}：{exc}") from exc
    return sorted(found) if found else [dir_rel]


def get_svn_prop_signatures(
    repo: Path,
    prop_dirty_paths: list[str],
    *,
    svn_bin: str = "svn",
) -> dict[str, str]:
    """读取存在本地属性变更条目的真实属性哈希，防止已修改属性被二次篡改。"""
    if not prop_dirty_paths:
        return {}
    repo_root = repo.resolve()
    signatures: dict[str, str] = {}
    chunk: list[str] = []
    chunk_len = 0

    def _flush(batch: list[str]) -> None:
        if not batch:
            return
        proc = run_svn(repo, ["proplist", "--xml", "--verbose", "--", *batch], svn_bin=svn_bin)
        if proc.returncode != 0:
            raise RuntimeError(f"执行 svn proplist --xml 失败：{proc.stderr.strip() or proc.stdout.strip()}")
        try:
            root_elem = ET.fromstring(proc.stdout)
        except ET.ParseError as exc:
            raise RuntimeError(f"无法解析 svn proplist --xml 输出：{exc}") from exc
        for target_elem in root_elem.findall(".//target"):
            raw_p = target_elem.attrib.get("path", "")
            if not raw_p:
                continue
            cand = Path(raw_p)
            if not cand.is_absolute():
                cand = repo_root / cand
            try:
                rel = cand.resolve().relative_to(repo_root).as_posix()
            except (OSError, ValueError):
                rel = _normalize_vcs_path(raw_p)
            pairs = sorted(
                (prop.attrib.get("name", ""), prop.text or "")
                for prop in target_elem.findall("property")
            )
            payload = json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            signatures[rel] = hashlib.sha256(payload).hexdigest()

    for path in prop_dirty_paths:
        if chunk and chunk_len + len(path) + 1 > 8000:
            _flush(chunk)
            chunk = []
            chunk_len = 0
        chunk.append(path)
        chunk_len += len(path) + 1
    _flush(chunk)
    return signatures


def get_svn_status_map(
    repo: Path,
    *,
    svn_bin: str = "svn",
    scope_paths: list[str] | None = None,
    extra_allowed: list[str] | None = None,
) -> dict[str, str]:
    proc = run_svn(repo, ["status", "--xml"], svn_bin=svn_bin)
    if proc.returncode != 0:
        raise RuntimeError(f"执行 svn status 失败：{proc.stderr.strip() or proc.stdout.strip()}")
    try:
        root_elem = ET.fromstring(proc.stdout)
    except ET.ParseError as exc:
        raise RuntimeError(f"无法解析 svn status --xml 输出：{exc}") from exc

    repo_root = repo.resolve()
    active_scopes = list(scope_paths or [])
    extra_prefixes = [p for p in (extra_allowed or []) if p]
    status_map: dict[str, str] = {}

    for entry in root_elem.findall(".//entry"):
        raw_path = entry.attrib.get("path", "")
        wc_status = entry.find("wc-status")
        if not raw_path or wc_status is None:
            continue
        item = (wc_status.attrib.get("item") or "none").strip().lower()
        props = (wc_status.attrib.get("props") or "none").strip().lower()
        if item in ("external", "ignored"):
            continue
        if item in ("normal", "none", "") and props in ("none", "normal", ""):
            continue

        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = repo_root / candidate
        try:
            rel = candidate.resolve().relative_to(repo_root).as_posix()
        except (OSError, ValueError):
            norm_raw = _normalize_vcs_path(raw_path)
            if not norm_raw or norm_raw.startswith("/") or re.match(r"^[A-Za-z]:", norm_raw):
                continue
            rel = norm_raw

        if rel in ("", "."):
            if props not in ("none", "normal", ""):
                status_map["."] = f"{item}:{props}"
            continue

        status_val = f"{item}:{props}" if props not in ("none", "normal", "") else item
        full_path = repo_root / rel
        if item == "unversioned" and not _is_reparse_or_symlink(full_path) and full_path.is_dir():
            in_focus = (
                not active_scopes
                or is_path_within_prefixes(rel, active_scopes)
                or is_path_within_prefixes(rel, extra_prefixes)
                or any(
                    is_path_within_prefixes(p, [rel])
                    for p in (*active_scopes, *extra_prefixes)
                )
            )
            cap = None if in_focus else UNVERSIONED_OUT_OF_SCOPE_DIR_CAP
            for expanded in _expand_unversioned_dir(repo_root, rel, cap=cap):
                status_map[expanded] = status_val
        else:
            status_map[rel] = status_val

    return status_map


def get_vcs_status_map(
    vcs: VcsInfo,
    *,
    scope_paths: list[str] | None = None,
    extra_allowed: list[str] | None = None,
) -> dict[str, str]:
    if vcs.vcs_type == "git":
        return get_git_status_map(vcs.root)
    return get_svn_status_map(
        vcs.root,
        svn_bin=vcs.svn_bin,
        scope_paths=scope_paths,
        extra_allowed=extra_allowed,
    )


def fingerprint_path(repo: Path, rel_path: str) -> FileFingerprint:
    target = repo / rel_path
    try:
        info = target.lstat()
    except FileNotFoundError:
        return FileFingerprint(exists=False, kind="missing", size=0, digest="")
    except OSError:
        return FileFingerprint(exists=True, kind="unreadable", size=-1, digest="")

    is_reparse = bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )
    if stat.S_ISLNK(info.st_mode) or is_reparse:
        try:
            link_target = os.readlink(target)
        except OSError:
            link_target = ""
        return FileFingerprint(exists=True, kind="symlink", size=0, digest=link_target)

    if stat.S_ISDIR(info.st_mode):
        return FileFingerprint(exists=True, kind="dir", size=0, digest="")

    if not stat.S_ISREG(info.st_mode):
        return FileFingerprint(exists=True, kind="other", size=info.st_size, digest="")

    size = info.st_size
    try:
        hasher = hashlib.sha256()
        with target.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
        return FileFingerprint(exists=True, kind="file", size=size, digest=hasher.hexdigest())
    except OSError:
        return FileFingerprint(
            exists=True,
            kind="unreadable",
            size=size,
            digest=f"mtime:{getattr(info, 'st_mtime_ns', 0)}",
        )


def take_worktree_snapshot(
    vcs: VcsInfo,
    *,
    scope_paths: list[str] | None = None,
    extra_allowed: list[str] | None = None,
) -> WorktreeSnapshot:
    status_map = get_vcs_status_map(
        vcs,
        scope_paths=scope_paths,
        extra_allowed=extra_allowed,
    )
    fingerprints = {rel: fingerprint_path(vcs.root, rel) for rel in status_map}
    meta_signatures: dict[str, str] = {}
    if vcs.vcs_type == "git" and status_map:
        meta_signatures = get_git_index_signatures(vcs.root, sorted(status_map.keys()))
    elif vcs.vcs_type == "svn" and status_map:
        prop_dirty = sorted(rel for rel, st in status_map.items() if ":" in st)
        if prop_dirty:
            meta_signatures = get_svn_prop_signatures(vcs.root, prop_dirty, svn_bin=vcs.svn_bin)
    return WorktreeSnapshot(
        status_map=status_map,
        fingerprints=fingerprints,
        meta_signatures=meta_signatures,
    )


def diff_snapshots(before: WorktreeSnapshot, after: WorktreeSnapshot) -> list[str]:
    changed: list[str] = []
    all_paths = sorted(set(before.status_map) | set(after.status_map))
    for path in all_paths:
        if path not in before.status_map or path not in after.status_map:
            changed.append(path)
            continue
        if before.status_map[path] != after.status_map[path]:
            changed.append(path)
            continue
        if before.fingerprints.get(path) != after.fingerprints.get(path):
            changed.append(path)
            continue
        if before.meta_signatures.get(path) != after.meta_signatures.get(path):
            changed.append(path)
    return changed


def is_sensitive_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    if SAFE_ENV_TEMPLATE_RE.search(norm):
        return False
    return any(pattern.search(norm) for pattern in SENSITIVE_PATTERNS)


def _is_case_insensitive_fs() -> bool:
    return os.name == "nt" or sys.platform == "darwin"


def normalize_scope_path(repo: Path, base_dir: Path, raw_path: str) -> str | None:
    cleaned = raw_path.strip().strip('"').strip("'").replace("\\", "/")
    if not cleaned:
        return None
    if cleaned.startswith("./") or cleaned.startswith("../") or cleaned in (".", ".."):
        repo_root = repo.resolve()
        candidate = (base_dir / cleaned).resolve()
        try:
            rel = candidate.relative_to(repo_root).as_posix()
        except ValueError:
            return None
        return None if rel in ("", ".") else rel
    return normalize_forbid_path(cleaned)


def is_path_within_prefixes(rel_path: str, prefixes: list[str]) -> bool:
    if not prefixes:
        return False
    norm = _normalize_vcs_path(rel_path)
    candidate = _path_cmp_key(norm)
    for item in prefixes:
        prefix = normalize_forbid_path(item)
        if not prefix:
            continue
        pref_cmp = _path_cmp_key(prefix)
        if candidate == pref_cmp or candidate.startswith(f"{pref_cmp}/"):
            return True
    return False


def is_direct_child_of_dir(rel_path: str, dir_rel: str) -> bool:
    """判断 rel_path 是否为 dir_rel 的直接子文件（防止 docs/handoff 越权覆盖 docs/handoff/<sub-roadmap>/）。"""
    norm_file = _normalize_vcs_path(rel_path)
    norm_dir = normalize_forbid_path(dir_rel)
    if not norm_file or not norm_dir:
        return False
    parent = Path(norm_file).parent.as_posix()
    return _path_cmp_key(parent) == _path_cmp_key(norm_dir)


def is_path_in_effective_scope(
    rel_path: str,
    scope_paths: list[str],
    roadmap_rel: str,
    handoff_dir: str,
) -> bool:
    if not scope_paths:
        return True
    norm = _normalize_vcs_path(rel_path)
    cand = _path_cmp_key(norm)
    rm_cmp = _path_cmp_key(_normalize_vcs_path(roadmap_rel))
    if rm_cmp and cand == rm_cmp:
        return True
    if handoff_dir and is_direct_child_of_dir(norm, handoff_dir):
        return True
    return is_path_within_prefixes(norm, scope_paths)


def find_scope_violations(
    paths: list[str],
    scope_paths: list[str],
    roadmap_rel: str,
    handoff_dir: str,
) -> list[str]:
    if not scope_paths:
        return []
    return [
        p.replace("\\", "/")
        for p in paths
        if not is_path_in_effective_scope(p, scope_paths, roadmap_rel, handoff_dir)
    ]


def find_policy_violations(paths: list[str], forbid_paths: list[str]) -> tuple[list[str], list[str]]:
    sensitive_hits: list[str] = []
    forbidden_hits: list[str] = []
    normalized_forbid = [
        _path_cmp_key(p)
        for item in forbid_paths
        if (p := normalize_forbid_path(item)) is not None
    ]
    for path in paths:
        norm = path.replace("\\", "/")
        if is_sensitive_path(norm):
            sensitive_hits.append(norm)
        for prefix in normalized_forbid:
            candidate = _path_cmp_key(norm)
            if candidate == prefix or candidate.startswith(f"{prefix}/"):
                forbidden_hits.append(norm)
                break
    return sensitive_hits, forbidden_hits


def changed_files_error(
    changed: list[str],
    forbidden: list[str],
    *,
    scope_paths: list[str] | None = None,
    roadmap_rel: str = "",
    handoff_dir: str = "",
) -> str:
    if not changed:
        return "未检测到任何工作区变更（防空提交拦截）"
    sensitive, denied = find_policy_violations(changed, forbidden)
    out_of_scope = find_scope_violations(changed, scope_paths or [], roadmap_rel, handoff_dir)
    reasons = []
    if sensitive:
        reasons.append(f"命中敏感文件红线: {', '.join(sensitive)}")
    if denied:
        reasons.append(f"越权修改禁改目录: {', '.join(denied)}")
    if out_of_scope:
        reasons.append(f"越权修改作用域外文件: {', '.join(out_of_scope)}")
    return "安全门禁拦截，严禁提交：" + "；".join(reasons) if reasons else ""


def _validate_repo_dir_no_symlink(repo: Path, rel_dir: str, label: str) -> str:
    norm = normalize_forbid_path(rel_dir)
    if norm is None:
        raise ValueError(f"{label}必须为仓库内有效相对路径：{rel_dir}")
    repo_root = repo.resolve()
    cur = repo_root
    for part in Path(norm).parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"{label}不能包含符号链接或重解析点：{rel_dir}")
    resolved_dir = (repo_root / norm).resolve()
    try:
        canonical = resolved_dir.relative_to(repo_root).as_posix()
    except ValueError as exc:
        raise ValueError(f"{label}越出仓库目录：{rel_dir}") from exc
    cur = repo_root
    for part in Path(canonical).parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"{label}不能包含符号链接或重解析点：{rel_dir}")
    return canonical


def resolve_handoff_dir(
    repo: Path,
    roadmap_rel: str,
    *,
    cli_handoff_dir: str | None = None,
    header_handoff_dir: str = "",
    config_handoff_dir: str | None = None,
) -> str:
    raw = (
        cli_handoff_dir
        if cli_handoff_dir is not None and cli_handoff_dir.strip()
        else header_handoff_dir.strip()
        if header_handoff_dir.strip()
        else (config_handoff_dir or "").strip()
    )
    if raw:
        return _validate_repo_dir_no_symlink(repo, raw, "交接目录")

    rm_norm = _normalize_vcs_path(roadmap_rel)
    if rm_norm.lower() == "docs/roadmap.md":
        default_dir = "docs/handoff"
    else:
        rm_path = Path(rm_norm)
        parent = rm_path.parent.as_posix()
        base = "handoff" if parent in ("", ".") else f"{parent}/handoff"
        if rm_path.stem.lower() == "roadmap":
            default_dir = base
        else:
            raw_stem = rm_path.stem
            safe_stem = re.sub(r"[^A-Za-z0-9_.\-\u4e00-\u9fff]+", "-", raw_stem).strip("-") or "roadmap"
            if safe_stem != raw_stem:
                stem_hash = hashlib.sha256(raw_stem.encode("utf-8")).hexdigest()[:6]
                safe_stem = f"{safe_stem}-{stem_hash}"
            default_dir = f"{base}/{safe_stem}"
    return _validate_repo_dir_no_symlink(repo, default_dir, "交接目录")


def resolve_scope_paths(
    *,
    cli_scopes: list[str] | None,
    header_scopes: list[str],
    config_scopes: list[str],
) -> list[str]:
    chosen = cli_scopes if cli_scopes else (header_scopes if header_scopes else config_scopes)
    result: list[str] = []
    seen: set[str] = set()
    for item in chosen:
        norm = normalize_forbid_path(item)
        if norm is None:
            raise ValueError(f"作用域路径必须为仓库内有效相对路径：{item}")
        key = _path_cmp_key(norm)
        if key not in seen:
            seen.add(key)
            result.append(norm)
    return result


def resolve_doc_relative_path(repo: Path, base_dir: Path, raw_link: str) -> str:
    clean = raw_link.split("#", 1)[0].strip()
    if not clean:
        return ""
    candidate = (base_dir / clean).resolve()
    try:
        return candidate.relative_to(repo.resolve()).as_posix()
    except ValueError:
        return ""


def _strip_fenced_code_blocks_with_state(text: str) -> tuple[str, int | None]:
    """将 Markdown 围栏代码块内容替换为空行（保持原行号），并返回未闭合围栏的起始行号（1-based 或 None）。"""
    out_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_max_close_indent = 3
    fence_open_line: int | None = None
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        if in_fence:
            stripped = raw_line.strip()
            leading = len(raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))].expandtabs(4))
            if (
                leading <= fence_max_close_indent
                and stripped
                and set(stripped) == {fence_char}
                and len(stripped) >= fence_len
            ):
                in_fence = False
                fence_open_line = None
            out_lines.append("")
            continue
        fence_match = FENCE_OPEN_RE.match(raw_line)
        if fence_match:
            marker = fence_match.group("marker")
            info = fence_match.group("info")
            if marker[0] != "`" or "`" not in info:
                prefix = fence_match.group("prefix")
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                fence_max_close_indent = len(prefix.expandtabs(4)) + 3
                fence_open_line = lineno
                out_lines.append("")
                continue
        out_lines.append(raw_line)
    return "\n".join(out_lines), (fence_open_line if in_fence else None)


def strip_fenced_code_blocks(text: str) -> str:
    """将 Markdown 围栏代码块内容替换为空行，保持原行号不变，供解析与体检共享。"""
    return _strip_fenced_code_blocks_with_state(text)[0]


def _find_inline_code_spans(line: str) -> list[tuple[int, int, str]]:
    """按 CommonMark 规则扫描单行中的所有行内反引号代码跨度，返回 (start, end, inner)。"""
    spans: list[tuple[int, int, str]] = []
    n = len(line)
    i = 0
    while i < n:
        if line[i] != "`":
            i += 1
            continue
        j = i
        while j < n and line[j] == "`":
            j += 1
        tick_len = j - i
        k = j
        found = False
        while k < n:
            if line[k] != "`":
                k += 1
                continue
            m = k
            while m < n and line[m] == "`":
                m += 1
            if m - k == tick_len:
                spans.append((i, m, line[j:k]))
                i = m
                found = True
                break
            k = m
        if not found:
            i = j
    return spans


def _mask_inline_code(line: str, spans: list[tuple[int, int, str]] | None = None) -> str:
    """将行内反引号代码跨度等长替换为空格，保持其余文本字符索引不变。"""
    code_spans = _find_inline_code_spans(line) if spans is None else spans
    if not code_spans:
        return line
    chars = list(line)
    for start, end, _ in code_spans:
        for idx in range(start, end):
            chars[idx] = " "
    return "".join(chars)


def extract_verify_command(line: str, label_re: re.Pattern[str]) -> tuple[bool, str]:
    """在排除行内反引号代码跨度后提取校验命令，兼容多反引号包裹及含单反引号的命令。

    返回 (has_label_outside_code, extracted_command)。
    """
    spans = _find_inline_code_spans(line)
    masked = _mask_inline_code(line, spans)
    matches = list(label_re.finditer(masked))
    if not matches:
        return False, ""
    span_by_start = {start: inner for start, _, inner in spans}
    for match in reversed(matches):
        pos = match.end()
        while pos < len(line) and line[pos].isspace():
            pos += 1
        if pos in span_by_start:
            cmd = span_by_start[pos].strip()
            if cmd:
                return True, cmd
    return True, ""


def _is_recognized_stage_line(raw_line: str) -> bool:
    return bool(
        STAGE_PENDING_RE.match(raw_line)
        or STAGE_BLOCKED_RE.match(raw_line)
        or STAGE_INACTIVE_RE.match(raw_line)
    )


def find_duplicate_stage_ids(visible_text: str) -> list[tuple[str, int, int]]:
    """扫描所有已识别阶段行（[ ] / [!] / [x] / [-]），返回重复 (stage_id, first_line, dup_line)。"""
    seen: dict[str, int] = {}
    duplicates: list[tuple[str, int, int]] = []
    for lineno, raw_line in enumerate(visible_text.splitlines(), start=1):
        match = (
            STAGE_PENDING_RE.match(raw_line)
            or STAGE_BLOCKED_RE.match(raw_line)
            or STAGE_INACTIVE_RE.match(raw_line)
        )
        if not match:
            continue
        stage_id = match.group("id").strip()
        if stage_id in seen:
            duplicates.append((stage_id, seen[stage_id], lineno))
        else:
            seen[stage_id] = lineno
    return duplicates


def _strip_inline_code(line: str) -> str:
    return _mask_inline_code(line)


def _strip_inline_code_and_links(line: str) -> str:
    return MARKDOWN_LINK_RE.sub(" ", _strip_inline_code(line))


def has_stage_flag(line: str, flag: str) -> bool:
    """在排除反引号与 Markdown 链接后的阶段文本中区分大小写匹配 [PLAN] / [CHECKPOINT]。"""
    target = f"[{flag}]"
    cleaned = _strip_inline_code_and_links(line)
    return any(m.group(0) == target for m in STAGE_FLAG_RE.finditer(cleaned))


def parse_roadmap(repo: Path, roadmap_path: Path) -> RoadmapMeta:
    return parse_roadmap_text(repo, roadmap_path, roadmap_path.read_text(encoding="utf-8"))


def _extract_header_default_verify_cmd(visible_text: str) -> str:
    """在首个已识别阶段行之前提取头部默认验证命令。"""
    for raw_line in visible_text.splitlines():
        if _is_recognized_stage_line(raw_line):
            break
        has_label, extracted = extract_verify_command(raw_line, DEFAULT_VERIFY_LABEL_RE)
        if has_label and extracted:
            return extracted
    return ""


def _extract_header_scope_paths_line(
    repo: Path, roadmap_path: Path, raw_line: str
) -> tuple[bool, list[str], list[str]]:
    spans = _find_inline_code_spans(raw_line)
    masked = _mask_inline_code(raw_line, spans)
    match = SCOPE_LABEL_RE.search(masked)
    if not match:
        return False, [], []
    after_pos = match.end()
    raw_tokens: list[str] = []
    for start, _, inner in spans:
        if start < after_pos:
            continue
        for token in re.split(r"[,，;；]+", inner):
            cleaned = token.strip()
            if cleaned:
                raw_tokens.append(cleaned)
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    trailing_plain = masked[after_pos:]
    for bare in re.split(r"[,，;；、\s]+", trailing_plain):
        cleaned_bare = bare.strip()
        if cleaned_bare:
            invalid.append(cleaned_bare)
    for token in raw_tokens:
        norm = normalize_scope_path(repo, roadmap_path.parent, token)
        if norm is None:
            invalid.append(token)
            continue
        key = _path_cmp_key(norm)
        if key not in seen:
            seen.add(key)
            valid.append(norm)
    return True, valid, invalid


def _extract_header_scope_paths(
    repo: Path, roadmap_path: Path, visible_text: str
) -> tuple[bool, list[str], list[str]]:
    """在首个已识别阶段行之前提取头部作用范围（支持多个反引号或逗号分隔；禁止重复声明）。"""
    found = False
    first_valid: list[str] = []
    all_invalid: list[str] = []
    for raw_line in visible_text.splitlines():
        if _is_recognized_stage_line(raw_line):
            break
        has_label, valid, invalid = _extract_header_scope_paths_line(repo, roadmap_path, raw_line)
        if not has_label:
            continue
        if not found:
            found = True
            first_valid = valid
            all_invalid.extend(invalid)
        else:
            all_invalid.append("重复声明作用范围行")
            all_invalid.extend(invalid)
    return found, first_valid, all_invalid


def _extract_header_handoff_dir_line(
    repo: Path, roadmap_path: Path, raw_line: str
) -> tuple[bool, str, str]:
    spans = _find_inline_code_spans(raw_line)
    masked = _mask_inline_code(raw_line, spans)
    match = HANDOFF_DIR_LABEL_RE.search(masked)
    if not match:
        return False, "", ""
    link_match = HANDOFF_DIR_LINK_RE.search(raw_line)
    if link_match:
        raw_target = link_match.group(1).strip()
        resolved = resolve_doc_relative_path(repo, roadmap_path.parent, raw_target)
        return (True, resolved, "") if resolved else (True, "", raw_target)
    after_pos = match.end()
    for start, _, inner in spans:
        if start < after_pos:
            continue
        raw_val = inner.strip()
        if not raw_val:
            return True, "", ""
        resolved = normalize_scope_path(repo, roadmap_path.parent, raw_val)
        return (True, resolved, "") if resolved else (True, "", raw_val)
    return True, "", ""


def _extract_header_handoff_dir(
    repo: Path, roadmap_path: Path, visible_text: str
) -> tuple[bool, str, str]:
    """在首个已识别阶段行之前提取头部交接目录（支持反引号路径或 Markdown 链接；禁止重复声明）。"""
    found = False
    first_resolved = ""
    first_invalid = ""
    for raw_line in visible_text.splitlines():
        if _is_recognized_stage_line(raw_line):
            break
        has_label, resolved, invalid = _extract_header_handoff_dir_line(repo, roadmap_path, raw_line)
        if not has_label:
            continue
        if not found:
            found = True
            first_resolved = resolved
            first_invalid = invalid
        else:
            return True, first_resolved, "重复声明交接目录行"
    return found, first_resolved, first_invalid


def _is_safe_repo_file(repo: Path, rel_path: str) -> bool:
    norm = _normalize_vcs_path(rel_path)
    if not norm or Path(norm).is_absolute() or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return False
    repo_root = repo.resolve()
    cur = repo_root
    for part in Path(norm).parts:
        if part in ("", "."):
            continue
        if part == "..":
            return False
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            return False
    target = (repo_root / norm).resolve()
    try:
        canonical = target.relative_to(repo_root).as_posix()
    except ValueError:
        return False
    cur = repo_root
    for part in Path(canonical).parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            return False
    return target.is_file()


def _validate_roadmap_header_contracts(
    repo: Path, roadmap_path: Path, visible_text: str, roadmap_rel: str
) -> None:
    """在正式/干跑启动前校验 Roadmap 头部安全元数据（作用范围、交接目录），防止格式错误静默退化为全仓模式。"""
    has_scope, valid_scopes, invalid_scopes = _extract_header_scope_paths(repo, roadmap_path, visible_text)
    if has_scope:
        if invalid_scopes:
            raise ValueError(
                f"{roadmap_rel} 头部作用范围包含未用反引号包裹、无效或越出仓库的路径（已拒绝启动）："
                f"{', '.join(invalid_scopes)}"
            )
        if not valid_scopes:
            raise ValueError(
                f"{roadmap_rel} 头部声明了作用范围但未用反引号包裹有效路径（应为 作用范围：`mod/a`, `mod/b`），"
                "已拒绝启动以避免静默退化为全仓模式。"
            )
    has_hd, resolved_hd, bad_hd = _extract_header_handoff_dir(repo, roadmap_path, visible_text)
    if has_hd:
        if bad_hd:
            raise ValueError(f"{roadmap_rel} 头部交接目录无效或越出仓库目录：{bad_hd}")
        if not resolved_hd:
            raise ValueError(
                f"{roadmap_rel} 头部声明了交接目录但缺少反引号路径或 Markdown 链接（应为 交接目录：`mod/a/handoff`）。"
            )


def parse_roadmap_text(repo: Path, roadmap_path: Path, text: str) -> RoadmapMeta:
    visible_text = strip_fenced_code_blocks(text)
    default_verify_cmd = _extract_header_default_verify_cmd(visible_text)
    _, scope_paths, _ = _extract_header_scope_paths(repo, roadmap_path, visible_text)
    _, header_handoff_dir, _ = _extract_header_handoff_dir(repo, roadmap_path, visible_text)

    architecture_path = ""
    arch_match = ARCH_LINK_RE.search(visible_text)
    if arch_match:
        resolved = resolve_doc_relative_path(repo, roadmap_path.parent, arch_match.group(1))
        if resolved and _is_safe_repo_file(repo, resolved):
            architecture_path = resolved
    else:
        try:
            rm_parent_rel = roadmap_path.parent.relative_to(repo.resolve()).as_posix()
        except ValueError:
            try:
                rm_parent_rel = roadmap_path.parent.resolve().relative_to(repo.resolve()).as_posix()
            except ValueError:
                rm_parent_rel = ""
        sibling_rel = (
            "architecture.md"
            if rm_parent_rel == "."
            else f"{rm_parent_rel}/architecture.md"
            if rm_parent_rel
            else ""
        )
        if sibling_rel and _is_safe_repo_file(repo, sibling_rel):
            architecture_path = sibling_rel
        elif _is_safe_repo_file(repo, "docs/architecture.md"):
            architecture_path = "docs/architecture.md"

    blocked_match = STAGE_BLOCKED_RE.search(visible_text)
    if blocked_match:
        stage = StageInfo(
            state="blocked_existing",
            stage_id=blocked_match.group("id").strip(),
            line=blocked_match.group(0).strip(),
            desc=blocked_match.group("desc").strip(),
        )
        return RoadmapMeta(
            default_verify_cmd=default_verify_cmd,
            architecture_path=architecture_path,
            scope_paths=scope_paths,
            handoff_dir=header_handoff_dir,
            next_stage=stage,
        )

    pending_match = STAGE_PENDING_RE.search(visible_text)
    if not pending_match:
        return RoadmapMeta(
            default_verify_cmd=default_verify_cmd,
            architecture_path=architecture_path,
            scope_paths=scope_paths,
            handoff_dir=header_handoff_dir,
            next_stage=StageInfo(state="all_done"),
        )

    line = pending_match.group(0).strip()
    spec_match = STAGE_SPEC_LINK_RE.search(line)
    spec_path = (
        resolve_doc_relative_path(repo, roadmap_path.parent, spec_match.group(1))
        if spec_match
        else ""
    )
    _, verify_cmd = extract_verify_command(line, STAGE_VERIFY_LABEL_RE)

    stage = StageInfo(
        state="pending",
        stage_id=pending_match.group("id").strip(),
        line=line,
        desc=pending_match.group("desc").strip(),
        spec_path=spec_path,
        verify_cmd=verify_cmd,
        is_plan=has_stage_flag(line, "PLAN"),
        is_checkpoint=has_stage_flag(line, "CHECKPOINT"),
    )
    return RoadmapMeta(
        default_verify_cmd=default_verify_cmd,
        architecture_path=architecture_path,
        scope_paths=scope_paths,
        handoff_dir=header_handoff_dir,
        next_stage=stage,
    )


def _describe_malformed_stage_reason(rest: str) -> str:
    bold = BOLD_TOKEN_RE.match(rest)
    if not bold:
        return "缺少加粗 StageID（需写成 `- [ ] **M1-S1** 任务描述`）"
    token = bold.group("token")
    after = bold.group("after")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        if ":" in token or "：" in token:
            return f"StageID `{token}` 中包含冒号（请去掉冒号并留空格，如 `- [ ] **M1-S1** 任务描述`）"
        return f"StageID `{token}` 含非法字符（仅允许 ASCII 字母、数字、_、.、-，不可含空格或中文）"
    if not after.strip():
        return f"StageID `{token}` 缺少任务描述"
    if not after[0].isspace():
        return (
            f"StageID `{token}` 后必须紧跟空格分隔（如 `- [ ] **{token}** 任务描述`，"
            "否则完成门禁无法识别）"
        )
    return "未满足 `- [ ] **<StageID>** 任务描述` 格式"


def _count_effective_stage_detail_lines(lines: list[str]) -> int:
    """统计阶段下方有效正文行数：忽略空行与非代码块内的单行/多行 HTML 注释，围栏代码块内容按非空行计入。"""
    count = 0
    in_comment = False
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_max_close_indent = 3

    for raw_line in lines:
        if in_fence:
            stripped = raw_line.strip()
            leading = len(raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))].expandtabs(4))
            if (
                leading <= fence_max_close_indent
                and stripped
                and set(stripped) == {fence_char}
                and len(stripped) >= fence_len
            ):
                in_fence = False
            if stripped:
                count += 1
            continue

        if not in_comment:
            fence_match = FENCE_OPEN_RE.match(raw_line)
            if fence_match:
                marker = fence_match.group("marker")
                info = fence_match.group("info")
                if marker[0] != "`" or "`" not in info:
                    prefix = fence_match.group("prefix")
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    fence_max_close_indent = len(prefix.expandtabs(4)) + 3
                    count += 1
                    continue

        pos = 0
        visible_chunks: list[str] = []
        n = len(raw_line)
        while pos < n:
            if in_comment:
                end_idx = raw_line.find("-->", pos)
                if end_idx == -1:
                    pos = n
                else:
                    in_comment = False
                    pos = end_idx + 3
            else:
                start_idx = raw_line.find("<!--", pos)
                if start_idx == -1:
                    visible_chunks.append(raw_line[pos:])
                    pos = n
                else:
                    visible_chunks.append(raw_line[pos:start_idx])
                    in_comment = True
                    pos = start_idx + 4
        if "".join(visible_chunks).strip():
            count += 1
    return count


def lint_roadmap_text(
    repo: Path,
    roadmap_path: Path,
    text: str,
    *,
    config_verify_cmd: str = "",
    cli_verify_cmd: str | None = None,
) -> dict[str, Any]:
    """静态体检 Roadmap 文档的机器解析契约、链接有效性与常见写作陷阱。"""
    raw_lines = text.splitlines()
    visible_text, unclosed_fence_line = _strip_fenced_code_blocks_with_state(text)
    meta = parse_roadmap_text(repo, roadmap_path, visible_text)
    issues: list[LintIssue] = []
    if unclosed_fence_line is not None:
        snippet = raw_lines[unclosed_fence_line - 1].strip() if unclosed_fence_line <= len(raw_lines) else ""
        issues.append(
            LintIssue(
                severity="error",
                code="unclosed_code_fence",
                line=unclosed_fence_line,
                message=f"第 {unclosed_fence_line} 行的围栏代码块未闭合，后续所有阶段将被静默吞没",
                snippet=snippet,
            )
        )
    seen_ids: dict[str, int] = {}
    counts = {
        "pending": 0,
        "done": 0,
        "blocked": 0,
        "cancelled": 0,
        "malformed": 0,
    }

    has_explicit_arch = False
    seen_pending_plan = False
    seen_any_stage = False
    active_stage_indent: int | None = None
    active_stage_id = ""
    pending_non_plan_count = 0
    pending_non_plan_with_spec_count = 0
    active_detail_stage: tuple[str, int, str] | None = None
    prev_setext_text_lineno: int | None = None

    def _flush_detail_stage(end_lineno_exclusive: int) -> None:
        nonlocal active_detail_stage
        if active_detail_stage is None:
            return
        detail_stage_id, start_lineno, detail_snippet = active_detail_stage
        active_detail_stage = None
        end_idx = max(start_lineno, min(end_lineno_exclusive - 1, len(raw_lines)))
        effective_lines = _count_effective_stage_detail_lines(raw_lines[start_lineno:end_idx])
        if effective_lines > ROADMAP_STAGE_DETAIL_LINE_THRESHOLD:
            issues.append(
                LintIssue(
                    severity="warning",
                    code="roadmap_detail_heavy",
                    line=start_lineno,
                    message=(
                        f"阶段 `{detail_stage_id}` 未关联 `Spec:` 且下方包含 {effective_lines} 行正文"
                        f"（阈值 {ROADMAP_STAGE_DETAIL_LINE_THRESHOLD} 行），建议将模块设计与实现细节下沉至 `docs/specs/` 并链接"
                    ),
                    snippet=detail_snippet,
                )
            )

    for lineno, raw_line in enumerate(visible_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            prev_setext_text_lineno = None
            continue

        cb_match = CHECKBOX_LINE_RE.match(raw_line)
        if cb_match:
            prev_setext_text_lineno = None
            indent_len = len(cb_match.group("indent").expandtabs(4))
            bullet = cb_match.group("bullet")
            mark = cb_match.group("mark")
            rest = cb_match.group("rest")
            active_stage_indent = None
            active_stage_id = ""

            if bullet != "-":
                if mark in (" ", "!") or (mark == "" and "**" in rest):
                    _flush_detail_stage(lineno)
                    counts["malformed"] += 1
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="malformed_stage_line",
                            line=lineno,
                            message=(
                                f"待办/阻塞行使用了 `{bullet}` 列表符，会被引擎静默忽略"
                                "（请改用 `-`，如 `- [ ] **M1-S1** 任务描述`）"
                            ),
                            snippet=line,
                        )
                    )
                continue

            if mark == "":
                if "**" in rest:
                    _flush_detail_stage(lineno)
                    counts["malformed"] += 1
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="malformed_stage_line",
                            line=lineno,
                            message="复选框 `[]` 缺少内部空格，会被引擎静默忽略（请改写为 `- [ ] **StageID** 任务描述`）",
                            snippet=line,
                        )
                    )
                continue

            if mark in (" ", "!"):
                _flush_detail_stage(lineno)
                stage_match = (
                    STAGE_PENDING_RE.match(raw_line)
                    if mark == " "
                    else STAGE_BLOCKED_RE.match(raw_line)
                )
                if not stage_match:
                    counts["malformed"] += 1
                    reason = _describe_malformed_stage_reason(rest)
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="malformed_stage_line",
                            line=lineno,
                            message=f"待办/阻塞行会被引擎静默忽略：{reason}",
                            snippet=line,
                        )
                    )
                    continue

                stage_id = stage_match.group("id").strip()
                desc = stage_match.group("desc").strip()
                seen_any_stage = True
                active_stage_indent = indent_len
                active_stage_id = stage_id

                if stage_id in seen_ids:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="duplicate_stage_id",
                            line=lineno,
                            message=f"StageID `{stage_id}` 重复（首次出现于第 {seen_ids[stage_id]} 行）",
                            snippet=line,
                        )
                    )
                else:
                    seen_ids[stage_id] = lineno

                if mark == "!":
                    counts["blocked"] += 1
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="blocked_stage",
                            line=lineno,
                            message=f"存在未解除的阻塞阶段 `{stage_id}`，自动推进会在启动前直接停机",
                            snippet=line,
                        )
                    )
                    continue

                counts["pending"] += 1
                is_plan = has_stage_flag(line, "PLAN")
                is_checkpoint = has_stage_flag(line, "CHECKPOINT")

                line_no_code = _strip_inline_code(line)
                line_plain = _strip_inline_code_and_links(line)

                for flag_match in STAGE_FLAG_RE.finditer(line_plain):
                    token = flag_match.group(0)
                    if token != token.upper():
                        issues.append(
                            LintIssue(
                                severity="error",
                                code="invalid_flag_case",
                                line=lineno,
                                message=f"控制标记 `{token}` 区分大小写，必须写作 `{token.upper()}`",
                                snippet=line,
                            )
                        )

                spec_match = STAGE_SPEC_LINK_RE.search(line)
                has_spec_intent = bool(spec_match or STAGE_SPEC_LABEL_RE.search(line_plain))
                if not is_plan:
                    pending_non_plan_count += 1
                    if has_spec_intent:
                        pending_non_plan_with_spec_count += 1
                if not has_spec_intent:
                    active_detail_stage = (stage_id, lineno, line)
                if spec_match:
                    raw_target = spec_match.group(1)
                    resolved_spec = resolve_doc_relative_path(repo, roadmap_path.parent, raw_target)
                    if not resolved_spec:
                        issues.append(
                            LintIssue(
                                severity="error",
                                code="spec_outside_repo",
                                line=lineno,
                                message=f"阶段 `{stage_id}` 的 Spec 链接越出仓库目录或为空：{raw_target}",
                                snippet=line,
                            )
                        )
                    elif not (repo / resolved_spec).is_file():
                        deferred_by_plan = is_plan or seen_pending_plan
                        hint = (
                            "（[PLAN] 阶段若由本阶段产出可忽略）"
                            if is_plan
                            else "（前方存在待执行的 [PLAN] 阶段，若由其产出可忽略，执行本阶段前需确认文件已生成）"
                            if seen_pending_plan
                            else ""
                        )
                        issues.append(
                            LintIssue(
                                severity="warning" if deferred_by_plan else "error",
                                code="missing_spec_file",
                                line=lineno,
                                message=f"阶段 `{stage_id}` 的 Spec 文件不存在：{resolved_spec}{hint}",
                                snippet=line,
                            )
                        )
                elif STAGE_SPEC_LABEL_RE.search(line_plain):
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="invalid_spec_syntax",
                            line=lineno,
                            message=f"阶段 `{stage_id}` 的 `Spec:` 未使用 Markdown 链接格式（应为 `Spec: [标题](相对路径)`）",
                            snippet=line,
                        )
                    )

                has_verify_label, inline_verify = extract_verify_command(line, STAGE_VERIFY_LABEL_RE)
                if has_verify_label and not inline_verify:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="invalid_verify_syntax",
                            line=lineno,
                            message=f"阶段 `{stage_id}` 的行内验收命令无效或未用反引号包裹（应为 验收：`命令` 或 Verify: `命令`）",
                            snippet=line,
                        )
                    )
                elif not inline_verify and UNSUPPORTED_VERIFY_LABEL_RE.search(line_plain):
                    issues.append(
                        LintIssue(
                            severity="warning",
                            code="unsupported_verify_label",
                            line=lineno,
                            message=f"阶段 `{stage_id}` 使用了未识别的验证字段名（引擎仅解析 `验收:` 或 `Verify:`）",
                            snippet=line,
                        )
                    )

                stage_probe = StageInfo(
                    state="pending",
                    stage_id=stage_id,
                    line=line,
                    desc=desc,
                    verify_cmd=inline_verify,
                    is_plan=is_plan,
                    is_checkpoint=is_checkpoint,
                )
                resolved_verify, verify_skip_reason = resolve_verify_spec(
                    cli_verify_cmd, stage_probe, meta, config_verify_cmd
                )
                if not resolved_verify and verify_skip_reason == "unconfigured":
                    issues.append(
                        LintIssue(
                            severity="warning",
                            code="missing_verify_cmd",
                            line=lineno,
                            message=f"阶段 `{stage_id}` 缺少可执行验收命令（行内、头部默认验证命令与项目配置均未提供），门禁 4 将跳过独立复验",
                            snippet=line,
                        )
                    )

                if not is_plan:
                    manual_match = MANUAL_HINT_RE.search(desc)
                    if manual_match:
                        issues.append(
                            LintIssue(
                                severity="warning",
                                code="possible_manual_stage",
                                line=lineno,
                                message=(
                                    f"阶段 `{stage_id}` 描述疑似包含人工交互词「{manual_match.group(0)}」，"
                                    "若依赖人工 GUI/真机操作请移出自动队列，避免无状态 Worker 卡死"
                                ),
                                snippet=line,
                            )
                        )
                if is_plan:
                    seen_pending_plan = True
            elif mark in ("x", "X", "-"):
                inactive_match = STAGE_INACTIVE_RE.match(raw_line)
                if inactive_match:
                    _flush_detail_stage(lineno)
                    seen_any_stage = True
                    if mark == "-":
                        counts["cancelled"] += 1
                    else:
                        counts["done"] += 1
                    stage_id = inactive_match.group("id").strip()
                    if stage_id in seen_ids:
                        issues.append(
                            LintIssue(
                                severity="error",
                                code="duplicate_stage_id",
                                line=lineno,
                                message=f"StageID `{stage_id}` 重复（首次出现于第 {seen_ids[stage_id]} 行）",
                                snippet=line,
                            )
                        )
                    else:
                        seen_ids[stage_id] = lineno
            else:
                if "**" in rest:
                    _flush_detail_stage(lineno)
                    issues.append(
                        LintIssue(
                            severity="warning",
                            code="unknown_checkbox_mark",
                            line=lineno,
                            message=f"未识别的复选框标记 `[{mark}]`（引擎仅识别 `[ ]`、`[x]`、`[!]`、`[-]`）",
                            snippet=line,
                        )
                    )
            continue

        if prev_setext_text_lineno is not None and MD_SETEXT_UNDERLINE_RE.match(raw_line):
            _flush_detail_stage(prev_setext_text_lineno)
            prev_setext_text_lineno = None
        elif MD_HEADING_RE.match(raw_line) or MD_THEMATIC_BREAK_RE.match(raw_line):
            _flush_detail_stage(lineno)
            prev_setext_text_lineno = None
        else:
            leading_ws = len(raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))].expandtabs(4))
            if leading_ws <= 3 and not MD_NON_SETEXT_TEXT_RE.match(raw_line):
                prev_setext_text_lineno = lineno
            else:
                prev_setext_text_lineno = None

        if active_stage_indent is not None:
            line_indent = len(raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))].expandtabs(4))
            if line_indent > active_stage_indent:
                if STAGE_SPEC_LABEL_RE.search(raw_line) or STAGE_VERIFY_LABEL_RE.search(raw_line):
                    issues.append(
                        LintIssue(
                            severity="warning",
                            code="multiline_stage_metadata",
                            line=lineno,
                            message=(
                                f"阶段 `{active_stage_id}` 下方缩进子项包含 `Spec:` 或 `验收:`/`Verify:`，"
                                "引擎仅解析阶段行内的元数据，请移回阶段同行"
                            ),
                            snippet=line,
                        )
                    )
            else:
                active_stage_indent = None
                active_stage_id = ""

        if not seen_any_stage:
            has_dv_label, dv_cmd = extract_verify_command(raw_line, DEFAULT_VERIFY_LABEL_RE)
            if has_dv_label:
                if not dv_cmd:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="invalid_default_verify_syntax",
                            line=lineno,
                            message="头部默认验证命令无效或未用反引号包裹（应为 默认验证命令：`命令` 或 Default Verify: `命令`）",
                            snippet=line,
                        )
                    )
                elif dv_cmd.lower() == "none":
                    issues.append(
                        LintIssue(
                            severity="warning",
                            code="unsupported_global_verify_none",
                            line=lineno,
                            message=(
                                "头部默认验证命令不支持通过 `none` 全局跳过（将被当作普通命令执行）；"
                                "若需跳过请按阶段写行内 验收：`none`、标记 `[PLAN]` 或通过 CLI `--verify-cmd none`"
                            ),
                            snippet=line,
                        )
                    )

            has_scope_label, valid_scopes, invalid_scopes = _extract_header_scope_paths_line(
                repo, roadmap_path, raw_line
            )
            if has_scope_label:
                if not valid_scopes and not invalid_scopes:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="invalid_scope_syntax",
                            line=lineno,
                            message="头部作用范围缺少反引号路径（应为 作用范围：`modules/auth`, `tests/auth` 或 Scope: `modules/auth`）",
                            snippet=line,
                        )
                    )
                for bad_scope in invalid_scopes:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="scope_outside_repo",
                            line=lineno,
                            message=f"头部作用范围路径无效或越出仓库目录：{bad_scope}",
                            snippet=line,
                        )
                    )
                for ok_scope in valid_scopes:
                    if not (repo / ok_scope).exists():
                        issues.append(
                            LintIssue(
                                severity="warning",
                                code="missing_scope_path",
                                line=lineno,
                                message=f"头部作用范围路径当前不存在（若由后续阶段新建可忽略）：{ok_scope}",
                                snippet=line,
                            )
                        )

            has_hd_label, resolved_hd, bad_hd = _extract_header_handoff_dir_line(
                repo, roadmap_path, raw_line
            )
            if has_hd_label:
                if bad_hd:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="handoff_dir_outside_repo",
                            line=lineno,
                            message=f"头部交接目录路径无效或越出仓库目录：{bad_hd}",
                            snippet=line,
                        )
                    )
                elif not resolved_hd:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="invalid_handoff_dir_syntax",
                            line=lineno,
                            message="头部交接目录缺少反引号路径或 Markdown 链接（应为 交接目录：`modules/auth/handoff`）",
                            snippet=line,
                        )
                    )

        if ARCH_LABEL_RE.search(raw_line):
            has_explicit_arch = True
            arch_match = ARCH_LINK_RE.search(raw_line)
            if not arch_match:
                issues.append(
                    LintIssue(
                        severity="error",
                        code="invalid_arch_syntax",
                        line=lineno,
                        message="头部全局契约未使用 Markdown 链接格式（应为 全局契约：[architecture.md](architecture.md)）",
                        snippet=line,
                    )
                )
            else:
                raw_arch = arch_match.group(1)
                resolved_arch = resolve_doc_relative_path(repo, roadmap_path.parent, raw_arch)
                if not resolved_arch:
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="arch_outside_repo",
                            line=lineno,
                            message=f"全局契约链接越出仓库目录或为空：{raw_arch}",
                            snippet=line,
                        )
                    )
                elif not (repo / resolved_arch).is_file():
                    issues.append(
                        LintIssue(
                            severity="error",
                            code="missing_arch_file",
                            line=lineno,
                            message=f"全局契约文件不存在：{resolved_arch}",
                            snippet=line,
                        )
                    )

    _flush_detail_stage(len(raw_lines) + 1)

    if pending_non_plan_count >= NO_SPEC_COVERAGE_MIN_STAGES and pending_non_plan_with_spec_count == 0:
        issues.append(
            LintIssue(
                severity="warning",
                code="no_spec_coverage",
                line=0,
                message=(
                    f"存在 {pending_non_plan_count} 个未完成的非 `[PLAN]` 阶段且全部未关联 `Spec:`，"
                    "建议将模块设计与实现细节下沉至 `docs/specs/` 并逐阶段链接（允许多个阶段共用同一模块 Spec；极简纯索引可忽略）"
                ),
            )
        )

    if config_verify_cmd.strip().lower() == "none":
        issues.append(
            LintIssue(
                severity="warning",
                code="unsupported_global_verify_none",
                line=0,
                message=(
                    "项目配置 `default_verify_cmd` 不支持通过 `\"none\"` 全局跳过（将被当作普通命令执行）；"
                    "若需跳过请按阶段写行内 验收：`none`、标记 `[PLAN]` 或通过 CLI `--verify-cmd none`"
                ),
            )
        )

    sibling_arch_exists = (roadmap_path.parent / "architecture.md").is_file()
    if not has_explicit_arch and not sibling_arch_exists and not (repo / "docs" / "architecture.md").is_file():
        issues.append(
            LintIssue(
                severity="warning",
                code="missing_architecture_doc",
                line=0,
                message="未声明 `全局契约` 且无同目录或默认 `docs/architecture.md`（小项目可忽略）",
            )
        )

    total_recognized = counts["pending"] + counts["done"] + counts["blocked"] + counts["cancelled"]
    if total_recognized == 0 and counts["malformed"] == 0:
        issues.append(
            LintIssue(
                severity="warning",
                code="no_stages_found",
                line=0,
                message="文档中未检测到任何符合 `- [ ] **StageID**` 格式的阶段行（如使用标题或表格编写阶段，请改写为标准任务行）",
            )
        )

    error_count = sum(1 for item in issues if item.severity == "error")
    warning_count = sum(1 for item in issues if item.severity == "warning")
    return {
        "error_count": error_count,
        "warning_count": warning_count,
        "summary": counts,
        "issues": [dataclasses.asdict(item) for item in issues],
    }


def lint_roadmap(
    repo: Path,
    roadmap_path: Path,
    *,
    config_verify_cmd: str = "",
    cli_verify_cmd: str | None = None,
) -> dict[str, Any]:
    return lint_roadmap_text(
        repo,
        roadmap_path,
        roadmap_path.read_text(encoding="utf-8"),
        config_verify_cmd=config_verify_cmd,
        cli_verify_cmd=cli_verify_cmd,
    )


def is_stage_checked_done(roadmap_path: Path, stage_id: str) -> bool:
    text = strip_fenced_code_blocks(roadmap_path.read_text(encoding="utf-8"))
    pattern = re.compile(
        rf"^[ \t]*-[ \t]+\[[xX]\][ \t]+\*\*{re.escape(stage_id)}\*\*(?:[ \t]|$)",
        re.MULTILINE,
    )
    return bool(pattern.search(text))


def is_stage_marked_blocked(roadmap_path: Path, stage_id: str) -> bool:
    text = strip_fenced_code_blocks(roadmap_path.read_text(encoding="utf-8"))
    return any(match.group("id").strip() == stage_id for match in STAGE_BLOCKED_RE.finditer(text))


def discover_roadmaps(
    repo: Path,
    config_roadmap: str = "",
    *,
    config_scopes: list[str] | None = None,
    config_handoff_dir: str | None = None,
) -> list[dict[str, Any]]:
    """扫描仓库内所有候选 Roadmap 文档（跳过构建/依赖目录与符号链接），供大型多 Roadmap 项目选择。"""
    repo_root = repo.resolve()
    candidates: set[Path] = set()
    if config_roadmap.strip():
        try:
            cfg_path, _ = _resolve_roadmap_path_safely(repo_root, config_roadmap)
            if cfg_path.is_file():
                candidates.add(cfg_path)
        except ValueError:
            pass

    stack: list[Path] = [repo_root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    entry_path = Path(entry.path)
                    if _is_reparse_or_symlink(entry_path):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name in DISCOVERY_SKIP_DIRS:
                            continue
                        stack.append(entry_path)
                    elif entry.is_file(follow_symlinks=False):
                        name_lower = entry.name.lower()
                        if name_lower.endswith(".md") and "roadmap" in name_lower:
                            candidates.add(entry_path.resolve())
        except OSError:
            continue

    items: list[dict[str, Any]] = []
    for path in sorted(candidates, key=lambda p: p.relative_to(repo_root).as_posix().lower()):
        rel = path.relative_to(repo_root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            visible = strip_fenced_code_blocks(text)
            meta = parse_roadmap_text(repo_root, path, visible)
            pending = sum(1 for _ in STAGE_PENDING_RE.finditer(visible))
            blocked = sum(1 for _ in STAGE_BLOCKED_RE.finditer(visible))
            done = 0
            cancelled = 0
            for raw_line in visible.splitlines():
                if STAGE_INACTIVE_RE.match(raw_line):
                    cb = CHECKBOX_LINE_RE.match(raw_line)
                    if cb and cb.group("mark") == "-":
                        cancelled += 1
                    else:
                        done += 1
            try:
                effective_scopes = resolve_scope_paths(
                    cli_scopes=[],
                    header_scopes=meta.scope_paths,
                    config_scopes=list(config_scopes or []),
                )
            except ValueError:
                effective_scopes = list(meta.scope_paths)
            try:
                resolved_hd = resolve_handoff_dir(
                    repo_root,
                    rel,
                    header_handoff_dir=meta.handoff_dir,
                    config_handoff_dir=config_handoff_dir,
                )
            except ValueError:
                resolved_hd = ""
            items.append({
                "path": rel,
                "state": meta.next_stage.state,
                "next_stage_id": meta.next_stage.stage_id,
                "pending": pending,
                "done": done,
                "blocked": blocked,
                "cancelled": cancelled,
                "scope_paths": effective_scopes,
                "handoff_dir": resolved_hd,
            })
        except (OSError, UnicodeDecodeError):
            continue
    return items


def find_latest_handoff(repo: Path, handoff_dir_rel: str = "docs/handoff") -> str:
    try:
        safe_dir_rel = _validate_repo_dir_no_symlink(repo, handoff_dir_rel or "docs/handoff", "交接目录")
    except ValueError:
        return "（无历史交接文档，本阶段为首个推进阶段）"
    repo_root = repo.resolve()
    handoff_dir = repo_root / safe_dir_rel
    if not handoff_dir.is_dir() or _is_reparse_or_symlink(handoff_dir):
        return "（无历史交接文档，本阶段为首个推进阶段）"
    candidates = [
        p
        for p in handoff_dir.glob("*.md")
        if not _is_reparse_or_symlink(p) and p.is_file()
    ]
    files = sorted(
        candidates,
        key=lambda p: (p.lstat().st_mtime, p.name),
        reverse=True,
    )
    if not files:
        return "（无历史交接文档，本阶段为首个推进阶段）"
    return files[0].relative_to(repo_root).as_posix()


def build_scope_notice(
    scope_paths: list[str],
    roadmap_rel: str,
    handoff_dir: str,
    ignored_dirty_count: int = 0,
) -> str:
    if not scope_paths:
        return ""
    allowed_items = list(scope_paths)
    if roadmap_rel and roadmap_rel not in allowed_items:
        allowed_items.append(roadmap_rel)
    if handoff_dir and handoff_dir not in allowed_items:
        allowed_items.append(f"{handoff_dir}/")
    allowed_text = "、".join(f"`{item}`" for item in allowed_items)
    dirty_note = (
        f"当前工作区在作用域外已有 {ignored_dirty_count} 个无关未提交改动，"
        "它们属于其他任务，**严禁修改、删除、还原（revert/checkout）或暂存这些作用域外文件**。"
        if ignored_dirty_count > 0
        else "严禁修改、删除或触碰任何作用域外文件。"
    )
    return (
        f"> 【模块作用域隔离】本 Roadmap 仅允许写入以下路径：{allowed_text}（交接目录仅允许直接写入单阶段文档）。\n"
        f"> {dirty_note}外层引擎会在提交/收尾前比对文件与元数据快照，任何越界改动都会触发安全门禁停机。"
    )


def build_commit_policy_notice(vcs_type: str, commit_enabled: bool, scoped: bool = False) -> str:
    if vcs_type == "svn":
        return (
            "严禁执行 `svn commit`、`svn switch`、`svn update`、`svn relocate`、`svn merge` "
            "或对作用域外文件执行 `svn revert`/`svn delete`（本仓库为 SVN 项目，自动推进仅在本地工作副本推进，"
            "绝不向远端 SVN 服务器自动提交；请使用 `svn status`/`svn diff` 核验改动）。"
        )
    if not commit_enabled:
        return (
            "严禁执行 `git commit`、`git push`、`git switch`、`git checkout <branch>`、`git reset`、"
            "`git rebase` 或任何切换分支、移动 HEAD 及远程写操作（当前为 `--no-commit` 本地推进模式，"
            "外层脚本验证通过后保留本地改动不自动提交）。"
        )
    if scoped:
        return (
            "严禁执行 `git commit`、`git push`、`git switch`、`git checkout <branch>`、`git reset`、"
            "`git rebase` 或对作用域外文件执行 `git checkout --`/`git restore`/`git add`（本地提交统一由外层脚本"
            "仅针对本阶段作用域内变更执行定向提交，绝不触碰作用域外未提交改动）。"
        )
    return (
        "严禁执行 `git commit`、`git push`、`git switch`、`git checkout <branch>`、`git reset`、"
        "`git rebase` 或任何切换分支、移动 HEAD 及远程写操作（本地提交统一由外层脚本在独立复验后执行）。"
    )


def render_stage_prompt(
    template_path: Path,
    *,
    stage: StageInfo,
    roadmap_rel: str,
    architecture_rel: str,
    prev_handoff_rel: str,
    handoff_template_path: Path,
    recent_commits: str,
    retry_notice: str = "",
    handoff_dir: str = "docs/handoff",
    vcs_type: str = "git",
    commit_enabled: bool = True,
    scope_paths: list[str] | None = None,
    ignored_dirty_count: int = 0,
) -> str:
    template = template_path.read_text(encoding="utf-8")
    scope_notice = build_scope_notice(
        scope_paths or [], roadmap_rel, handoff_dir, ignored_dirty_count=ignored_dirty_count
    )
    commit_policy_notice = build_commit_policy_notice(
        vcs_type, commit_enabled, scoped=bool(scope_paths)
    )
    vcs_diff_cmd = "svn diff" if vcs_type == "svn" else "git diff"
    replacements = {
        "{stage_id}": stage.stage_id,
        "{stage_line}": stage.line,
        "{roadmap_path}": roadmap_rel,
        "{architecture_path}": architecture_rel or "（无全局架构契约文件）",
        "{stage_spec_path}": stage.spec_path or "（无独立 Spec，以 Roadmap 阶段描述为准）",
        "{handoff_dir}": handoff_dir or "docs/handoff",
        "{prev_handoff_path}": prev_handoff_rel,
        "{handoff_template_path}": str(handoff_template_path),
        "{recent_commits}": recent_commits,
        "{vcs_type}": vcs_type.upper(),
        "{vcs_diff_cmd}": vcs_diff_cmd,
        "{scope_notice}": scope_notice,
        "{commit_policy_notice}": commit_policy_notice,
        "{retry_notice}": retry_notice.strip(),
    }
    rendered = template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)
    return rendered


def build_dirty_resume_notice(
    reason: str,
    changed_files: list[str],
    *,
    vcs_type: str = "git",
    scoped: bool = False,
) -> str:
    preview = ", ".join(changed_files[:10])
    if len(changed_files) > 10:
        preview += f" 等共 {len(changed_files)} 个文件"
    status_hint = "`svn status` 和 `svn diff`" if vcs_type == "svn" else "`git status` 和 `git diff --stat`"
    scope_hint = "（仅处理本模块作用域内文件，切勿触碰作用域外改动）" if scoped else ""
    return (
        f"> 【重试接续提醒】当前工作区存在已有改动（原因：{reason}；涉及：{preview}）。\n"
        f"> 请先运行 {status_hint} 盘点已有进展{scope_hint}，在现有基础上继续补全并完成验证，"
        "切勿重复覆盖或盲目回滚有效代码。"
    )


def build_verify_retry_notice(verify_cmd: str, returncode: int, combined_output: str) -> str:
    tail_lines = combined_output.splitlines()[-80:]
    tail_text = "\n".join(tail_lines).strip() or "（无输出）"
    return (
        f"> 【验证失败定点修复（第 2 轮也是最后 1 轮）】外部脚本独立复验命令 `{verify_cmd}` 失败"
        f"（退出码 {returncode}）。当前工作区保留了上一轮全部改动，请先根据下方真实失败输出定位根因并修复，"
        "重新跑通测试后再更新交接文档并返回 JSON；若仍无法解决，必须按两轮止损规则返回 `status: \"blocked\"`。\n\n"
        "```text\n"
        f"{tail_text}\n"
        "```"
    )


def build_agy_command(
    *,
    agy_bin: str,
    schema_path: Path,
    timeout_sec: int,
    mode: str,
    model: str | None,
    effort: str | None,
    dangerously_skip_permissions: bool,
) -> list[str]:
    """构建本机 agy 非交互命令（Prompt 通过 UTF-8 stdin 管道传入，不带 -p）。"""
    cmd = [
        agy_bin,
        "--output-format",
        "json",
        "--json-schema",
        str(schema_path),
        "--mode",
        mode,
        "--print-timeout",
        f"{timeout_sec}s",
        "--disable-slash-commands",
    ]
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    if dangerously_skip_permissions:
        cmd.append("--dangerously-skip-permissions")
    return cmd


def default_agy_executor(
    repo: Path,
    cmd: list[str],
    prompt: str,
    timeout_sec: int,
    env: dict[str, str],
) -> ProcessResult:
    return run_process(repo, cmd, timeout_sec + 60, prompt=prompt, env=env)


class _WindowsJobObject:
    """Windows 原生 Job Object 封装（JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE），保障整棵子进程树原子销毁。"""

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    def __init__(self) -> None:
        self._kernel32: Any = None
        self._handle: int | None = None
        if os.name != "nt":
            return
        try:
            import ctypes.wintypes as wt

            class _BasicLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wt.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wt.DWORD),
                    ("SchedulingClass", wt.DWORD),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _ExtendedLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimitInfo),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
            k32.CreateJobObjectW.restype = wt.HANDLE
            k32.SetInformationJobObject.argtypes = [wt.HANDLE, wt.INT, ctypes.c_void_p, wt.DWORD]
            k32.SetInformationJobObject.restype = wt.BOOL
            k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
            k32.AssignProcessToJobObject.restype = wt.BOOL
            k32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
            k32.TerminateJobObject.restype = wt.BOOL
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.CloseHandle.restype = wt.BOOL

            handle = k32.CreateJobObjectW(None, None)
            if not handle:
                return
            info = _ExtendedLimitInfo()
            info.BasicLimitInformation.LimitFlags = self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(
                handle,
                self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                k32.CloseHandle(handle)
                return
            self._kernel32 = k32
            self._handle = int(handle)
        except (OSError, AttributeError, ValueError):
            self._kernel32 = None
            self._handle = None

    def assign(self, proc: Any) -> bool:
        if self._handle is None or self._kernel32 is None:
            return False
        raw_handle = getattr(proc, "_handle", None)
        if not isinstance(raw_handle, int) or raw_handle <= 0:
            return False
        try:
            return bool(self._kernel32.AssignProcessToJobObject(self._handle, raw_handle))
        except (OSError, ValueError):
            return False

    def terminate(self, exit_code: int = 1) -> bool:
        if self._handle is None or self._kernel32 is None:
            return False
        try:
            return bool(self._kernel32.TerminateJobObject(self._handle, exit_code))
        except (OSError, ValueError):
            return False

    def close(self) -> None:
        if self._handle is None or self._kernel32 is None:
            return
        handle = self._handle
        self._handle = None
        try:
            self._kernel32.CloseHandle(handle)
        except (OSError, ValueError):
            pass


def _kill_process_tree(proc: Any, job: _WindowsJobObject | None = None) -> None:
    """跨平台彻底清理子进程树：Windows Job Object + taskkill /T /F 兜底，POSIX killpg。"""
    if os.name == "nt":
        if job is not None:
            job.terminate(1)
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


@contextmanager
def _termination_signal_guard():
    """在主线程中将 SIGTERM / SIGBREAK 转为 KeyboardInterrupt，确保清理子进程树后再释放锁。"""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    signals_to_guard = [signal.SIGTERM]
    if hasattr(signal, "SIGBREAK"):
        signals_to_guard.append(signal.SIGBREAK)
    previous: list[tuple[int, Any]] = []

    def _handle_term(signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt(f"收到终止信号 ({signum})")

    try:
        for sig in signals_to_guard:
            try:
                old = signal.getsignal(sig)
                signal.signal(sig, _handle_term)
                previous.append((sig, old))
            except (OSError, ValueError):
                pass
        yield
    finally:
        for sig, old in previous:
            try:
                signal.signal(sig, old)
            except (OSError, ValueError):
                pass


def run_process(repo: Path, cmd: list[str] | str, timeout: int, *,
                prompt: str | None = None, env: dict[str, str] | None = None) -> ProcessResult:
    started = time.monotonic()
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    job = _WindowsJobObject() if os.name == "nt" else None
    try:
        proc = subprocess.Popen(cmd, cwd=repo, env=env, shell=isinstance(cmd, str),
                                stdin=subprocess.PIPE if prompt is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group)
    except OSError as exc:
        if job is not None:
            job.close()
        return ProcessResult(127, "", f"[runner] 无法启动进程：{exc}", False, time.monotonic() - started)

    if job is not None:
        job.assign(proc)

    try:
        try:
            out, err = proc.communicate(prompt.encode() if prompt is not None else None, timeout=timeout)
            return ProcessResult(proc.returncode, decode_output(out), decode_output(err),
                                 False, time.monotonic() - started)
        except subprocess.TimeoutExpired as exc:
            _kill_process_tree(proc, job)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = exc.stdout, exc.stderr
                try:
                    proc.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            return ProcessResult(124, decode_output(out), f"{decode_output(err)}\n[runner] 超时 ({timeout}s)",
                                 True, time.monotonic() - started)
        except BaseException:
            try:
                _kill_process_tree(proc, job)
                try:
                    proc.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            except BaseException:
                if job is not None:
                    job.terminate(1)
                try:
                    proc.kill()
                except OSError:
                    pass
            raise
    finally:
        if job is not None:
            job.close()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _extract_stdout_error_text(stdout_text: str) -> str:
    """当非零退出时提取可用于故障分类的 stdout 文本：忽略正常业务/回复封包，保留纯文本或非封包错误 JSON。"""
    parsed = _try_parse_json_object(stdout_text)
    if parsed is None:
        return stdout_text[-1200:]
    lower_keys = {str(k).lower() for k in parsed.keys()}
    if lower_keys & JSON_ERROR_ENVELOPE_KEYS:
        return stdout_text[-1200:]
    return ""


def _match_http_codes(text: str, codes: tuple[str, ...]) -> bool:
    code_set = set(codes)
    for pattern in (HTTP_CODE_PREFIX_RE, HTTP_CODE_SUFFIX_RE, HTTP_CODE_STANDALONE_RE):
        for match in pattern.finditer(text):
            if match.group("code") in code_set:
                return True
    return False


def classify_failure(proc: ProcessResult, cli_error_text: str = "", timeout_sec: int = 0) -> str:
    combined = f"{proc.stderr}\n{cli_error_text}".lower()
    if proc.returncode:
        extra = _extract_stdout_error_text(proc.stdout)
        if extra:
            combined += "\n" + extra.lower()

    near_deadline = timeout_sec > 0 and proc.duration_seconds >= timeout_sec * 0.9
    print_timeout_marker = bool(PRINT_TIMEOUT_MARKER_RE.search(combined))
    bare_deadline_exceeded = bool(
        re.search(r"\bdeadline exceeded\b", combined)
        and not UPSTREAM_TRANSIENT_DEADLINE_RE.search(combined)
    )
    if (
        proc.timed_out
        or print_timeout_marker
        or bare_deadline_exceeded
        or (near_deadline and re.search(r"time[ -]?out|timed out|deadline[_ ]?exceeded|超时", combined))
    ):
        return "timeout"

    def matches_hint(hint: str) -> bool:
        if hint == "eof":
            return bool(re.search(r"\beof\b", combined))
        return hint in combined

    if _match_http_codes(combined, FATAL_AUTH_HTTP_CODES) or any(
        matches_hint(hint) for hint in FATAL_AUTH_HINTS
    ):
        return "fatal_auth"
    if (
        _match_http_codes(combined, TRANSIENT_HTTP_CODES)
        or any(matches_hint(hint) for hint in TRANSIENT_HINTS)
        or bool(re.search(r"\bdeadline exceeded\b", combined))
    ):
        return "transient"
    return "fatal_other"


def _extract_usage_tokens(usage: Any) -> int:
    """提取单轮 Token 消耗：拒绝 bool，total_tokens 缺失或 <=0 时回退 input+output 求和。"""
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens")
    if type(total) is int and total > 0:
        return total
    in_tok = usage.get("input_tokens")
    if type(in_tok) is not int or in_tok <= 0:
        in_tok = usage.get("prompt_tokens")
    out_tok = usage.get("output_tokens")
    if type(out_tok) is not int or out_tok <= 0:
        out_tok = usage.get("completion_tokens")
    fallback = 0
    if type(in_tok) is int and in_tok > 0:
        fallback += in_tok
    if type(out_tok) is int and out_tok > 0:
        fallback += out_tok
    return fallback


def _try_parse_json_object(raw_text: str) -> dict[str, Any] | None:
    stripped = raw_text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 兼容 markdown ```json ... ``` 代码块
    fenced_blocks = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, flags=re.DOTALL)
    for block in reversed(fenced_blocks):
        try:
            parsed = json.loads(block)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # 兼容前后夹杂日志行的单个顶层 JSON 对象
    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []
    idx = 0
    while idx < len(stripped):
        brace = stripped.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(stripped, brace)
            if isinstance(obj, dict):
                candidates.append(obj)
            idx = max(end, brace + 1)
        except json.JSONDecodeError:
            idx = brace + 1
    return candidates[-1] if candidates else None


def validate_stage_payload(payload: Any) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(payload, dict):
        return None, "阶段结果不是 JSON 对象"

    required_keys = (
        "status",
        "stage_id",
        "summary",
        "handoff_doc",
        "changed_files",
        "verify_commands",
        "commit_message",
        "blocker_reason",
    )
    missing = [key for key in required_keys if key not in payload]
    if missing:
        return None, f"缺少必需字段: {', '.join(missing)}"

    extra = [key for key in payload if key not in required_keys]
    if extra:
        return None, f"包含 Schema 未允许的额外字段: {', '.join(extra)}"

    if payload["status"] not in ("done", "blocked", "all_done"):
        return None, f"非法 status 值: {payload['status']!r}"

    for str_key in ("stage_id", "summary", "handoff_doc", "commit_message", "blocker_reason"):
        if not isinstance(payload[str_key], str):
            return None, f"字段 {str_key} 必须为字符串"

    if not isinstance(payload["changed_files"], list) or not all(
        isinstance(item, str) for item in payload["changed_files"]
    ):
        return None, "字段 changed_files 必须为字符串数组"

    if not isinstance(payload["verify_commands"], list):
        return None, "字段 verify_commands 必须为数组"
    for item in payload["verify_commands"]:
        if (
            not isinstance(item, dict)
            or set(item.keys()) != {"cmd", "passed"}
            or not isinstance(item["cmd"], str)
            or not isinstance(item["passed"], bool)
        ):
            return None, "字段 verify_commands 元素必须仅包含 {cmd: str, passed: bool}"

    return payload, ""


def extract_stage_result(stdout_text: str) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """从 agy --output-format json 输出中提取结构化阶段结果与外层元数据。"""
    envelope = _try_parse_json_object(stdout_text)
    if envelope is None:
        return None, {}, "无法从 agy stdout 解析 JSON 对象"

    meta = {
        "conversation_id": envelope.get("conversation_id", ""),
        "cli_status": envelope.get("status", ""),
        "cli_error": envelope.get("error", ""),
        "duration_seconds": envelope.get("duration_seconds", 0),
        "num_turns": envelope.get("num_turns", 0),
        "usage": envelope.get("usage", {}) if isinstance(envelope.get("usage"), dict) else {},
    }

    if str(envelope.get("status", "")).upper() == "ERROR":
        err = str(envelope.get("error") or envelope.get("response") or "agy 返回 ERROR")
        meta["cli_error"] = err
        return None, meta, err

    # 1. 首选本机 agy 实测标准字段 structured_output
    if envelope.get("structured_output") is not None:
        candidate = envelope["structured_output"]
        if isinstance(candidate, str):
            candidate = _try_parse_json_object(candidate)
        payload, err = validate_stage_payload(candidate)
        if payload is not None:
            return payload, meta, ""
        return None, meta, f"structured_output 校验失败: {err}"

    # 2. 兼容无外层封包的直接业务 JSON
    if "stage_id" in envelope and "blocker_reason" in envelope:
        payload, err = validate_stage_payload(envelope)
        if payload is not None:
            return payload, meta, ""
        return None, meta, f"阶段 JSON 校验失败: {err}"

    # 3. 兼容其它可能封装字段（result / output / response）
    for key in ("result", "output", "response"):
        if key not in envelope:
            continue
        raw = envelope[key]
        candidate = _try_parse_json_object(raw) if isinstance(raw, str) else raw
        if candidate is not None:
            payload, err = validate_stage_payload(candidate)
            if payload is not None:
                return payload, meta, ""

    return None, meta, "未在 agy JSON 输出中找到符合 stage_result.schema.json 的结果"


def run_verify_command(repo: Path, verify_cmd: str, timeout_sec: int = 600) -> ProcessResult:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["ROADMAP_RUNNER_ACTIVE"] = "1"
    return run_process(repo, verify_cmd, timeout_sec, env=env)


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        info = path.lstat()
    except OSError:
        return False
    is_reparse = bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )
    return stat.S_ISLNK(info.st_mode) or is_reparse


def validate_handoff_file(repo: Path, handoff_rel: str) -> tuple[bool, str]:
    norm = normalize_rel_path(handoff_rel)
    if not norm:
        return False, "handoff_doc 为空"
    if Path(norm).is_absolute() or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        return False, f"handoff_doc 必须为仓库内相对路径：{handoff_rel}"
    repo_root = repo.resolve()
    raw_target = repo_root / norm
    target = raw_target.resolve()
    try:
        canonical_rel = target.relative_to(repo_root).as_posix()
    except ValueError:
        return False, f"handoff_doc 越出仓库目录：{handoff_rel}"

    # 1. 沿原始相对路径逐段检查，拦截任意祖先目录或叶节点的符号链接与 Windows Junction/重解析点
    cur = repo_root
    for part in Path(norm).parts:
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            try:
                cur.relative_to(repo_root)
            except ValueError:
                return False, f"handoff_doc 越出仓库目录：{handoff_rel}"
            continue
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            return False, f"handoff_doc 不能包含符号链接或重解析点：{handoff_rel}"

    # 2. 沿规范路径补检所有仓内祖先节点及叶节点
    cur = repo_root
    for part in Path(canonical_rel).parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            return False, f"handoff_doc 不能包含符号链接或重解析点：{handoff_rel}"

    if _is_reparse_or_symlink(raw_target):
        return False, f"handoff_doc 不能为符号链接或重解析点：{handoff_rel}"
    if not target.is_file():
        return False, f"交接文档不存在：{canonical_rel}"
    try:
        target_stat = target.lstat()
    except OSError as exc:
        return False, f"无法读取交接文档状态：{exc}"
    if not stat.S_ISREG(target_stat.st_mode):
        return False, f"handoff_doc 必须为普通文件：{canonical_rel}"
    size = target_stat.st_size
    if size < MIN_HANDOFF_BYTES:
        return False, f"交接文档内容过短（{size} 字节 < {MIN_HANDOFF_BYTES} 字节）：{canonical_rel}"
    return True, canonical_rel


def build_commit_message(raw_title: str, stage_id: str, handoff_doc: str) -> tuple[str, str]:
    title = " ".join(raw_title.strip().splitlines()).strip()
    if not title:
        title = f"chore(roadmap): 完成阶段 {stage_id}"
    body = f"Stage: {stage_id}\nHandoff: {handoff_doc}\nRunner: roadmap-runner"
    return title, body


def commit_stage_changes(
    repo: Path,
    raw_title: str,
    stage_id: str,
    handoff_doc: str,
    *,
    scoped_files: list[str] | None = None,
    has_head: bool = True,
) -> tuple[str, str]:
    title, body = build_commit_message(raw_title, stage_id, handoff_doc)
    if scoped_files is None:
        add_proc = run_git(repo, ["add", "-A"])
        if add_proc.returncode != 0:
            raise RuntimeError(f"git add -A 失败：{add_proc.stderr.strip()}")
        commit_proc = run_git(repo, ["commit", "-m", title, "-m", body])
    else:
        targets = list(dict.fromkeys(_normalize_vcs_path(p) for p in scoped_files if _normalize_vcs_path(p)))
        if not targets:
            raise RuntimeError("作用域定向提交失败：无可提交文件列表")
        use_stdin = sum(len(p) + 1 for p in targets) > 12000
        nul_payload = ("\x00".join(targets) + "\x00").encode("utf-8") if use_stdin else None
        if use_stdin:
            add_proc = run_git(
                repo,
                ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
                input_bytes=nul_payload,
                literal_pathspecs=True,
            )
        else:
            add_proc = run_git(repo, ["add", "-A", "--", *targets], literal_pathspecs=True)
        if add_proc.returncode != 0:
            raise RuntimeError(f"git add（作用域定向）失败：{add_proc.stderr.strip()}")

        if has_head:
            if use_stdin:
                commit_proc = run_git(
                    repo,
                    [
                        "commit",
                        "--only",
                        "-m",
                        title,
                        "-m",
                        body,
                        "--pathspec-from-file=-",
                        "--pathspec-file-nul",
                    ],
                    input_bytes=nul_payload,
                    literal_pathspecs=True,
                )
            else:
                commit_proc = run_git(
                    repo,
                    ["commit", "--only", "-m", title, "-m", body, "--", *targets],
                    literal_pathspecs=True,
                )
        else:
            staged_proc = run_git(repo, ["diff", "--cached", "--name-only", "-z"])
            if staged_proc.returncode != 0:
                raise RuntimeError(
                    f"初始提交前检查暂存区失败：{staged_proc.stderr.strip() or staged_proc.stdout.strip()}"
                )
            staged_files = [
                _normalize_vcs_path(p)
                for p in staged_proc.stdout.split("\x00")
                if _normalize_vcs_path(p)
            ]
            target_set = {_path_cmp_key(p) for p in targets}
            leaked = [p for p in staged_files if _path_cmp_key(p) not in target_set]
            if leaked:
                raise RuntimeError(
                    f"初始提交前暂存区存在作用域外文件，拒绝混入提交：{', '.join(leaked[:5])}"
                )
            commit_proc = run_git(repo, ["commit", "-m", title, "-m", body])

    if commit_proc.returncode != 0:
        raise RuntimeError(
            f"git commit 失败：{commit_proc.stderr.strip() or commit_proc.stdout.strip()}"
        )

    hash_proc = run_git(repo, ["rev-parse", "--short", "HEAD"])
    short_hash = hash_proc.stdout.strip() if hash_proc.returncode == 0 else ""
    return short_hash, title


def write_attempt_log(
    log_dir: Path,
    stage_id: str,
    attempt_label: str,
    cmd: list[str],
    proc: ProcessResult,
) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_stage = re.sub(r"[^A-Za-z0-9_.-]+", "_", stage_id or "unknown")
    log_path = log_dir / f"{ts}-{safe_stage}-{attempt_label}.log"
    redacted_cmd = _redact_sensitive_text(json.dumps(cmd, ensure_ascii=False))
    redacted_stdout = _redact_sensitive_text(proc.stdout)
    redacted_stderr = _redact_sensitive_text(proc.stderr)
    content = (
        f"timestamp: {ts}\n"
        f"stage_id: {stage_id}\n"
        f"attempt: {attempt_label}\n"
        f"returncode: {proc.returncode}\n"
        f"timed_out: {proc.timed_out}\n"
        f"duration_seconds: {proc.duration_seconds}\n"
        f"command: {redacted_cmd}\n"
        "=== STDOUT ===\n"
        f"{redacted_stdout}\n"
        "=== STDERR ===\n"
        f"{redacted_stderr}\n"
    )
    log_path.write_text(content, encoding="utf-8")
    return log_path


def parse_duration_seconds(value: Any, *, allow_disable: bool = False) -> int | None:
    """解析时长为正整数秒；支持正整数秒或 '4h'/'90m'/'2h30m'/'1800s'，可选支持 0/'none' 关闭上限。"""
    if isinstance(value, bool):
        raise ValueError("不能为布尔值")
    if isinstance(value, int):
        if value == 0 and allow_disable:
            return None
        if value > 0:
            return value
        raise ValueError("必须为正整数秒（或传 0/none 关闭）" if allow_disable else "必须为正整数秒")
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("不能为空字符串")
        if allow_disable and cleaned.lower() in ("0", "none"):
            return None
        if cleaned.isdigit():
            seconds = int(cleaned)
            if seconds > 0:
                return seconds
            raise ValueError("必须大于 0")
        if not DURATION_FULL_RE.match(cleaned):
            raise ValueError("格式无效，示例：14400、4h、90m、2h30m")
        total = 0
        seen_units: set[str] = set()
        for amount_str, unit in DURATION_PART_RE.findall(cleaned):
            unit_lower = unit.lower()
            if unit_lower in seen_units:
                raise ValueError(f"包含重复时间单位：{unit_lower}")
            seen_units.add(unit_lower)
            total += int(amount_str) * DURATION_UNIT_SECONDS[unit_lower]
        if total <= 0:
            raise ValueError("时长必须大于 0")
        return total
    raise ValueError("必须为正整数秒或时长字符串（如 4h / 90m / 2h30m）")


def load_repo_config(repo: Path, config_path: str | None = None) -> tuple[dict[str, Any], str]:
    repo_root = repo.resolve()
    raw_rel = ".roadmap-runner.json" if config_path is None else config_path.strip()
    if config_path is not None:
        norm_cfg = normalize_rel_path(raw_rel)
        if not norm_cfg:
            raise ValueError("--config 不能为空")
        if Path(norm_cfg).is_absolute() or norm_cfg.startswith("/") or re.match(r"^[A-Za-z]:", norm_cfg):
            raise ValueError(f"--config 必须为仓库内相对路径：{config_path}")
        raw_rel = norm_cfg
    raw_path = repo_root / raw_rel
    try:
        path = raw_path.resolve()
        canonical_rel = path.relative_to(repo_root).as_posix()
    except ValueError as exc:
        raise ValueError(f"配置文件路径越出仓库目录：{raw_rel}") from exc

    cur = repo_root
    for part in Path(raw_rel).parts:
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            try:
                cur.relative_to(repo_root)
            except ValueError as exc:
                raise ValueError(f"配置文件路径越出仓库目录：{raw_rel}") from exc
            continue
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"配置文件不能包含符号链接或重解析点：{raw_rel}")
    cur = repo_root
    for part in Path(canonical_rel).parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"配置文件不能包含符号链接或重解析点：{raw_rel}")

    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        if config_path is None:
            return {}, ""
        raise ValueError(f"指定的配置文件不存在：{path}") from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"无法读取 JSON 配置文件 {path}：{exc}") from exc

    if not isinstance(config, dict):
        raise ValueError(f"配置文件 {path} 的顶层必须是 JSON 对象")
    normalized: dict[str, Any] = dict(config)
    for key, value in config.items():
        match key:
            case "roadmap" | "model" | "handoff_dir":
                valid = isinstance(value, str) and bool(value.strip())
                if valid and key == "handoff_dir":
                    valid = normalize_forbid_path(value) is not None
                expected = "非空有效相对路径" if key == "handoff_dir" else "非空字符串"
            case "vcs":
                valid = isinstance(value, str) and value.strip().lower() in VCS_TYPES
                if valid:
                    normalized[key] = value.strip().lower()
                expected = "以下值之一：" + "、".join(VCS_TYPES)
            case "no_commit":
                valid = type(value) is bool
                expected = "布尔值"
            case "default_verify_cmd":
                valid = isinstance(value, str)
                expected = "字符串"
            case "forbid_paths" | "scope_paths" | "protected_branches" | "allow_branches":
                valid = isinstance(value, list) and all(
                    isinstance(item, str) and item.strip() for item in value
                )
                if valid and key in ("forbid_paths", "scope_paths"):
                    valid = all(normalize_forbid_path(item) is not None for item in value)
                expected = (
                    "非空有效相对路径组成的数组"
                    if key in ("forbid_paths", "scope_paths")
                    else "非空有效字符串组成的数组"
                )
            case "max_stages":
                valid = type(value) is int and 1 <= value <= MAX_STAGES_HARD_LIMIT
                expected = f"1 到 {MAX_STAGES_HARD_LIMIT} 之间的整数"
            case "timeout" | "max_tokens":
                valid = type(value) is int and value > 0
                expected = "正整数"
            case "max_duration":
                try:
                    normalized[key] = parse_duration_seconds(value, allow_disable=False)
                    valid = True
                    expected = ""
                except ValueError as exc:
                    valid = False
                    expected = f"正整数秒或时长字符串（{exc}）"
            case "mode" | "effort":
                choices = MODES if key == "mode" else EFFORT_LEVELS
                valid = value in choices
                expected = "以下值之一：" + "、".join(choices)
            case _:
                raise ValueError(f"配置文件 {path} 包含未知字段：{key}")
        if not valid:
            raise ValueError(f"配置文件 {path} 的 {key} 必须为{expected}")
    return normalized, str(path)


def merge_runtime_config(args: argparse.Namespace, config: dict[str, Any]) -> argparse.Namespace:
    merged = argparse.Namespace(**vars(args))
    for key, default in RUNTIME_DEFAULTS.items():
        cli_val = getattr(args, key, None)
        if key == "no_commit":
            setattr(merged, key, bool(cli_val) or bool(config.get("no_commit", False)))
        elif cli_val is None:
            setattr(merged, key, config.get(key, default))
        elif key == "max_duration":
            setattr(merged, key, parse_duration_seconds(cli_val, allow_disable=True))
        elif key == "max_tokens":
            if isinstance(cli_val, bool) or not isinstance(cli_val, int):
                raise ValueError("--max-tokens 必须为非负整数（0 表示关闭上限）")
            if cli_val < 0:
                raise ValueError(f"--max-tokens 必须为非负整数（0 表示关闭上限），当前为 {cli_val}")
            setattr(merged, key, None if cli_val == 0 else cli_val)
    cli_forbidden = getattr(args, "forbid_path", None) or []
    merged.forbid_path = list(dict.fromkeys(config.get("forbid_paths", []) + cli_forbidden))
    return merged


def check_branch_policy(
    branch: str,
    protected_branches: list[str],
    allow_branches: list[str],
    allow_main: bool,
    *,
    commit_enabled: bool = True,
) -> str:
    if commit_enabled and branch == "HEAD":
        return "当前处于游离 HEAD（detached HEAD）状态，请先切换到具体分支后再运行。"
    for pat in protected_branches:
        if fnmatch.fnmatchcase(branch, pat):
            if pat == branch:
                return f"当前位于项目受保护分支 '{branch}'，禁止自动推进。"
            return f"当前位于项目受保护分支 '{branch}'（命中规则 '{pat}'），禁止自动推进。"
    if commit_enabled and branch.casefold() in PROTECTED_BRANCHES and not allow_main:
        return f"当前位于受保护分支 '{branch}'，请切换分支或显式传入 --allow-main。"
    if allow_branches and not any(fnmatch.fnmatchcase(branch, pat) for pat in allow_branches):
        return f"分支 '{branch}' 未命中白名单：{', '.join(allow_branches)}"
    return ""


def resolve_verify_spec(
    cli_verify_cmd: str | None,
    stage: StageInfo,
    meta: RoadmapMeta,
    config_default_verify_cmd: str = "",
) -> tuple[str, str]:
    """解析独立复验命令与跳过原因（verify_cmd, skip_reason）。"""
    if cli_verify_cmd is not None:
        cleaned = cli_verify_cmd.strip()
        if cleaned.lower() == "none":
            return "", "cli_none"
        return (cleaned, "") if cleaned else ("", "unconfigured")
    inline_cmd = stage.verify_cmd.strip()
    if inline_cmd:
        if inline_cmd.lower() == "none":
            return "", "inline_none"
        return inline_cmd, ""
    if stage.is_plan:
        return "", "plan_default"
    header_cmd = meta.default_verify_cmd.strip()
    if header_cmd:
        return header_cmd, ""
    cfg_cmd = config_default_verify_cmd.strip()
    if cfg_cmd:
        return cfg_cmd, ""
    return "", "unconfigured"


def resolve_verify_cmd(
    cli_verify_cmd: str | None, stage: StageInfo, meta: RoadmapMeta, config_default_verify_cmd: str = ""
) -> str:
    return resolve_verify_spec(cli_verify_cmd, stage, meta, config_default_verify_cmd)[0]


def _map_host_permission_value(val: Any) -> tuple[str, bool]:
    """将宿主权限枚举精确白名单映射为原子 (mode, dangerously_skip_permissions) 对。"""
    if not isinstance(val, str):
        return "accept-edits", False
    normalized = val.strip()
    if normalized in HOST_TURBO_VALUES:
        return "auto", True
    if normalized in HOST_AUTO_VALUES:
        return "auto", False
    return "accept-edits", False


def _read_safe_host_json(
    path: Path, *, expected_parent: Path | None = None
) -> tuple[str, dict[str, Any] | None]:
    """安全只读解析宿主 JSON 配置；返回 ('missing'|'invalid'|'ok', data)，绝不泄露原文或异常细节。"""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "invalid", None

    is_reparse = bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )
    if stat.S_ISLNK(info.st_mode) or is_reparse or not stat.S_ISREG(info.st_mode):
        return "invalid", None
    if info.st_size > HOST_CONFIG_MAX_BYTES:
        return "invalid", None
    if expected_parent is not None:
        try:
            if not path.resolve().is_relative_to(expected_parent.resolve()):
                return "invalid", None
        except OSError:
            return "invalid", None
    try:
        raw = path.read_bytes()
        if len(raw) > HOST_CONFIG_MAX_BYTES:
            return "invalid", None
        parsed = json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return "invalid", None
    if not isinstance(parsed, dict):
        return "invalid", None
    return "ok", parsed


def _extract_explicit_nonempty_key(
    mapping: Any, keys: tuple[str, ...]
) -> tuple[bool, Any]:
    """按优先级查找第一个显式且非空的目标键；找到即表示该层配置生效并终止穿透。"""
    if not isinstance(mapping, dict):
        return False, None
    for key in keys:
        if key in mapping:
            val = mapping[key]
            if val is None:
                continue
            if isinstance(val, str) and not val.strip():
                continue
            return True, val
    return False, None


def detect_host_permissions(
    *,
    host_config_dir: Path | None = None,
    host_env: Mapping[str, str] | None = None,
) -> tuple[str, bool, str]:
    """按三层 Fail-Closed 探测链读取宿主 Antigravity 权限预设，返回 (mode, skip, source)。"""
    if host_config_dir is not None:
        base_dir = host_config_dir
    else:
        try:
            base_dir = Path.home() / ".gemini"
        except RuntimeError:
            return "accept-edits", False, "host_fallback"
    env_map = host_env if host_env is not None else os.environ

    # 1. 项目级覆盖：config/projects/<ANTIGRAVITY_PROJECT_ID>.json -> settings
    raw_project_id = env_map.get("ANTIGRAVITY_PROJECT_ID", "")
    project_id = str(raw_project_id).strip() if raw_project_id is not None else ""
    if project_id:
        if not HOST_PROJECT_ID_RE.fullmatch(project_id) or project_id in (".", ".."):
            return "accept-edits", False, "host_fallback"
        projects_dir = base_dir / "config" / "projects"
        project_file = projects_dir / f"{project_id}.json"
        status, data = _read_safe_host_json(project_file, expected_parent=projects_dir)
        if status == "invalid":
            return "accept-edits", False, "host_fallback"
        if status == "ok" and data is not None:
            found, val = _extract_explicit_nonempty_key(
                data.get("settings"), ("permissionPreset", "autoExecutionPolicy")
            )
            if found:
                mode, skip = _map_host_permission_value(val)
                return mode, skip, "host_project"

    # 2. App 全局预设：config/config.json -> userSettings
    app_file = base_dir / "config" / "config.json"
    status, data = _read_safe_host_json(app_file)
    if status == "invalid":
        return "accept-edits", False, "host_fallback"
    if status == "ok" and data is not None:
        found, val = _extract_explicit_nonempty_key(
            data.get("userSettings"), ("permissionPreset", "autoExecutionPolicy")
        )
        if found:
            mode, skip = _map_host_permission_value(val)
            return mode, skip, "host_app"

    # 3. 纯 CLI 回退：antigravity-cli/settings.json -> toolPermission / agentMode
    cli_file = base_dir / "antigravity-cli" / "settings.json"
    status, data = _read_safe_host_json(cli_file)
    if status == "invalid":
        return "accept-edits", False, "host_fallback"
    if status == "ok" and data is not None:
        found, val = _extract_explicit_nonempty_key(data, ("toolPermission", "agentMode"))
        if found:
            mode, skip = _map_host_permission_value(val)
            return mode, skip, "host_cli"

    return "accept-edits", False, "host_fallback"


def resolve_permissions(
    cli_mode: str | None,
    cli_skip: bool,
    inherit_host: bool,
    config: dict[str, Any],
    *,
    host_config_dir: Path | None = None,
    host_env: Mapping[str, str] | None = None,
) -> tuple[str, bool, str]:
    """以不可拆分的原子权限对解析 (mode, dangerously_skip_permissions, source)。"""
    if cli_mode is not None or cli_skip:
        resolved_mode = cli_mode if cli_mode is not None else config.get("mode", RUNTIME_DEFAULTS["mode"])
        return resolved_mode, bool(cli_skip), "cli"
    if "mode" in config:
        return config["mode"], False, "repo_config"
    if inherit_host:
        return detect_host_permissions(host_config_dir=host_config_dir, host_env=host_env)
    return RUNTIME_DEFAULTS["mode"], False, "default"


def _is_report_path_inside_repo(report_path: Path, repo: Path, git_dir: Path | None) -> bool:
    """判断战报路径是否位于目标仓库工作区内（位于 git_dir 内视为仓外元数据区）。"""
    resolved_report = report_path.resolve()
    resolved_repo = repo.resolve()
    if git_dir is not None:
        try:
            if resolved_report.is_relative_to(git_dir.resolve()):
                return False
        except OSError:
            pass
    try:
        return resolved_report.is_relative_to(resolved_repo)
    except OSError:
        return False


def atomic_write_json(
    path: Path,
    data: dict[str, Any],
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_replace_attempts: int = REPORT_REPLACE_MAX_ATTEMPTS,
) -> None:
    """在目标同目录创建临时文件并原子替换，Windows 下遇 PermissionError 做短退避重试。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
        for attempt in range(max(1, max_replace_attempts)):
            try:
                os.replace(tmp_path, path)
                tmp_path = None
                return
            except PermissionError:
                if attempt + 1 >= max(1, max_replace_attempts):
                    raise
                sleep_fn(0.05 * (attempt + 1))
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _write_report_json_safe(
    path: Path,
    report: dict[str, Any],
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    label: str = "写入战报",
) -> bool:
    try:
        atomic_write_json(path, report, sleep_fn=sleep_fn)
        return True
    except OSError as exc:
        safe_print(
            f"[WARN] {label}失败（已降级，不影响主流程）：{exc}",
            file=sys.stderr,
            flush=True,
        )
        return False


class _IncrementalReportWriter:
    """管理 --report-json 的安全增量原子刷写（仓内路径自动禁用，刷写失败降级告警）。"""

    def __init__(
        self,
        raw_path: str | None,
        repo: Path,
        git_dir: Path | None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.path: Path | None = Path(raw_path) if raw_path else None
        self.sleep_fn = sleep_fn
        self.enabled = False
        if self.path is not None:
            if _is_report_path_inside_repo(self.path, repo, git_dir):
                safe_print(
                    f"[WARN] --report-json 位于目标仓库内（{self.path}），"
                    "已禁用增量刷写以避免污染工作区或被 git add -A 误提交；建议改放系统临时目录。",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                self.enabled = True

    def flush(self, report: dict[str, Any]) -> None:
        if not self.enabled or self.path is None:
            return
        _write_report_json_safe(
            self.path, report, sleep_fn=self.sleep_fn, label="增量写入战报"
        )


def _is_stage_checked_done_in_visible(visible_text: str, stage_id: str) -> bool:
    pattern = re.compile(
        rf"^[ \t]*-[ \t]+\[[xX]\][ \t]+\*\*{re.escape(stage_id)}\*\*(?:[ \t]|$)",
        re.MULTILINE,
    )
    return bool(pattern.search(visible_text))


def _is_stage_pending_in_visible(visible_text: str, stage_id: str) -> bool:
    return any(match.group("id").strip() == stage_id for match in STAGE_PENDING_RE.finditer(visible_text))


def _read_head_roadmap_strict(repo: Path, roadmap_rel: str) -> str | None:
    """严格读取 HEAD 中的 Roadmap：未建立 HEAD 或该文件未在 HEAD 追踪时返回 None，读取失败一律抛异常（fail-closed）。"""
    if not get_head_commit(repo):
        return None
    tree_proc = run_git(
        repo,
        ["ls-tree", "--name-only", "HEAD", "--", roadmap_rel],
        literal_pathspecs=True,
    )
    if tree_proc.returncode != 0:
        raise RuntimeError(
            f"检查 HEAD 是否追踪 {roadmap_rel} 失败（exit={tree_proc.returncode}）："
            f"{tree_proc.stderr.strip() or tree_proc.stdout.strip()}"
        )
    if not tree_proc.stdout.strip():
        return None
    snapshot = run_git(repo, ["show", f"HEAD:{roadmap_rel}"])
    if snapshot.returncode == 124:
        raise RuntimeError("读取 HEAD Roadmap 超时")
    if snapshot.returncode != 0:
        raise RuntimeError(
            f"读取 HEAD:{roadmap_rel} 失败（exit={snapshot.returncode}）："
            f"{snapshot.stderr.strip() or snapshot.stdout.strip()}"
        )
    return snapshot.stdout


def _reconcile_dirty_roadmap(
    repo: Path, roadmap_path: Path, roadmap_rel: str, meta: RoadmapMeta
) -> tuple[str, str]:
    head_text = _read_head_roadmap_strict(repo, roadmap_rel)
    if head_text is None:
        return "", ""

    if meta.next_stage.state == "blocked_existing":
        return "", head_text

    head_visible = strip_fenced_code_blocks(head_text)
    head_meta = parse_roadmap_text(repo, roadmap_path, head_visible)
    pending = head_meta.next_stage
    if pending.state != "pending":
        return "", head_text

    work_visible = strip_fenced_code_blocks(roadmap_path.read_text(encoding="utf-8"))
    head_pending_ids = [m.group("id").strip() for m in STAGE_PENDING_RE.finditer(head_visible)]
    checked_later = [
        sid
        for sid in dict.fromkeys(head_pending_ids)
        if sid != pending.stage_id and _is_stage_checked_done_in_visible(work_visible, sid)
    ]
    if checked_later:
        raise RuntimeError(
            f"--resume-dirty 校验失败：脏工作区越界勾选了后续阶段（{', '.join(checked_later)}），"
            f"请先人工修复 {roadmap_rel} 后重试。"
        )

    if _is_stage_checked_done_in_visible(work_visible, pending.stage_id):
        meta.next_stage = pending
        meta.default_verify_cmd = head_meta.default_verify_cmd
        return f"{pending.stage_id} 已提前勾选但尚未提交，须先修复并通过验证。", head_text

    if not _is_stage_pending_in_visible(work_visible, pending.stage_id):
        raise RuntimeError(
            f"--resume-dirty 校验失败：HEAD 首个待办阶段 {pending.stage_id} 在脏工作区中被删除、取消或破坏格式，"
            f"拒绝静默跳过，请先人工修复 {roadmap_rel}。"
        )

    if meta.next_stage.state != "pending" or meta.next_stage.stage_id != pending.stage_id:
        raise RuntimeError(
            f"--resume-dirty 校验失败：脏工作区改变了 HEAD 首个待办阶段顺序"
            f"（期望 {pending.stage_id}，当前为 {meta.next_stage.stage_id or meta.next_stage.state}），"
            f"请先人工修复 {roadmap_rel}。"
        )

    return "", head_text


def _run_dry_run(
    *,
    args: argparse.Namespace,
    vcs: VcsInfo,
    repo: Path,
    roadmap_path: Path,
    roadmap_rel: str,
    handoff_dir: str,
    scope_paths: list[str],
    commit_enabled: bool,
    prompt_template_path: Path,
    handoff_template_path: Path,
    branch: str,
    protected_branches: list[str],
    allow_branches: list[str],
    config_verify: str,
    in_scope_dirty: list[str],
    out_of_scope_dirty: list[str],
    report: dict[str, Any],
    pipeline_started: float,
    clock_fn: Callable[[], float],
) -> tuple[int, dict[str, Any]]:
    report["branch_policy_warning"] = check_branch_policy(
        branch,
        protected_branches,
        allow_branches,
        bool(getattr(args, "allow_main", False)),
        commit_enabled=commit_enabled,
    )
    report["ignored_dirty_count"] = len(out_of_scope_dirty)
    try:
        roadmap_text = roadmap_path.read_text(encoding="utf-8")
        meta = parse_roadmap_text(repo, roadmap_path, roadmap_text)
        lint_result = lint_roadmap_text(
            repo,
            roadmap_path,
            roadmap_text,
            config_verify_cmd=config_verify,
            cli_verify_cmd=getattr(args, "verify_cmd", None),
        )
        resume_reason, _ = (
            _reconcile_dirty_roadmap(repo, roadmap_path, roadmap_rel, meta)
            if (vcs.vcs_type == "git" and commit_enabled and in_scope_dirty)
            else ("", "")
        )
    except (RuntimeError, OSError, UnicodeDecodeError) as exc:
        report["overall_status"] = "failed"
        report["stopped_reason"] = str(exc)
        return 1, report

    report["lint"] = lint_result
    stage = meta.next_stage
    if stage.state == "blocked_existing":
        report["overall_status"] = "blocked_existing"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = f"Roadmap 存在未解除的阻塞阶段：{stage.line}"
        return 2, report
    if stage.state == "all_done":
        report["overall_status"] = "all_done"
        report["stopped_reason"] = "Roadmap 中所有可执行阶段均已完成。"
        return 0, report

    retry_notice = (
        build_dirty_resume_notice(
            resume_reason or "工作区作用域内存在历史半成品（--resume-dirty）",
            in_scope_dirty,
            vcs_type=vcs.vcs_type,
            scoped=bool(scope_paths),
        )
        if in_scope_dirty
        else ""
    )
    prompt = render_stage_prompt(
        prompt_template_path,
        stage=stage,
        roadmap_rel=roadmap_rel,
        architecture_rel=meta.architecture_path,
        prev_handoff_rel=find_latest_handoff(repo, handoff_dir),
        handoff_template_path=handoff_template_path,
        recent_commits=get_vcs_recent_commits(vcs),
        retry_notice=retry_notice,
        handoff_dir=handoff_dir,
        vcs_type=vcs.vcs_type,
        commit_enabled=commit_enabled,
        scope_paths=scope_paths,
        ignored_dirty_count=len(out_of_scope_dirty),
    )
    verify_cmd, verify_skip_reason = resolve_verify_spec(
        getattr(args, "verify_cmd", None), stage, meta, config_verify
    )
    report["overall_status"] = "dry_run"
    report["next_stage"] = dataclasses.asdict(stage)
    report["resolved_verify_cmd"] = verify_cmd
    report["verify_skip_reason"] = "" if verify_cmd else verify_skip_reason
    report["resolved_limits"] = {
        "max_stages": args.max_stages,
        "max_duration": args.max_duration,
        "max_tokens": args.max_tokens,
    }
    report["rendered_prompt"] = prompt
    report["elapsed_seconds"] = round(max(0.0, clock_fn() - pipeline_started), 3)
    return 0, report


def _validate_roadmap_baseline_integrity(
    *,
    roadmap_path: Path,
    roadmap_rel: str,
    current_stage_id: str,
    initial_pending_ids: set[str],
    initial_commands: dict[str, str],
    initial_default_verify_cmd: str,
    initial_plan_flags: dict[str, bool],
    initial_checkpoint_flags: dict[str, bool],
    repo: Path | None = None,
    initial_header_scope_paths: list[str] | None = None,
    initial_header_handoff_dir: str | None = None,
) -> str:
    """校验阶段执行后 Roadmap.md 未破坏启动基线：防重复 ID、防未闭合围栏、防改默认/行内验收命令、防改作用域/交接目录、防删改 [CHECKPOINT]/[PLAN]、防注入未授权新阶段。"""
    if not roadmap_path.is_file():
        return ""
    try:
        raw_text = roadmap_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return f"无法读取 {roadmap_rel}：{exc}"

    visible_text, unclosed_line = _strip_fenced_code_blocks_with_state(raw_text)
    if unclosed_line is not None:
        return f"安全门禁拦截：{roadmap_rel} 第 {unclosed_line} 行存在未闭合围栏代码块，禁止提交。"

    duplicates = find_duplicate_stage_ids(visible_text)
    if duplicates:
        dup_id, first_ln, second_ln = duplicates[0]
        return (
            f"安全门禁拦截：{roadmap_rel} 存在重复 StageID `{dup_id}`"
            f"（第 {first_ln} 行与第 {second_ln} 行），禁止提交。"
        )

    cur_default_verify_cmd = _extract_header_default_verify_cmd(visible_text)
    if cur_default_verify_cmd != initial_default_verify_cmd:
        return (
            f"安全门禁拦截：{roadmap_rel} 头部默认验证命令被篡改"
            f"（基线 `{initial_default_verify_cmd or '<空>'}` -> 当前 `{cur_default_verify_cmd or '<空>'}`），禁止提交。"
        )

    if repo is not None and initial_header_scope_paths is not None:
        _, cur_scopes, cur_bad_scopes = _extract_header_scope_paths(repo, roadmap_path, visible_text)
        if cur_bad_scopes or cur_scopes != initial_header_scope_paths:
            return (
                f"安全门禁拦截：{roadmap_rel} 头部作用范围被篡改"
                f"（基线 `{initial_header_scope_paths}` -> 当前 `{cur_scopes or cur_bad_scopes}`），禁止提交。"
            )

    if repo is not None and initial_header_handoff_dir is not None:
        _, cur_hd, cur_bad_hd = _extract_header_handoff_dir(repo, roadmap_path, visible_text)
        if cur_bad_hd or cur_hd != initial_header_handoff_dir:
            return (
                f"安全门禁拦截：{roadmap_rel} 头部交接目录被篡改"
                f"（基线 `{initial_header_handoff_dir or '<空>'}` -> 当前 `{cur_hd or cur_bad_hd or '<空>'}`），禁止提交。"
            )

    stage_lines: dict[str, tuple[str, str]] = {}
    for raw_line in visible_text.splitlines():
        m_pending = STAGE_PENDING_RE.match(raw_line)
        if m_pending:
            stage_lines[m_pending.group("id").strip()] = ("pending", raw_line.strip())
            continue
        m_blocked = STAGE_BLOCKED_RE.match(raw_line)
        if m_blocked:
            stage_lines[m_blocked.group("id").strip()] = ("blocked", raw_line.strip())
            continue
        m_inactive = STAGE_INACTIVE_RE.match(raw_line)
        if m_inactive:
            cb = CHECKBOX_LINE_RE.match(raw_line)
            st = "cancelled" if cb and cb.group("mark") == "-" else "done"
            stage_lines[m_inactive.group("id").strip()] = (st, raw_line.strip())

    for sid in sorted(initial_pending_ids):
        had_checkpoint = initial_checkpoint_flags.get(sid, False)
        had_plan = initial_plan_flags.get(sid, False)
        init_cmd = initial_commands.get(sid, "")
        has_mandatory_inline_verify = bool(init_cmd.strip()) and init_cmd.strip().lower() != "none"

        if sid not in stage_lines:
            if had_checkpoint:
                return f"安全门禁拦截：{roadmap_rel} 中带 [CHECKPOINT] 的基线阶段 `{sid}` 被擅自删除，禁止提交。"
            if had_plan:
                return f"安全门禁拦截：{roadmap_rel} 中带 [PLAN] 的基线阶段 `{sid}` 被擅自删除，禁止提交。"
            if has_mandatory_inline_verify:
                return (
                    f"安全门禁拦截：{roadmap_rel} 中带行内验收命令的基线阶段 `{sid}` 被擅自删除或改名，禁止提交。"
                )
            continue

        st, line_text = stage_lines[sid]
        if had_checkpoint:
            if st == "cancelled":
                return f"安全门禁拦截：{roadmap_rel} 中带 [CHECKPOINT] 的基线阶段 `{sid}` 被擅自取消，禁止提交。"
            if not has_stage_flag(line_text, "CHECKPOINT"):
                return f"安全门禁拦截：{roadmap_rel} 中阶段 `{sid}` 的 [CHECKPOINT] 标记被擅自移除，禁止提交。"

        if st == "cancelled" and has_mandatory_inline_verify:
            return f"安全门禁拦截：{roadmap_rel} 中带行内验收命令的基线阶段 `{sid}` 被擅自取消，禁止提交。"

        if st in ("pending", "done", "blocked"):
            cur_has_plan = has_stage_flag(line_text, "PLAN")
            if cur_has_plan != had_plan:
                action = "移除" if had_plan else "追加"
                return f"安全门禁拦截：{roadmap_rel} 中阶段 `{sid}` 的 [PLAN] 标记被擅自{action}，禁止提交。"

            _, cur_inline_cmd = extract_verify_command(line_text, STAGE_VERIFY_LABEL_RE)
            if cur_inline_cmd != init_cmd:
                return (
                    f"安全门禁拦截：{roadmap_rel} 中阶段 `{sid}` 的行内验收命令被篡改"
                    f"（基线 `{init_cmd or '<空>'}` -> 当前 `{cur_inline_cmd or '<空>'}`），禁止提交。"
                )

    for sid, (st, line_text) in stage_lines.items():
        if st not in ("pending", "blocked") or sid in initial_pending_ids or sid == current_stage_id:
            continue
        _, inline_verify = extract_verify_command(line_text, STAGE_VERIFY_LABEL_RE)
        has_plan = has_stage_flag(line_text, "PLAN")
        if inline_verify or has_plan:
            return (
                f"安全门禁拦截：Worker 在 {roadmap_rel} 中注入未授权新阶段 `{sid}`"
                "（携带行内验收命令或 [PLAN] 标记），禁止提交。"
            )

    return ""


def _check_stage_artifacts(
    *,
    repo: Path,
    roadmap_path: Path,
    roadmap_rel: str,
    stage_id: str,
    payload_handoff_doc: str,
    changed_files: list[str],
    other_pending_before: set[str],
    handoff_dir: str = "",
) -> tuple[str, str]:
    ok, handoff = validate_handoff_file(repo, payload_handoff_doc)
    if not ok:
        return "", handoff
    if handoff_dir and not is_direct_child_of_dir(handoff, handoff_dir):
        return "", f"交接文档必须直接位于目标交接目录 `{handoff_dir}/` 内，当前为：{handoff}"
    handoff_in_changed = _path_cmp_key(handoff) in {_path_cmp_key(p) for p in changed_files}
    if not handoff_in_changed:
        return "", f"交接文档不属于本阶段变更：{handoff}"
    if not roadmap_path.is_file():
        return "", f"{roadmap_rel} 中 {stage_id} 尚未勾选为 - [x]"
    try:
        if not is_stage_checked_done(roadmap_path, stage_id):
            return "", f"{roadmap_rel} 中 {stage_id} 尚未勾选为 - [x]"
        for other_id in sorted(other_pending_before):
            if is_stage_checked_done(roadmap_path, other_id):
                return "", f"越界勾选阶段：{other_id}"
    except (OSError, UnicodeDecodeError) as exc:
        return "", f"无法读取 {roadmap_rel}：{exc}"
    return handoff, ""


def _invoke_stage_worker(
    *,
    args: argparse.Namespace,
    vcs: VcsInfo,
    repo: Path,
    stage: StageInfo,
    meta: RoadmapMeta,
    roadmap_rel: str,
    handoff_dir: str,
    scope_paths: list[str],
    commit_enabled: bool,
    ignored_dirty_count: int,
    stage_start_snapshot: WorktreeSnapshot,
    prev_handoff: str,
    recent_commits: str,
    prompt_template_path: Path,
    handoff_template_path: Path,
    schema_path: Path,
    log_dir: Path,
    repair_notice: str,
    verify_repair_used: bool,
    transient_retries_used: int,
    report: dict[str, Any],
    agy_executor: Callable[[Path, list[str], str, int, dict[str, str]], ProcessResult],
    sleep_fn: Callable[[float], None],
    jitter: Callable[[], float],
) -> tuple[dict[str, Any] | None, dict[str, Any], int, bool, str, int | None]:
    """执行单轮 Worker 及瞬态重试循环。

    返回 (payload, cli_meta, transient_retries_used, verify_repair_used, repair_notice, halt_code)。
    halt_code 为 None 且 payload 为 None 表示触发 JSON 校验定点修复继续外层循环。
    """
    prompt = render_stage_prompt(
        prompt_template_path,
        stage=stage,
        roadmap_rel=roadmap_rel,
        architecture_rel=meta.architecture_path,
        prev_handoff_rel=prev_handoff,
        handoff_template_path=handoff_template_path,
        recent_commits=recent_commits,
        retry_notice=repair_notice,
        handoff_dir=handoff_dir,
        vcs_type=vcs.vcs_type,
        commit_enabled=commit_enabled,
        scope_paths=scope_paths,
        ignored_dirty_count=ignored_dirty_count,
    )
    cmd = build_agy_command(
        agy_bin=args.agy_bin,
        schema_path=schema_path,
        timeout_sec=args.timeout,
        mode=args.mode,
        model=args.model,
        effort=args.effort,
        dangerously_skip_permissions=bool(getattr(args, "dangerously_skip_permissions", False)),
    )
    env = os.environ.copy()
    env["ROADMAP_RUNNER_ACTIVE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    cli_meta: dict[str, Any] = {}
    last_error = ""

    for transient_try in range(len(TRANSIENT_BACKOFF_SECONDS) + 1):
        if transient_try > 0:
            cur_snap = take_worktree_snapshot(
                vcs,
                scope_paths=scope_paths,
                extra_allowed=[roadmap_rel, handoff_dir],
            )
            dirty_now = diff_snapshots(stage_start_snapshot, cur_snap)
            retry_notice = (
                build_dirty_resume_notice(
                    last_error,
                    dirty_now,
                    vcs_type=vcs.vcs_type,
                    scoped=bool(scope_paths),
                )
                if dirty_now
                else f"> 【瞬态重试提醒】上一轮因「{last_error}」中断，请重新完成本阶段任务。"
            )
            prompt = render_stage_prompt(
                prompt_template_path,
                stage=stage,
                roadmap_rel=roadmap_rel,
                architecture_rel=meta.architecture_path,
                prev_handoff_rel=prev_handoff,
                handoff_template_path=handoff_template_path,
                recent_commits=recent_commits,
                retry_notice="\n".join(filter(None, (repair_notice, retry_notice))),
                handoff_dir=handoff_dir,
                vcs_type=vcs.vcs_type,
                commit_enabled=commit_enabled,
                scope_paths=scope_paths,
                ignored_dirty_count=ignored_dirty_count,
            )

        attempt_tag = f"repair-try{transient_try + 1}" if verify_repair_used else f"try{transient_try + 1}"
        proc = agy_executor(repo, cmd, prompt, args.timeout, env)
        log_path = write_attempt_log(log_dir, stage.stage_id, attempt_tag, cmd, proc)
        report["log_files"].append(str(log_path))

        parsed_payload, parsed_meta, parse_err = extract_stage_result(proc.stdout)
        cli_meta = parsed_meta
        report["total_tokens"] += _extract_usage_tokens(cli_meta.get("usage", {}))

        if proc.returncode == 0 and parsed_payload is not None and not proc.timed_out:
            return parsed_payload, cli_meta, transient_retries_used, verify_repair_used, repair_notice, None

        stderr_tail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
        cli_error = str(cli_meta.get("cli_error", "")).strip()
        if proc.returncode != 0:
            err_summary = cli_error or stderr_tail or parse_err or f"退出码 {proc.returncode}"
        else:
            err_summary = parse_err or cli_error or stderr_tail or f"退出码 {proc.returncode}"
        last_error = err_summary
        failure_kind = classify_failure(proc, cli_error, args.timeout)

        if failure_kind == "transient" and transient_retries_used < len(TRANSIENT_BACKOFF_SECONDS):
            wait_seconds = TRANSIENT_BACKOFF_SECONDS[transient_retries_used] + jitter()
            transient_retries_used += 1
            safe_print(
                f"[RETRY] [{stage.stage_id}] 命中瞬态网络/限流故障（{err_summary}），"
                f"{wait_seconds:.1f}s 后进行第 {transient_retries_used}/{len(TRANSIENT_BACKOFF_SECONDS)} 次重试...",
                file=sys.stderr,
                flush=True,
            )
            sleep_fn(wait_seconds)
            continue

        if failure_kind == "timeout":
            report["overall_status"] = "failed"
            report["stopped_stage_id"] = stage.stage_id
            report["stopped_reason"] = (
                f"阶段 {stage.stage_id} 超时（>{args.timeout}s），已终止且不自动重试。"
                f"请评估阶段粒度是否过大。日志：{log_path}"
            )
            return None, cli_meta, transient_retries_used, verify_repair_used, repair_notice, 1

        if failure_kind == "fatal_auth":
            report["overall_status"] = "failed"
            report["stopped_stage_id"] = stage.stage_id
            perm_text = f"{proc.stderr}\n{cli_error}\n{err_summary}".lower()
            if proc.returncode:
                extra_stdout = _extract_stdout_error_text(proc.stdout)
                if extra_stdout:
                    perm_text += "\n" + extra_stdout.lower()
            perm_hint = (
                " 若为非交互工具权限不足，可显式传入 `--mode auto` 或 `--inherit-host-permissions`。"
                if any(hint in perm_text for hint in TOOL_PERMISSION_DENIED_HINTS)
                else ""
            )
            report["stopped_reason"] = (
                f"阶段 {stage.stage_id} 命中认证/配额/权限拒绝错误（0 重试硬停机）：{err_summary}。日志：{log_path}{perm_hint}"
            )
            return None, cli_meta, transient_retries_used, verify_repair_used, repair_notice, 1

        cli_is_error = str(cli_meta.get("cli_status", "")).upper() == "ERROR"
        if not verify_repair_used and proc.returncode == 0 and parsed_payload is None and not cli_is_error:
            verify_repair_used = True
            repair_notice = build_verify_retry_notice(
                "JSON Schema 结构校验",
                1,
                f"{parse_err}\n请严格按 stage_result.schema.json 返回有效 JSON。",
            )
            safe_print(
                f"[RETRY] [{stage.stage_id}] JSON Schema 结构校验失败，注入报错进行唯一一次定点修复重试...",
                file=sys.stderr,
                flush=True,
            )
            return None, cli_meta, transient_retries_used, verify_repair_used, repair_notice, None

        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = (
            f"阶段 {stage.stage_id} 执行失败（{failure_kind}）：{err_summary}。日志：{log_path}"
        )
        return None, cli_meta, transient_retries_used, verify_repair_used, repair_notice, 1

    report["overall_status"] = "failed"
    report["stopped_stage_id"] = stage.stage_id
    report["stopped_reason"] = f"阶段 {stage.stage_id} 执行失败：{last_error}"
    return None, cli_meta, transient_retries_used, verify_repair_used, repair_notice, 1


def _compute_stage_changed_files(
    stage_start_snapshot: WorktreeSnapshot,
    after_snapshot: WorktreeSnapshot,
    *,
    in_scope_dirty_for_stage: list[str],
    commit_enabled: bool,
) -> list[str]:
    delta = diff_snapshots(stage_start_snapshot, after_snapshot)
    if in_scope_dirty_for_stage and commit_enabled:
        carried = [p for p in in_scope_dirty_for_stage if p in after_snapshot.status_map]
        return list(dict.fromkeys(carried + delta))
    return delta


def _run_commit_gates_and_commit(
    *,
    args: argparse.Namespace,
    vcs: VcsInfo,
    repo: Path,
    roadmap_path: Path,
    roadmap_rel: str,
    handoff_dir: str,
    scope_paths: list[str],
    commit_enabled: bool,
    has_out_of_scope_dirty: bool,
    stage: StageInfo,
    stage_start_head: str,
    stage_start_snapshot: WorktreeSnapshot,
    in_scope_dirty_for_stage: list[str],
    initial_branch: str,
    protected_branches: list[str],
    allow_branches: list[str],
    other_pending_before: set[str],
    initial_pending_ids: set[str],
    initial_commands: dict[str, str],
    initial_default_verify_cmd: str,
    initial_plan_flags: dict[str, bool],
    initial_checkpoint_flags: dict[str, bool],
    initial_header_scope_paths: list[str],
    initial_header_handoff_dir: str,
    verify_cmd: str,
    verify_skip_reason: str,
    payload: dict[str, Any],
    cli_meta: dict[str, Any],
    log_dir: Path,
    verify_repair_used: bool,
    report: dict[str, Any],
    verify_executor: Callable[[Path, str, int], ProcessResult],
) -> tuple[str, str, bool, str, int | None]:
    """执行门禁 1–5 并在通过后完成本地提交（Git）或本地落盘确认（SVN / --no-commit）。

    返回 (outcome, handoff_info, verify_repair_used, repair_notice, halt_code)。
    outcome 为 'committed' | 'retry' | 'halt'。
    """
    # ===== 提交前门禁 1：状态与阶段一致性门禁 =====
    head_targets = [roadmap_rel, *scope_paths]
    if get_vcs_head_state(vcs, targets=head_targets) != stage_start_head:
        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = (
            "Worker 变更了 SVN 工作副本基线版本/URL，禁止继续。"
            if vcs.vcs_type == "svn"
            else "Worker 移动了阶段起始 HEAD，禁止提交。"
        )
        return "halt", "", verify_repair_used, "", 1
    if payload["status"] == "all_done":
        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = f"外层已分配待办阶段 {stage.stage_id}，Worker 不得越权宣告 all_done。"
        return "halt", "", verify_repair_used, "", 1

    if payload["status"] == "blocked":
        marked_blocked = False
        marked_done = False
        if roadmap_path.is_file():
            try:
                marked_blocked = is_stage_marked_blocked(roadmap_path, stage.stage_id)
                marked_done = is_stage_checked_done(roadmap_path, stage.stage_id)
            except (OSError, UnicodeDecodeError):
                marked_blocked = False
                marked_done = False
        report["overall_status"] = "blocked"
        report["stopped_stage_id"] = stage.stage_id
        report["roadmap_marked_blocked"] = marked_blocked
        base_reason = (
            payload["blocker_reason"].strip()
            or payload["summary"].strip()
            or "Worker 上报 blocked 但未填写 blocker_reason"
        )
        if not marked_blocked:
            if marked_done:
                base_reason += (
                    f"（核验提醒：{roadmap_rel} 中阶段 {stage.stage_id} 被误勾为 - [x] 且未标为 - [!]，请人工核查修正）"
                )
            else:
                base_reason += (
                    f"（核验提醒：{roadmap_rel} 中阶段 {stage.stage_id} 尚未标为 - [!]，请人工核查）"
                )
        report["stopped_reason"] = base_reason
        return "halt", "", verify_repair_used, "", 2

    if payload["blocker_reason"].strip():
        report["overall_status"] = "blocked"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = (
            f"Worker 返回 status=done 但 blocker_reason 非空：{payload['blocker_reason']}"
        )
        return "halt", "", verify_repair_used, "", 2

    if payload["stage_id"].strip() != stage.stage_id:
        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = (
            f"阶段编号不匹配：期望 {stage.stage_id}，Worker 返回 {payload['stage_id']!r}"
        )
        return "halt", "", verify_repair_used, "", 1

    # ===== 提交前门禁 2：变更非空、安全红线与模块作用域门禁 =====
    snap_after_worker = take_worktree_snapshot(
        vcs,
        scope_paths=scope_paths,
        extra_allowed=[roadmap_rel, handoff_dir],
    )
    changed_files = _compute_stage_changed_files(
        stage_start_snapshot,
        snap_after_worker,
        in_scope_dirty_for_stage=in_scope_dirty_for_stage,
        commit_enabled=commit_enabled,
    )
    policy_error = changed_files_error(
        changed_files,
        getattr(args, "forbid_path", None) or [],
        scope_paths=scope_paths,
        roadmap_rel=roadmap_rel,
        handoff_dir=handoff_dir,
    )
    if policy_error:
        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = policy_error
        return "halt", "", verify_repair_used, "", 1

    # ===== 提交前门禁 3：产物完整性与不越界勾选 =====
    handoff_info, gate_msg = _check_stage_artifacts(
        repo=repo,
        roadmap_path=roadmap_path,
        roadmap_rel=roadmap_rel,
        stage_id=stage.stage_id,
        payload_handoff_doc=payload["handoff_doc"],
        changed_files=changed_files,
        other_pending_before=other_pending_before,
        handoff_dir=handoff_dir,
    )
    if gate_msg:
        if not verify_repair_used:
            verify_repair_used = True
            repair_notice = build_verify_retry_notice("产物完整性门禁", 1, gate_msg)
            safe_print(
                f"[RETRY] [{stage.stage_id}] 产物完整性门禁未通过（{gate_msg}），注入报错进行唯一一次定点修复重试...",
                file=sys.stderr,
                flush=True,
            )
            return "retry", "", verify_repair_used, repair_notice, None
        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = f"产物完整性门禁连续失败：{gate_msg}"
        return "halt", "", verify_repair_used, "", 1

    baseline_err = _validate_roadmap_baseline_integrity(
        roadmap_path=roadmap_path,
        roadmap_rel=roadmap_rel,
        current_stage_id=stage.stage_id,
        initial_pending_ids=initial_pending_ids,
        initial_commands=initial_commands,
        initial_default_verify_cmd=initial_default_verify_cmd,
        initial_plan_flags=initial_plan_flags,
        initial_checkpoint_flags=initial_checkpoint_flags,
        repo=repo,
        initial_header_scope_paths=initial_header_scope_paths,
        initial_header_handoff_dir=initial_header_handoff_dir,
    )
    if baseline_err:
        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = baseline_err
        return "halt", "", verify_repair_used, "", 1

    # ===== 提交前门禁 4：独立验证命令门禁 =====
    verify_passed = True if verify_cmd else None
    if verify_cmd:
        safe_print(f"[VERIFY] {stage.stage_id} -> {verify_cmd}", flush=True)
        verify_proc = verify_executor(repo, verify_cmd, min(args.timeout, 600))
        verify_log = write_attempt_log(
            log_dir,
            stage.stage_id,
            "verify-repair" if verify_repair_used else "verify",
            [verify_cmd],
            verify_proc,
        )
        report["log_files"].append(str(verify_log))
        if verify_proc.returncode != 0 or verify_proc.timed_out:
            verify_passed = False
            combined_out = f"{verify_proc.stdout}\n{verify_proc.stderr}".strip()
            if not verify_repair_used:
                verify_repair_used = True
                repair_notice = build_verify_retry_notice(
                    verify_cmd, verify_proc.returncode, combined_out
                )
                safe_print(
                    f"[RETRY] [{stage.stage_id}] 独立复验失败（退出码 {verify_proc.returncode}），"
                    "注入错误输出进行唯一一次定点修复重试...",
                    file=sys.stderr,
                    flush=True,
                )
                return "retry", "", verify_repair_used, repair_notice, None
            report["overall_status"] = "failed"
            report["stopped_stage_id"] = stage.stage_id
            report["stopped_reason"] = (
                f"独立验证命令 `{verify_cmd}` 连续 2 轮失败（退出码 {verify_proc.returncode}），"
                f"触发两轮止损停机且不提交。日志：{verify_log}"
            )
            return "halt", "", verify_repair_used, "", 1

    # ===== 提交前门禁 5：分支/基线保护与收尾提交 =====
    cur_branch = get_vcs_branch(vcs)
    reason = check_branch_policy(
        cur_branch,
        protected_branches,
        allow_branches,
        bool(getattr(args, "allow_main", False)),
        commit_enabled=commit_enabled,
    )
    if not reason and cur_branch != initial_branch:
        reason = (
            f"SVN 工作副本路径已从 '{initial_branch}' 切换为 '{cur_branch}'，禁止继续。"
            if vcs.vcs_type == "svn"
            else f"分支已从启动分支 '{initial_branch}' 切换为 '{cur_branch}'，禁止提交。"
        )
    if not reason and get_vcs_head_state(vcs, targets=head_targets) != stage_start_head:
        reason = (
            "阶段起始 SVN 基线版本/URL 已改变，禁止继续。"
            if vcs.vcs_type == "svn"
            else "阶段起始 HEAD 已改变，禁止提交。"
        )
    final_changed: list[str] = []
    final_snap: WorktreeSnapshot | None = None
    if not reason:
        final_snap = take_worktree_snapshot(
            vcs,
            scope_paths=scope_paths,
            extra_allowed=[roadmap_rel, handoff_dir],
        )
        final_changed = _compute_stage_changed_files(
            stage_start_snapshot,
            final_snap,
            in_scope_dirty_for_stage=in_scope_dirty_for_stage,
            commit_enabled=commit_enabled,
        )
        reason = changed_files_error(
            final_changed,
            getattr(args, "forbid_path", None) or [],
            scope_paths=scope_paths,
            roadmap_rel=roadmap_rel,
            handoff_dir=handoff_dir,
        )
        if not reason:
            handoff_info, reason = _check_stage_artifacts(
                repo=repo,
                roadmap_path=roadmap_path,
                roadmap_rel=roadmap_rel,
                stage_id=stage.stage_id,
                payload_handoff_doc=payload["handoff_doc"],
                changed_files=final_changed,
                other_pending_before=other_pending_before,
                handoff_dir=handoff_dir,
            )
        if not reason:
            reason = _validate_roadmap_baseline_integrity(
                roadmap_path=roadmap_path,
                roadmap_rel=roadmap_rel,
                current_stage_id=stage.stage_id,
                initial_pending_ids=initial_pending_ids,
                initial_commands=initial_commands,
                initial_default_verify_cmd=initial_default_verify_cmd,
                initial_plan_flags=initial_plan_flags,
                initial_checkpoint_flags=initial_checkpoint_flags,
                repo=repo,
                initial_header_scope_paths=initial_header_scope_paths,
                initial_header_handoff_dir=initial_header_handoff_dir,
            )
    if reason:
        report["overall_status"] = "failed"
        report["stopped_stage_id"] = stage.stage_id
        report["stopped_reason"] = f"提交前门禁：{reason}"
        return "halt", "", verify_repair_used, "", 1

    if commit_enabled:
        use_scoped_commit = bool(scope_paths or has_out_of_scope_dirty)
        if use_scoped_commit and final_snap is not None:
            commit_targets = [p for p in final_changed if p in final_snap.status_map]
            short_hash, final_title = commit_stage_changes(
                repo,
                payload["commit_message"],
                stage.stage_id,
                handoff_info,
                scoped_files=commit_targets,
                has_head=bool(stage_start_head),
            )
        else:
            short_hash, final_title = commit_stage_changes(
                repo,
                payload["commit_message"],
                stage.stage_id,
                handoff_info,
            )
        committed = True
    else:
        short_hash = ""
        final_title, _ = build_commit_message(payload["commit_message"], stage.stage_id, handoff_info)
        committed = False

    touched_existing = report.setdefault("touched_files", [])
    seen_touched = {_path_cmp_key(p) for p in touched_existing}
    for item_path in final_changed:
        key = _path_cmp_key(item_path)
        if key not in seen_touched:
            seen_touched.add(key)
            touched_existing.append(item_path)

    stage_record = {
        "stage_id": stage.stage_id,
        "commit_hash": short_hash,
        "committed": committed,
        "commit_message": final_title,
        "handoff_doc": handoff_info,
        "summary": payload["summary"],
        "verify_cmd": verify_cmd,
        "verify_passed": verify_passed,
        "verify_status": "passed" if verify_passed else "skipped",
        "verify_skip_reason": "" if verify_cmd else verify_skip_reason,
        "changed_count": len(final_changed),
        "changed_files": final_changed,
        "conversation_id": cli_meta.get("conversation_id", ""),
    }
    report["stages_committed"].append(stage_record)
    hash_label = short_hash if committed else f"uncommitted({vcs.vcs_type})"
    safe_print(
        f"[DONE] {stage.stage_id} -> {hash_label} | {final_title} | handoff: {handoff_info}",
        flush=True,
    )
    return "committed", handoff_info, verify_repair_used, "", None


def _resolve_roadmap_path_safely(repo: Path, raw_roadmap: str) -> tuple[Path, str]:
    repo_root = repo.resolve()
    cleaned = raw_roadmap.strip().strip('"').strip("'")
    if not cleaned:
        raise ValueError("--roadmap 不能为空")
    raw_path = Path(cleaned)
    if raw_path.is_absolute():
        try:
            raw_rel_parts = raw_path.relative_to(repo_root).parts
        except ValueError:
            try:
                raw_rel_parts = raw_path.relative_to(repo).parts
            except ValueError:
                raw_rel_parts = ()
        if raw_rel_parts:
            cur = repo_root
            for part in raw_rel_parts:
                if part in ("", "."):
                    continue
                if part == "..":
                    cur = cur.parent
                    try:
                        cur.relative_to(repo_root)
                    except ValueError as exc:
                        raise ValueError(f"Roadmap 越出仓库目录：{cleaned}") from exc
                    continue
                cur = cur / part
                if _is_reparse_or_symlink(cur):
                    raise ValueError(f"Roadmap 路径不能包含符号链接或重解析点：{cleaned}")
        elif _is_reparse_or_symlink(raw_path):
            raise ValueError(f"Roadmap 路径不能包含符号链接或重解析点：{cleaned}")
        resolved = raw_path.resolve()
    else:
        rel_clean = normalize_rel_path(cleaned)
        cur = repo_root
        for part in Path(rel_clean).parts:
            if part in ("", "."):
                continue
            if part == "..":
                cur = cur.parent
                try:
                    cur.relative_to(repo_root)
                except ValueError as exc:
                    raise ValueError(f"Roadmap 越出仓库目录：{cleaned}") from exc
                continue
            cur = cur / part
            if _is_reparse_or_symlink(cur):
                raise ValueError(f"Roadmap 路径不能包含符号链接或重解析点：{cleaned}")
        resolved = (repo_root / rel_clean).resolve()

    try:
        canonical_rel = resolved.relative_to(repo_root).as_posix()
    except ValueError as exc:
        raise ValueError(f"Roadmap 越出仓库目录：{resolved}") from exc

    cur = repo_root
    for part in Path(canonical_rel).parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"Roadmap 路径不能包含符号链接或重解析点：{canonical_rel}")
    return resolved, canonical_rel


def run_roadmap_pipeline(
    args: argparse.Namespace,
    *,
    agy_executor: Callable[[Path, list[str], str, int, dict[str, str]], ProcessResult] = default_agy_executor,
    verify_executor: Callable[[Path, str, int], ProcessResult] = run_verify_command,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_fn: Callable[[], float] | None = None,
    clock_fn: Callable[[], float] = time.monotonic,
    host_config_dir: Path | None = None,
    host_env: Mapping[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    repo = Path(args.repo).resolve()
    schema_path = Path(args.schema).resolve()
    prompt_template_path = Path(args.prompt_template).resolve()
    handoff_template_path = Path(args.handoff_template).resolve()
    pipeline_started = clock_fn()

    report: dict[str, Any] = {
        "overall_status": "failed",
        "repo": str(repo),
        "wc_root": str(repo),
        "vcs": "",
        "commit_enabled": True,
        "roadmap": "",
        "handoff_dir": "",
        "scope_paths": [],
        "ignored_dirty_count": 0,
        "config_path": "",
        "branch": "",
        "stages_committed": [],
        "touched_files": [],
        "stopped_stage_id": "",
        "stopped_reason": "",
        "log_files": [],
        "total_tokens": 0,
        "elapsed_seconds": 0.0,
    }

    is_readonly_cmd = bool(getattr(args, "lint", False) or getattr(args, "list_roadmaps", False))
    if not is_readonly_cmd:
        if os.environ.get("ROADMAP_RUNNER_ACTIVE") == "1":
            report["stopped_reason"] = (
                "防递归拦截：检测到 ROADMAP_RUNNER_ACTIVE=1，严禁在自动推进 Worker 内再次启动 roadmap-runner。"
            )
            return 1, report
        raw_cross_depth = os.environ.get("CROSS_AGENT_DEPTH", "").strip()
        if raw_cross_depth:
            try:
                cross_depth = int(raw_cross_depth)
            except ValueError:
                cross_depth = 1
            if cross_depth >= 1:
                report["stopped_reason"] = (
                    f"防递归拦截：检测到 CROSS_AGENT_DEPTH={raw_cross_depth}，严禁被跨 Agent 委派的 Worker 启动 roadmap-runner。"
                )
                return 1, report

    if not repo.is_dir():
        report["stopped_reason"] = f"目标仓库目录不存在：{repo}"
        return 1, report

    raw_cli_mode = getattr(args, "mode", None)
    raw_cli_skip = bool(getattr(args, "dangerously_skip_permissions", False))
    inherit_host = bool(getattr(args, "inherit_host_permissions", False))
    raw_cli_vcs = getattr(args, "vcs", None)
    raw_cli_handoff_dir = getattr(args, "handoff_dir", None)
    svn_bin = getattr(args, "svn_bin", "svn") or "svn"

    try:
        config, report["config_path"] = load_repo_config(repo, getattr(args, "config", None))
        args = merge_runtime_config(args, config)
        vcs = detect_vcs(repo, raw_cli_vcs or args.vcs, svn_bin=svn_bin)
    except (RuntimeError, ValueError) as exc:
        report["stopped_reason"] = str(exc)
        return 1, report

    report["vcs"] = vcs.vcs_type
    report["wc_root"] = str(vcs.wc_root)
    commit_enabled = vcs.vcs_type == "git" and not bool(getattr(args, "no_commit", False))
    report["commit_enabled"] = commit_enabled

    if getattr(args, "list_roadmaps", False):
        try:
            report["branch"] = get_vcs_branch(vcs)
            discovered = discover_roadmaps(
                repo,
                config_roadmap=config.get("roadmap", ""),
                config_scopes=config.get("scope_paths", []),
                config_handoff_dir=config.get("handoff_dir"),
            )
        except (RuntimeError, OSError) as exc:
            report["stopped_reason"] = str(exc)
            return 1, report
        report["roadmaps"] = discovered
        report["overall_status"] = "roadmaps_listed"
        report["elapsed_seconds"] = round(max(0.0, clock_fn() - pipeline_started), 3)
        return 0, report

    resolved_mode, resolved_skip, perm_source = resolve_permissions(
        raw_cli_mode,
        raw_cli_skip,
        inherit_host,
        config,
        host_config_dir=host_config_dir,
        host_env=host_env,
    )
    args.mode = resolved_mode
    args.dangerously_skip_permissions = resolved_skip
    report["resolved_permissions"] = {
        "mode": resolved_mode,
        "dangerously_skip_permissions": resolved_skip,
        "source": perm_source,
    }

    protected_branches = config.get("protected_branches", [])
    allow_branches = config.get("allow_branches", [])
    config_verify = config.get("default_verify_cmd", "")
    try:
        roadmap_path, roadmap_rel = _resolve_roadmap_path_safely(repo, args.roadmap)
    except ValueError as exc:
        report["stopped_reason"] = str(exc)
        return 1, report
    report["roadmap"] = roadmap_rel
    if args.timeout <= 0:
        report["stopped_reason"] = "--timeout 必须为正整数"
        return 1, report
    if args.max_stages < 1 or args.max_stages > MAX_STAGES_HARD_LIMIT:
        report["stopped_reason"] = (
            f"--max-stages 必须在 1 到 {MAX_STAGES_HARD_LIMIT} 之间，当前为 {args.max_stages}"
        )
        return 1, report
    for raw_forbid in getattr(args, "forbid_path", None) or []:
        if normalize_forbid_path(raw_forbid) is None:
            report["stopped_reason"] = f"--forbid-path 必须为仓库内有效相对路径：{raw_forbid}"
            return 1, report

    if not roadmap_path.is_file():
        report["stopped_reason"] = f"未找到 Roadmap 文件：{roadmap_path}"
        return 1, report

    if getattr(args, "lint", False):
        try:
            report["branch"] = get_vcs_branch(vcs)
            lint_probe_meta = parse_roadmap(repo, roadmap_path)
            cli_scopes = getattr(args, "scope", None) or []
            report["scope_paths"] = resolve_scope_paths(
                cli_scopes=cli_scopes,
                header_scopes=lint_probe_meta.scope_paths,
                config_scopes=config.get("scope_paths", []),
            )
            report["handoff_dir"] = resolve_handoff_dir(
                repo,
                roadmap_rel,
                cli_handoff_dir=raw_cli_handoff_dir,
                header_handoff_dir=lint_probe_meta.handoff_dir,
                config_handoff_dir=config.get("handoff_dir"),
            )
            lint_result = lint_roadmap(
                repo,
                roadmap_path,
                config_verify_cmd=config_verify,
                cli_verify_cmd=getattr(args, "verify_cmd", None),
            )
        except (RuntimeError, ValueError, OSError, UnicodeDecodeError) as exc:
            report["stopped_reason"] = str(exc)
            return 1, report
        report["lint"] = lint_result
        if lint_result["error_count"] > 0:
            report["overall_status"] = "lint_failed"
            report["stopped_reason"] = (
                f"Roadmap 静态体检未通过：{lint_result['error_count']} 个错误，"
                f"{lint_result['warning_count']} 个警告。"
            )
            return 1, report
        report["overall_status"] = "lint_passed"
        return 0, report

    dry_run = bool(getattr(args, "dry_run", False))
    allow_main = bool(getattr(args, "allow_main", False))
    resume_dirty = bool(getattr(args, "resume_dirty", False))

    try:
        work_roadmap_text = roadmap_path.read_text(encoding="utf-8")
        work_visible_text, work_unclosed_line = _strip_fenced_code_blocks_with_state(work_roadmap_text)
        if work_unclosed_line is not None:
            raise ValueError(
                f"{roadmap_rel} 第 {work_unclosed_line} 行存在未闭合围栏代码块，请先修复后再运行。"
            )
        _validate_roadmap_header_contracts(repo, roadmap_path, work_visible_text, roadmap_rel)
        work_meta = parse_roadmap_text(repo, roadmap_path, work_visible_text)

        trusted_roadmap_text = work_roadmap_text
        trusted_visible_text = work_visible_text
        trusted_meta = work_meta
        if vcs.vcs_type == "git" and commit_enabled and resume_dirty:
            head_text = _read_head_roadmap_strict(repo, roadmap_rel)
            if head_text is not None:
                head_visible, head_unclosed = _strip_fenced_code_blocks_with_state(head_text)
                if head_unclosed is not None:
                    raise ValueError(
                        f"HEAD 中 {roadmap_rel} 第 {head_unclosed} 行存在未闭合围栏代码块，请先修复。"
                    )
                _validate_roadmap_header_contracts(repo, roadmap_path, head_visible, roadmap_rel)
                head_meta = parse_roadmap_text(repo, roadmap_path, head_visible)
                header_diffs: list[str] = []
                if work_meta.default_verify_cmd != head_meta.default_verify_cmd:
                    header_diffs.append("默认验证命令")
                if work_meta.scope_paths != head_meta.scope_paths:
                    header_diffs.append("作用范围")
                if work_meta.handoff_dir != head_meta.handoff_dir:
                    header_diffs.append("交接目录")
                if header_diffs:
                    raise ValueError(
                        f"--resume-dirty 校验失败：工作区 {roadmap_rel} 的头部安全元数据（{'、'.join(header_diffs)}）"
                        "与 HEAD 基线不一致，拒绝在未核验情况下继续推进；请先恢复头部或人工提交后再运行。"
                    )
                trusted_roadmap_text = head_text
                trusted_visible_text = head_visible
                trusted_meta = head_meta

        cli_scopes = getattr(args, "scope", None) or []
        scope_paths = resolve_scope_paths(
            cli_scopes=cli_scopes,
            header_scopes=trusted_meta.scope_paths,
            config_scopes=config.get("scope_paths", []),
        )
        handoff_dir = resolve_handoff_dir(
            repo,
            roadmap_rel,
            cli_handoff_dir=raw_cli_handoff_dir,
            header_handoff_dir=trusted_meta.handoff_dir,
            config_handoff_dir=config.get("handoff_dir"),
        )
    except (RuntimeError, ValueError, OSError, UnicodeDecodeError) as exc:
        report["stopped_reason"] = str(exc)
        return 1, report

    report["scope_paths"] = scope_paths
    report["handoff_dir"] = handoff_dir

    for req_file, label in (
        (schema_path, "JSON Schema"),
        (prompt_template_path, "Prompt 模板"),
        (handoff_template_path, "交接模板"),
    ):
        if not req_file.is_file():
            report["stopped_reason"] = f"缺少内置{label}文件：{req_file}"
            return 1, report

    try:
        branch = get_vcs_branch(vcs)
    except RuntimeError as exc:
        report["stopped_reason"] = str(exc)
        return 1, report

    initial_branch = branch
    report["branch"] = branch

    if dry_run:
        try:
            dry_snap = take_worktree_snapshot(
                vcs,
                scope_paths=scope_paths,
                extra_allowed=[roadmap_rel, handoff_dir],
            )
        except RuntimeError as exc:
            report["stopped_reason"] = str(exc)
            return 1, report
        all_dirty = sorted(dry_snap.status_map.keys())
        if scope_paths:
            in_scope_dirty = [
                p for p in all_dirty if is_path_in_effective_scope(p, scope_paths, roadmap_rel, handoff_dir)
            ]
            in_scope_set = set(in_scope_dirty)
            out_of_scope_dirty = [p for p in all_dirty if p not in in_scope_set]
        else:
            in_scope_dirty = all_dirty
            out_of_scope_dirty = []
        return _run_dry_run(
            args=args,
            vcs=vcs,
            repo=repo,
            roadmap_path=roadmap_path,
            roadmap_rel=roadmap_rel,
            handoff_dir=handoff_dir,
            scope_paths=scope_paths,
            commit_enabled=commit_enabled,
            prompt_template_path=prompt_template_path,
            handoff_template_path=handoff_template_path,
            branch=branch,
            protected_branches=protected_branches,
            allow_branches=allow_branches,
            config_verify=config_verify,
            in_scope_dirty=in_scope_dirty,
            out_of_scope_dirty=out_of_scope_dirty,
            report=report,
            pipeline_started=pipeline_started,
            clock_fn=clock_fn,
        )

    reason = check_branch_policy(
        branch, protected_branches, allow_branches, allow_main, commit_enabled=commit_enabled
    )
    if reason:
        report["stopped_reason"] = reason
        return 1, report

    try:
        lock = build_vcs_lock(vcs)
        lock.acquire()
    except RuntimeError as exc:
        report["lock_conflict"] = True
        report["stopped_reason"] = str(exc)
        return 1, report

    safe_repo_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", repo.name) or "repo"
    log_dir = Path(tempfile.gettempdir()) / "roadmap-runner-logs" / safe_repo_name
    jitter = jitter_fn or (lambda: random.uniform(0, TRANSIENT_JITTER_MAX_SECONDS))
    report_writer: _IncrementalReportWriter | None = None

    current_stage_id = ""
    try:
        with _termination_signal_guard():
            initial_snapshot = take_worktree_snapshot(
                vcs,
                scope_paths=scope_paths,
                extra_allowed=[roadmap_rel, handoff_dir],
            )
            initial_all_dirty = sorted(initial_snapshot.status_map.keys())
            if scope_paths:
                in_scope_dirty = [
                    p
                    for p in initial_all_dirty
                    if is_path_in_effective_scope(p, scope_paths, roadmap_rel, handoff_dir)
                ]
                in_scope_set = set(in_scope_dirty)
                out_of_scope_dirty = [p for p in initial_all_dirty if p not in in_scope_set]
            else:
                in_scope_dirty = initial_all_dirty
                out_of_scope_dirty = []
            report["ignored_dirty_count"] = len(out_of_scope_dirty)

            if in_scope_dirty and not resume_dirty:
                if scope_paths:
                    report["stopped_reason"] = (
                        f"目标模块作用域内存在未提交改动（检测到 {len(in_scope_dirty)} 个文件："
                        f"{', '.join(in_scope_dirty[:5])}；已隔离作用域外 {len(out_of_scope_dirty)} 个无关改动）。"
                        "请先处理模块内改动，或显式传入 --resume-dirty 续跑。"
                    )
                else:
                    report["stopped_reason"] = (
                        f"启动前工作区不干净（检测到 {len(in_scope_dirty)} 个未提交文件：{', '.join(in_scope_dirty[:5])}）。"
                        "请先人工清理/提交，或显式传入 --resume-dirty 续跑半成品；"
                        "若这些改动属于其他模块，请通过 --scope 或 Roadmap 头部 `作用范围:` 限定独立模块作用域。"
                    )
                return 1, report

            report_writer = _IncrementalReportWriter(
                getattr(args, "report_json", None), vcs.wc_root, vcs.git_dir, sleep_fn=sleep_fn
            )
            commit_label = (
                "git-scoped"
                if (commit_enabled and (scope_paths or out_of_scope_dirty))
                else "git-all"
                if commit_enabled
                else f"none({vcs.vcs_type})"
            )
            scope_label = ",".join(scope_paths) if scope_paths else "<full-repo>"
            safe_print(
                f"[START-RUN] vcs={vcs.vcs_type} | branch={branch} | roadmap={roadmap_rel} | "
                f"handoff_dir={handoff_dir} | scope={scope_label} | commit={commit_label} | "
                f"ignored_dirty={len(out_of_scope_dirty)} | mode={args.mode} | "
                f"skip_permissions={args.dangerously_skip_permissions} | perm_source={perm_source}",
                flush=True,
            )
            first_stage_dirty_resume = bool(in_scope_dirty and resume_dirty)

            initial_visible_text = trusted_visible_text
            initial_dups = find_duplicate_stage_ids(initial_visible_text)
            if initial_dups:
                dup_id, first_ln, second_ln = initial_dups[0]
                raise RuntimeError(
                    f"{roadmap_rel} 存在重复 StageID `{dup_id}`（第 {first_ln} 行与第 {second_ln} 行），拒绝运行。"
                )
            initial_meta = trusted_meta
            initial_default_verify_cmd = initial_meta.default_verify_cmd
            initial_header_scope_paths = list(initial_meta.scope_paths)
            initial_header_handoff_dir = initial_meta.handoff_dir
            initial_pending_ids: set[str] = set()
            initial_commands: dict[str, str] = {}
            initial_plan_flags: dict[str, bool] = {}
            initial_checkpoint_flags: dict[str, bool] = {}
            for match in STAGE_PENDING_RE.finditer(initial_visible_text):
                sid = match["id"].strip()
                line_text = match.group(0).strip()
                _, inline_cmd = extract_verify_command(line_text, STAGE_VERIFY_LABEL_RE)
                initial_pending_ids.add(sid)
                initial_commands[sid] = inline_cmd
                initial_plan_flags[sid] = has_stage_flag(line_text, "PLAN")
                initial_checkpoint_flags[sid] = has_stage_flag(line_text, "CHECKPOINT")

            last_committed_handoff = ""
            head_targets = [roadmap_rel, *scope_paths]
            for stage_index in range(args.max_stages):
                current_stage_id = ""
                stage_start_head = get_vcs_head_state(vcs, targets=head_targets)
                roadmap_before_text = roadmap_path.read_text(encoding="utf-8")
                roadmap_before_visible, before_unclosed = _strip_fenced_code_blocks_with_state(
                    roadmap_before_text
                )
                if before_unclosed is not None:
                    raise RuntimeError(
                        f"{roadmap_rel} 第 {before_unclosed} 行存在未闭合围栏代码块，拒绝继续推进。"
                    )
                before_dups = find_duplicate_stage_ids(roadmap_before_visible)
                if before_dups:
                    dup_id, first_ln, second_ln = before_dups[0]
                    raise RuntimeError(
                        f"{roadmap_rel} 存在重复 StageID `{dup_id}`（第 {first_ln} 行与第 {second_ln} 行），拒绝继续推进。"
                    )
                meta = parse_roadmap_text(repo, roadmap_path, roadmap_before_visible)
                resume_reason, head_roadmap_text = (
                    _reconcile_dirty_roadmap(repo, roadmap_path, roadmap_rel, meta)
                    if (first_stage_dirty_resume and vcs.vcs_type == "git" and commit_enabled)
                    else ("", "")
                )
                stage = meta.next_stage
                current_stage_id = stage.stage_id

                if stage.state == "blocked_existing":
                    report["overall_status"] = "blocked_existing"
                    report["stopped_stage_id"] = stage.stage_id
                    report["stopped_reason"] = f"检测到未解除的阻塞阶段：{stage.line}"
                    return 2, report

                if stage.state == "all_done":
                    report["overall_status"] = "all_done"
                    return 0, report

                stage_start_snapshot = (
                    initial_snapshot
                    if stage_index == 0
                    else take_worktree_snapshot(
                        vcs,
                        scope_paths=scope_paths,
                        extra_allowed=[roadmap_rel, handoff_dir],
                    )
                )
                if stage_index > 0 and commit_enabled:
                    pre_dirty_all = sorted(stage_start_snapshot.status_map.keys())
                    pre_in_scope = (
                        [
                            p
                            for p in pre_dirty_all
                            if is_path_in_effective_scope(p, scope_paths, roadmap_rel, handoff_dir)
                        ]
                        if scope_paths
                        else pre_dirty_all
                    )
                    if pre_in_scope:
                        report["overall_status"] = "failed"
                        report["stopped_stage_id"] = stage.stage_id
                        report["stopped_reason"] = (
                            f"进入阶段 {stage.stage_id} 前作用域内意外残留未提交变更：{', '.join(pre_in_scope[:5])}"
                        )
                        return 1, report

                other_pending_before = (
                    {m["id"] for m in STAGE_PENDING_RE.finditer(roadmap_before_visible)}
                    | {m["id"] for m in STAGE_PENDING_RE.finditer(strip_fenced_code_blocks(head_roadmap_text))}
                ) - {stage.stage_id}

                meta.default_verify_cmd = initial_default_verify_cmd
                if stage.stage_id in initial_pending_ids:
                    stage.verify_cmd = initial_commands[stage.stage_id]
                    stage.is_plan = initial_plan_flags[stage.stage_id]
                    stage.is_checkpoint = initial_checkpoint_flags[stage.stage_id]
                elif (stage.verify_cmd.strip() or stage.is_plan) and getattr(args, "verify_cmd", None) is None:
                    report["overall_status"] = "failed"
                    report["stopped_stage_id"] = stage.stage_id
                    report["stopped_reason"] = (
                        f"安全门禁拦截：阶段 {stage.stage_id} 不在启动基线中且携带未授权的行内验收命令或 [PLAN] 标记，"
                        "禁止自动执行，请人工核验后重新启动。"
                    )
                    return 1, report

                verify_cmd, verify_skip_reason = resolve_verify_spec(
                    getattr(args, "verify_cmd", None), stage, meta, config_verify
                )
                repair_notice = ""
                in_scope_dirty_for_stage: list[str] = []
                if first_stage_dirty_resume:
                    in_scope_dirty_for_stage = list(in_scope_dirty)
                    repair_notice = build_dirty_resume_notice(
                        resume_reason or "上次中断或前置阶段本地改动（--resume-dirty）",
                        in_scope_dirty_for_stage,
                        vcs_type=vcs.vcs_type,
                        scoped=bool(scope_paths),
                    )
                    first_stage_dirty_resume = False

                report["overall_status"] = "running"
                report["elapsed_seconds"] = round(max(0.0, clock_fn() - pipeline_started), 3)
                report_writer.flush(report)
                verify_label = verify_cmd or f"skipped({verify_skip_reason})"
                safe_print(
                    f"[START] {stage.stage_id} ({stage_index + 1}/{args.max_stages}) | verify={verify_label}",
                    flush=True,
                )

                transient_retries_used = 0
                verify_repair_used = False
                stage_committed = False

                while not stage_committed:
                    prev_handoff = (
                        last_committed_handoff
                        if last_committed_handoff and (repo / last_committed_handoff).is_file()
                        else find_latest_handoff(repo, handoff_dir)
                    )
                    recent_commits = get_vcs_recent_commits(vcs)
                    (
                        payload,
                        cli_meta,
                        transient_retries_used,
                        verify_repair_used,
                        repair_notice,
                        worker_halt_code,
                    ) = _invoke_stage_worker(
                        args=args,
                        vcs=vcs,
                        repo=repo,
                        stage=stage,
                        meta=meta,
                        roadmap_rel=roadmap_rel,
                        handoff_dir=handoff_dir,
                        scope_paths=scope_paths,
                        commit_enabled=commit_enabled,
                        ignored_dirty_count=len(out_of_scope_dirty),
                        stage_start_snapshot=stage_start_snapshot,
                        prev_handoff=prev_handoff,
                        recent_commits=recent_commits,
                        prompt_template_path=prompt_template_path,
                        handoff_template_path=handoff_template_path,
                        schema_path=schema_path,
                        log_dir=log_dir,
                        repair_notice=repair_notice,
                        verify_repair_used=verify_repair_used,
                        transient_retries_used=transient_retries_used,
                        report=report,
                        agy_executor=agy_executor,
                        sleep_fn=sleep_fn,
                        jitter=jitter,
                    )
                    if worker_halt_code is not None:
                        return worker_halt_code, report
                    if payload is None:
                        continue

                    (
                        outcome,
                        handoff_info,
                        verify_repair_used,
                        gate_repair_notice,
                        gate_halt_code,
                    ) = _run_commit_gates_and_commit(
                        args=args,
                        vcs=vcs,
                        repo=repo,
                        roadmap_path=roadmap_path,
                        roadmap_rel=roadmap_rel,
                        handoff_dir=handoff_dir,
                        scope_paths=scope_paths,
                        commit_enabled=commit_enabled,
                        has_out_of_scope_dirty=bool(out_of_scope_dirty),
                        stage=stage,
                        stage_start_head=stage_start_head,
                        stage_start_snapshot=stage_start_snapshot,
                        in_scope_dirty_for_stage=in_scope_dirty_for_stage,
                        initial_branch=initial_branch,
                        protected_branches=protected_branches,
                        allow_branches=allow_branches,
                        other_pending_before=other_pending_before,
                        initial_pending_ids=initial_pending_ids,
                        initial_commands=initial_commands,
                        initial_default_verify_cmd=initial_default_verify_cmd,
                        initial_plan_flags=initial_plan_flags,
                        initial_checkpoint_flags=initial_checkpoint_flags,
                        initial_header_scope_paths=initial_header_scope_paths,
                        initial_header_handoff_dir=initial_header_handoff_dir,
                        verify_cmd=verify_cmd,
                        verify_skip_reason=verify_skip_reason,
                        payload=payload,
                        cli_meta=cli_meta,
                        log_dir=log_dir,
                        verify_repair_used=verify_repair_used,
                        report=report,
                        verify_executor=verify_executor,
                    )
                    if outcome == "retry":
                        repair_notice = gate_repair_notice
                        continue
                    if outcome == "halt":
                        return gate_halt_code if gate_halt_code is not None else 1, report

                    last_committed_handoff = handoff_info
                    stage_committed = True
                    report["elapsed_seconds"] = round(max(0.0, clock_fn() - pipeline_started), 3)
                    report_writer.flush(report)

                if stage.is_checkpoint:
                    report["overall_status"] = "checkpoint_paused"
                    report["stopped_stage_id"] = stage.stage_id
                    report["stopped_reason"] = (
                        f"已完成带 [CHECKPOINT] 标记的阶段 {stage.stage_id}，正常停机等待人工验收。"
                    )
                    return 0, report

                elapsed_now = max(0.0, clock_fn() - pipeline_started)
                report["elapsed_seconds"] = round(elapsed_now, 3)
                duration_hit = args.max_duration is not None and elapsed_now >= args.max_duration
                tokens_hit = args.max_tokens is not None and report["total_tokens"] >= args.max_tokens
                if (duration_hit or tokens_hit) and stage_index + 1 < args.max_stages:
                    budget_meta = parse_roadmap(repo, roadmap_path)
                    if budget_meta.next_stage.state == "blocked_existing":
                        report["overall_status"] = "blocked_existing"
                        report["stopped_stage_id"] = budget_meta.next_stage.stage_id
                        report["stopped_reason"] = f"检测到未解除的阻塞阶段：{budget_meta.next_stage.line}"
                        return 2, report
                    if budget_meta.next_stage.state == "all_done":
                        report["overall_status"] = "all_done"
                        return 0, report
                    report["stopped_stage_id"] = budget_meta.next_stage.stage_id
                    no_commit_hint = (
                        "（当前为不自动提交模式，续跑下一批可附加 --resume-dirty 或先手动提交）"
                        if not commit_enabled
                        else ""
                    )
                    if duration_hit:
                        report["overall_status"] = "max_duration_reached"
                        report["stopped_reason"] = (
                            f"已达到总时长上限 --max-duration={args.max_duration}s（已用 {elapsed_now:.1f}s），"
                            f"下一待执行阶段为 {budget_meta.next_stage.stage_id}。{no_commit_hint}"
                        )
                    else:
                        report["overall_status"] = "max_tokens_reached"
                        report["stopped_reason"] = (
                            f"已达到总 Token 预算上限 --max-tokens={args.max_tokens}（已累计 {report['total_tokens']}），"
                            f"下一待执行阶段为 {budget_meta.next_stage.stage_id}。{no_commit_hint}"
                        )
                    return 0, report

            current_stage_id = ""
            final_meta = parse_roadmap(repo, roadmap_path)
            if final_meta.next_stage.state == "blocked_existing":
                report["overall_status"] = "blocked_existing"
                report["stopped_stage_id"] = final_meta.next_stage.stage_id
                report["stopped_reason"] = f"检测到未解除的阻塞阶段：{final_meta.next_stage.line}"
                return 2, report
            if final_meta.next_stage.state == "all_done":
                report["overall_status"] = "all_done"
            else:
                no_commit_hint = (
                    "（当前为不自动提交模式，续跑下一批可附加 --resume-dirty 或先手动提交）"
                    if not commit_enabled
                    else ""
                )
                report["overall_status"] = "max_stages_reached"
                report["stopped_reason"] = (
                    f"已达到单批上限 --max-stages={args.max_stages}，下一待执行阶段为 "
                    f"{final_meta.next_stage.stage_id}。{no_commit_hint}"
                )
            return 0, report
    except KeyboardInterrupt as exc:
        report["overall_status"] = "failed"
        if current_stage_id:
            report["stopped_stage_id"] = current_stage_id
        msg = str(exc).strip()
        report["stopped_reason"] = (
            f"收到中断/终止信号，已清理子进程树并安全退出（{msg}）。"
            if msg
            else "收到中断/终止信号，已清理子进程树并安全退出。"
        )
        return 130, report
    except (RuntimeError, OSError, UnicodeDecodeError) as exc:
        report["overall_status"] = "failed"
        if current_stage_id:
            report["stopped_stage_id"] = current_stage_id
        report["stopped_reason"] = str(exc)
        return 1, report
    finally:
        report["elapsed_seconds"] = round(max(0.0, clock_fn() - pipeline_started), 3)
        if report.get("overall_status") == "running":
            report["overall_status"] = "failed"
        if report_writer is not None:
            report_writer.flush(report)
        lock.release()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Antigravity Roadmap 自动推进器：支持 Git 与 SVN 仓库、多 Roadmap 指定与模块作用域隔离。"
    )
    parser.add_argument("--repo", default=".", help="目标 Git 仓库根目录或 SVN 工作副本路径（默认当前目录）")
    parser.add_argument("--vcs", default=None, choices=VCS_TYPES, help="版本控制类型：auto（默认自动检测）/ git / svn")
    parser.add_argument("--svn-bin", default="svn", help="svn 可执行文件路径（默认 svn）")
    parser.add_argument("--config", default=None, help="项目配置路径，相对目标仓库（默认 .roadmap-runner.json）")
    parser.add_argument(
        "--roadmap",
        default=None,
        help="目标 Roadmap 文件路径（仓库内相对路径或仓内绝对路径，默认 docs/Roadmap.md）",
    )
    parser.add_argument(
        "--handoff-dir",
        default=None,
        help="交接文档目录相对路径（不传时按 Roadmap 位置自动隔离，默认 docs/Roadmap.md -> docs/handoff）",
    )
    parser.add_argument(
        "--scope",
        action="append",
        default=[],
        help="独立模块允许写入的仓库内相对路径前缀（可重复传入；启用后自动隔离作用域外已有未提交改动）",
    )
    parser.add_argument(
        "--no-commit",
        action="store_true",
        help="仅在本地推进阶段并执行全部验证门禁，不自动执行 git commit（SVN 仓库默认始终不自动提交）",
    )
    parser.add_argument(
        "--list-roadmaps",
        action="store_true",
        help="只读扫描并列出仓库内所有候选 Roadmap 文档及其进度/作用域（不调用 agy、不改文件）",
    )
    parser.add_argument(
        "--max-stages",
        type=int,
        default=None,
        help=f"单次最多推进阶段数（1–{MAX_STAGES_HARD_LIMIT}，默认 3）",
    )
    parser.add_argument("--timeout", type=int, default=None, help="单阶段超时秒数（默认 1200）")
    parser.add_argument(
        "--max-duration",
        default=None,
        help="整批总墙钟时长上限（如 4h / 90m / 14400；传 0 或 none 可覆盖关闭配置上限，优先级最高）",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="整批累计 Token 预算上限（正整数；传 0 可覆盖关闭配置上限，优先级最高）",
    )
    parser.add_argument("--model", default=None, help="透传给 agy --model 的模型 ID")
    parser.add_argument(
        "--effort",
        default=None,
        choices=EFFORT_LEVELS,
        help="透传给 agy --effort 的思考档位",
    )
    parser.add_argument(
        "--mode",
        default=None,
        choices=MODES,
        help="透传给 agy --mode 的执行模式（默认 accept-edits）",
    )
    parser.add_argument(
        "--verify-cmd",
        default=None,
        help="显式覆写提交前独立复验命令（传 none 可跳过阶段复验）",
    )
    parser.add_argument(
        "--forbid-path",
        action="append",
        default=[],
        help="禁止自动改动的仓库内相对路径前缀（可重复传入）",
    )
    parser.add_argument(
        "--allow-main",
        action="store_true",
        help="显式允许在 Git main / master 分支执行本地自动提交",
    )
    parser.add_argument(
        "--resume-dirty",
        action="store_true",
        help="允许在脏工作区（或模块作用域内已有改动时）续跑，并自动向首轮 Worker 注入盘点提醒",
    )
    parser.add_argument(
        "--dangerously-skip-permissions",
        action="store_true",
        help="透传给 agy（仅在受控沙箱或测试仓库谨慎启用）",
    )
    parser.add_argument(
        "--inherit-host-permissions",
        action="store_true",
        help="未显式指定 CLI 权限且项目配置未设 mode 时，从宿主持久化配置原子继承权限预设",
    )
    parser.add_argument("--agy-bin", default="agy", help="agy 可执行文件路径（默认 agy）")
    parser.add_argument("--schema", default=str(DEFAULT_SCHEMA_PATH), help="JSON Schema 路径")
    parser.add_argument(
        "--prompt-template",
        default=str(DEFAULT_PROMPT_TEMPLATE_PATH),
        help="Prompt 模板路径",
    )
    parser.add_argument(
        "--handoff-template",
        default=str(DEFAULT_HANDOFF_TEMPLATE_PATH),
        help="交接文档模板路径",
    )
    parser.add_argument("--report-json", default=None, help="将结构化战报写入指定 JSON 文件")
    parser.add_argument("--lint", action="store_true", help="仅静态体检 Roadmap 格式、链接与解析契约（不调用 agy、不改文件）")
    parser.add_argument("--dry-run", action="store_true", help="仅解析下一阶段并打印拼装好的 Prompt")
    return parser


def _print_lint_issues(roadmap_rel: str, lint_result: dict[str, Any], *, prefix: str = "") -> None:
    for item in lint_result.get("issues", []):
        level = "ERROR" if item.get("severity") == "error" else "WARN"
        tag = f"[{prefix}{level}]"
        line_no = item.get("line", 0)
        loc = f"{roadmap_rel}:{line_no}" if line_no else roadmap_rel
        code = item.get("code", "")
        code_part = f" ({code})" if code else ""
        safe_print(f"{tag:<12} {loc}{code_part} {item.get('message', '')}")


def print_summary(report: dict[str, Any]) -> None:
    status = report.get("overall_status", "unknown")
    lint_result = report.get("lint")
    roadmap_rel = report.get("roadmap", "docs/Roadmap.md")
    vcs_type = report.get("vcs", "")
    scope_paths = report.get("scope_paths") or []
    handoff_dir = report.get("handoff_dir", "")

    if status == "roadmaps_listed":
        items = report.get("roadmaps") or []
        safe_print(
            f"[ROADMAPS] vcs={vcs_type or 'unknown'} | branch={report.get('branch', '')} | count={len(items)}"
        )
        if not items:
            safe_print("  （未发现任何包含 roadmap 字样的 Markdown 文档，可通过 --roadmap 显式指定任意文档路径）")
            return
        for item in items:
            scope_str = ",".join(item.get("scope_paths") or []) or "<full-repo>"
            next_id = item.get("next_stage_id") or item.get("state", "")
            safe_print(
                f"  - {item['path']} | next={next_id} | "
                f"pending={item.get('pending', 0)}, done={item.get('done', 0)}, blocked={item.get('blocked', 0)} | "
                f"scope={scope_str} | handoff={item.get('handoff_dir', '')}"
            )
        return

    if status in ("lint_passed", "lint_failed"):
        summary = (lint_result or {}).get("summary", {})
        extra = []
        if vcs_type:
            extra.append(f"vcs={vcs_type}")
        if scope_paths:
            extra.append(f"scope={','.join(scope_paths)}")
        if handoff_dir:
            extra.append(f"handoff={handoff_dir}")
        extra_str = (" | " + " | ".join(extra)) if extra else ""
        safe_print(
            f"[LINT] Roadmap: {roadmap_rel}{extra_str} | "
            f"pending={summary.get('pending', 0)}, done={summary.get('done', 0)}, "
            f"blocked={summary.get('blocked', 0)}, cancelled={summary.get('cancelled', 0)}, "
            f"malformed={summary.get('malformed', 0)}"
        )
        if lint_result:
            _print_lint_issues(roadmap_rel, lint_result)
            errs = lint_result.get("error_count", 0)
            warns = lint_result.get("warning_count", 0)
            verdict = "通过" if errs == 0 else "未通过"
            safe_print(f"[LINT] 结果：{errs} 个错误，{warns} 个警告（{verdict}）")
        return

    if status == "dry_run":
        stage = report.get("next_stage", {})
        limits = report.get("resolved_limits") or {}
        limit_parts = []
        if limits.get("max_stages") is not None:
            limit_parts.append(f"max_stages={limits['max_stages']}")
        if limits.get("max_duration") is not None:
            limit_parts.append(f"max_duration={limits['max_duration']}s")
        if limits.get("max_tokens") is not None:
            limit_parts.append(f"max_tokens={limits['max_tokens']}")
        limit_str = f" | 预算上限: {', '.join(limit_parts)}" if limit_parts else ""
        branch_name = report.get("branch", "")
        branch_warn = report.get("branch_policy_warning", "")
        if branch_warn:
            if branch_name.casefold() in PROTECTED_BRANCHES and "--allow-main" in branch_warn:
                branch_display = f"{branch_name} [受保护，正式运行需切分支或 --allow-main]"
            else:
                branch_display = f"{branch_name} [受保护/策略提示：{branch_warn}]"
        else:
            branch_display = branch_name
        verify_display = report.get("resolved_verify_cmd") or (
            f"（跳过：{report['verify_skip_reason']}）" if report.get("verify_skip_reason") else "（无）"
        )
        perms = report.get("resolved_permissions") or {}
        perm_str = (
            f" | 权限: {perms.get('mode', 'accept-edits')}"
            f"(skip={bool(perms.get('dangerously_skip_permissions', False))}, "
            f"source={perms.get('source', 'default')})"
            if perms
            else ""
        )
        commit_enabled = report.get("commit_enabled", True)
        commit_mode = (
            "git-scoped"
            if (commit_enabled and (scope_paths or report.get("ignored_dirty_count", 0)))
            else "git-all"
            if commit_enabled
            else f"none({vcs_type or 'no-commit'})"
        )
        scope_display = ",".join(scope_paths) if scope_paths else "<full-repo>"
        ignored_dirty = report.get("ignored_dirty_count", 0)
        safe_print(
            f"[DRY-RUN] 下一阶段: {stage.get('stage_id')} | VCS: {vcs_type or 'git'} | 分支: {branch_display} | "
            f"Roadmap: {roadmap_rel} | 交接目录: {handoff_dir} | 作用域: {scope_display} | "
            f"提交模式: {commit_mode} | 隔离作用域外改动: {ignored_dirty} | "
            f"独立复验: {verify_display}{perm_str}{limit_str}"
        )
        if perms.get("dangerously_skip_permissions"):
            safe_print(
                f"[DRY-RUN] [WARN] 当前已解析为 dangerously_skip_permissions=True"
                f"（source={perms.get('source', 'unknown')}），正式运行将跳过工具确认，请确认目标仓库可信。"
            )
        if lint_result and (lint_result.get("error_count", 0) or lint_result.get("warning_count", 0)):
            safe_print(
                f"[DRY-RUN] 附带体检提示：{lint_result['error_count']} 个错误，"
                f"{lint_result['warning_count']} 个警告（建议先运行 --lint 排查）"
            )
            _print_lint_issues(roadmap_rel, lint_result, prefix="LINT-")
        safe_print("--- 拼装 Prompt 预览 ---")
        safe_print(report.get("rendered_prompt", ""))
        return

    perms = report.get("resolved_permissions") or {}
    perm_summary = (
        f" | mode={perms.get('mode')}(skip={bool(perms.get('dangerously_skip_permissions', False))}, "
        f"source={perms.get('source')})"
        if perms
        else ""
    )
    scope_part = f" | scope={','.join(scope_paths)}" if scope_paths else ""
    ignored_part = (
        f" | ignored_dirty={report.get('ignored_dirty_count', 0)}"
        if report.get("ignored_dirty_count", 0)
        else ""
    )
    safe_print(
        f"[SUMMARY] status={status} | vcs={vcs_type or 'git'} | branch={report.get('branch')}"
        f"{scope_part}{ignored_part}{perm_summary} | "
        f"completed={len(report.get('stages_committed', []))} | total_tokens={report.get('total_tokens', 0)}"
    )
    if report.get("branch_policy_warning"):
        safe_print(f"[BRANCH] 策略提示：{report['branch_policy_warning']}")
    for item in report.get("stages_committed", []):
        skip_note = (
            f" [verify: skipped ({item['verify_skip_reason']})]"
            if item.get("verify_status") == "skipped" and item.get("verify_skip_reason")
            else ""
        )
        hash_display = item["commit_hash"] if item.get("committed", True) else "[uncommitted]"
        safe_print(
            f"  - {item['stage_id']}: {hash_display} {item['commit_message']} "
            f"(handoff: {item['handoff_doc']}){skip_note}"
        )
    if not report.get("commit_enabled", True) and report.get("touched_files"):
        touched = report["touched_files"]
        preview = ", ".join(touched[:15])
        if len(touched) > 15:
            preview += f" 等共 {len(touched)} 个文件"
        safe_print(f"[TOUCHED] 本次本地改动文件（未自动提交）：{preview}")
    if report.get("stopped_reason"):
        safe_print(f"[STOP] {report['stopped_reason']}")
    if status == "blocked" and report.get("roadmap_marked_blocked") is False:
        safe_print(
            f"[BLOCKED-CHECK] 人工核查提醒：{roadmap_rel} 中阶段 {report.get('stopped_stage_id')} "
            "尚未标为 `- [!]`，请核对 Roadmap 状态后再恢复推进。"
        )
    if lint_result and (lint_result.get("error_count", 0) or lint_result.get("warning_count", 0)):
        safe_print(
            f"[LINT] 检测到格式体检问题：{lint_result['error_count']} 个错误，"
            f"{lint_result['warning_count']} 个警告"
        )
        _print_lint_issues(roadmap_rel, lint_result, prefix="LINT-")


def _find_enclosing_vcs_root_fallback(repo_path: Path) -> Path:
    """当流水线在 detect_vcs 前提前失败时，向上探测最近的 .svn/.git 根目录用于拦截仓内战报写入。"""
    cur = repo_path.resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists() or (candidate / ".svn").is_dir():
            return candidate
    return cur


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    exit_code, report = run_roadmap_pipeline(args)
    if args.report_json:
        report_path = Path(args.report_json)
        repo_path = Path(args.repo).resolve() if getattr(args, "repo", None) else Path.cwd().resolve()
        wc_root_str = str(report.get("wc_root") or "").strip()
        wc_root_path = Path(wc_root_str).resolve() if wc_root_str else repo_path
        if wc_root_path == repo_path and repo_path.is_dir():
            wc_root_path = _find_enclosing_vcs_root_fallback(repo_path)
        try:
            git_dir = get_git_dir(repo_path) if repo_path.is_dir() else None
        except RuntimeError:
            git_dir = None
        inside_repo = _is_report_path_inside_repo(report_path, repo_path, git_dir) or (
            wc_root_path != repo_path
            and _is_report_path_inside_repo(report_path, wc_root_path, git_dir)
        )
        if report.get("lock_conflict"):
            safe_print(
                f"[WARN] 检测到仓库锁冲突，为避免覆写运行中主实例的战报，已跳过写入 --report-json：{args.report_json}",
                file=sys.stderr,
                flush=True,
            )
        elif inside_repo:
            safe_print(
                f"[WARN] --report-json 位于目标仓库/工作副本内（{report_path}），"
                "已拦截收尾写入以避免污染工作区或被误提交；建议改放系统临时目录。",
                file=sys.stderr,
                flush=True,
            )
        else:
            _write_report_json_safe(report_path, report)
    print_summary(report)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
