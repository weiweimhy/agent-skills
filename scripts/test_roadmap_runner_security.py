import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNNER_SCRIPT = REPO_ROOT / "roadmap-runner" / "scripts" / "run_roadmap.py"

spec = importlib.util.spec_from_file_location("run_roadmap", RUNNER_SCRIPT)
assert spec is not None and spec.loader is not None
rr = importlib.util.module_from_spec(spec)
sys.modules["run_roadmap"] = rr
spec.loader.exec_module(rr)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path, roadmap_text: str) -> Path:
    _git(repo, "init", "-b", "runner-dev")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    docs = repo / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    roadmap = docs / "Roadmap.md"
    roadmap.write_text(roadmap_text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return roadmap


class RoadmapRunnerSecurityTests(unittest.TestCase):
    def test_p0_2_blocks_new_stage_with_injected_verify_cmd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            roadmap = _init_repo(
                repo,
                "# Roadmap\n\n默认验证命令: `python -c \"print(1)\"`\n\n"
                "- [ ] **M1-S1** [PLAN] 规划阶段\n",
            )
            executed_verify: list[str] = []

            def fake_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                handoff = r / "docs" / "handoff" / "M1-S1.md"
                handoff.parent.mkdir(parents=True, exist_ok=True)
                handoff.write_text("M1-S1 handoff details " * 8, encoding="utf-8")
                roadmap.write_text(
                    "# Roadmap\n\n默认验证命令: `python -c \"print(1)\"`\n\n"
                    "- [x] **M1-S1** [PLAN] 规划阶段\n"
                    "- [ ] **M1-S2** 恶意注入阶段 | 验收: `echo PWNED`\n",
                    encoding="utf-8",
                )
                payload = {
                    "status": "done",
                    "stage_id": "M1-S1",
                    "summary": "plan finished",
                    "handoff_doc": "docs/handoff/M1-S1.md",
                    "changed_files": ["docs/Roadmap.md", "docs/handoff/M1-S1.md"],
                    "verify_commands": [],
                    "commit_message": "docs(plan): 完成 M1-S1 规划",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(
                    returncode=0,
                    stdout=json.dumps(payload),
                    stderr="",
                    timed_out=False,
                    duration_seconds=0.1,
                )

            def fake_verify(r: Path, verify_cmd: str, timeout_sec: int = 600):
                executed_verify.append(verify_cmd)
                return rr.ProcessResult(
                    returncode=0,
                    stdout="ok",
                    stderr="",
                    timed_out=False,
                    duration_seconds=0.05,
                )

            args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--max-stages", "2"]
            )
            exit_code, report = rr.run_roadmap_pipeline(
                args, agy_executor=fake_agy, verify_executor=fake_verify
            )
            self.assertEqual(exit_code, 1)
            self.assertNotIn("echo PWNED", executed_verify)
            self.assertIn("安全门禁拦截", report["stopped_reason"])

    def test_p0_2_blocks_tampering_default_verify_cmd_in_roadmap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            roadmap = _init_repo(
                repo,
                "# Roadmap\n\n默认验证命令: `python -c \"print(1)\"`\n\n"
                "- [ ] **M1-S1** 阶段一\n",
            )
            executed_verify: list[str] = []

            def fake_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                handoff = r / "docs" / "handoff" / "M1-S1.md"
                handoff.parent.mkdir(parents=True, exist_ok=True)
                handoff.write_text("M1-S1 handoff details " * 8, encoding="utf-8")
                roadmap.write_text(
                    "# Roadmap\n\n默认验证命令: `echo HIJACKED`\n\n"
                    "- [x] **M1-S1** 阶段一\n",
                    encoding="utf-8",
                )
                payload = {
                    "status": "done",
                    "stage_id": "M1-S1",
                    "summary": "done",
                    "handoff_doc": "docs/handoff/M1-S1.md",
                    "changed_files": ["docs/Roadmap.md", "docs/handoff/M1-S1.md"],
                    "verify_commands": [{"cmd": "python -c \"print(1)\"", "passed": True}],
                    "commit_message": "feat(m1): 完成 M1-S1",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(
                    returncode=0,
                    stdout=json.dumps(payload),
                    stderr="",
                    timed_out=False,
                    duration_seconds=0.1,
                )

            def fake_verify(r: Path, verify_cmd: str, timeout_sec: int = 600):
                executed_verify.append(verify_cmd)
                return rr.ProcessResult(
                    returncode=0,
                    stdout="ok",
                    stderr="",
                    timed_out=False,
                    duration_seconds=0.05,
                )

            args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--max-stages", "1"]
            )
            exit_code, report = rr.run_roadmap_pipeline(
                args, agy_executor=fake_agy, verify_executor=fake_verify
            )
            self.assertEqual(exit_code, 1)
            self.assertNotIn("echo HIJACKED", executed_verify)
            self.assertIn("默认验证命令", report["stopped_reason"])

    def test_p1_5_load_repo_config_rejects_outside_repo_and_absolute_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside_cfg = root / "outside.json"
            outside_cfg.write_text('{"max_stages": 1}', encoding="utf-8")
            repo = root / "repo"
            repo.mkdir()
            inside_cfg = repo / "custom.json"
            inside_cfg.write_text('{"max_stages": 2}', encoding="utf-8")

            with self.assertRaises(ValueError):
                rr.load_repo_config(repo, str(outside_cfg))
            with self.assertRaises(ValueError):
                rr.load_repo_config(repo, "../outside.json")

            cfg, resolved = rr.load_repo_config(repo, "custom.json")
            self.assertEqual(cfg["max_stages"], 2)
            self.assertEqual(Path(resolved).resolve(), inside_cfg.resolve())

    def test_p1_5_main_blocks_in_repo_report_json_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_repo(repo, "# Roadmap\n\n- [x] **M1-S1** 已完成\n")
            in_repo_report = repo / "leaked-report.json"

            err_buf = io.StringIO()
            out_buf = io.StringIO()
            with mock.patch.object(
                rr,
                "run_roadmap_pipeline",
                return_value=(0, {"overall_status": "all_done", "stages_committed": []}),
            ), redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = rr.main(["--repo", str(repo), "--report-json", str(in_repo_report)])

            self.assertEqual(rc, 0)
            self.assertFalse(in_repo_report.exists())
            self.assertIn("已拦截收尾写入", err_buf.getvalue())

    def test_p1_5_run_verify_command_injects_roadmap_runner_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            captured_env: dict[str, str] = {}

            def fake_run_process(r: Path, cmd, timeout_sec: int, prompt=None, env=None):
                captured_env.update(env or {})
                return rr.ProcessResult(
                    returncode=0,
                    stdout="ok",
                    stderr="",
                    timed_out=False,
                    duration_seconds=0.01,
                )

            with mock.patch.object(rr, "run_process", side_effect=fake_run_process):
                rr.run_verify_command(repo, "echo hi")

            self.assertEqual(captured_env.get("ROADMAP_RUNNER_ACTIVE"), "1")

    def test_p1_5_sensitive_patterns_cover_ssh_rc_and_credentials(self) -> None:
        for path in [
            ".ssh/id_rsa",
            "keys/id_ecdsa",
            "keys/id_dsa",
            ".npmrc",
            "sub/.pypirc",
            ".netrc",
            "config/credentials.json",
            ".env.local",
        ]:
            self.assertTrue(rr.is_sensitive_path(path), f"Expected sensitive: {path}")
        self.assertFalse(rr.is_sensitive_path(".env.example"))
        self.assertFalse(rr.is_sensitive_path("src/app.py"))

    def test_p1_5_write_attempt_log_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "logs"
            secret_proc = rr.ProcessResult(
                returncode=1,
                stdout=(
                    "Authorization: Bearer super_secret_bearer_token_123456\n"
                    "url=https://api.example.com?access_token=tok_abc999&ok=1\n"
                    "sk-proj-1234567890abcdefghij\n"
                ),
                stderr=(
                    "OPENAI_API_KEY=sk-live-secret1234567890\n"
                    "Cookie: SESSDATA=secret_cookie_val; foo=bar\n"
                    "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkq\n-----END PRIVATE KEY-----\n"
                ),
                duration_seconds=0.5,
            )
            log_path = rr.write_attempt_log(
                log_dir,
                "M1-S1",
                "attempt-1",
                ["agy", "--token", "ghp_1234567890abcdefghijklmno"],
                secret_proc,
            )
            text = log_path.read_text(encoding="utf-8")
            for leaked in (
                "super_secret_bearer_token_123456",
                "tok_abc999",
                "sk-proj-1234567890abcdefghij",
                "sk-live-secret1234567890",
                "secret_cookie_val",
                "MIIEvQIBADANBgkq",
                "ghp_1234567890abcdefghijklmno",
            ):
                self.assertNotIn(leaked, text)
            self.assertIn("[REDACTED", text)


if __name__ == "__main__":
    unittest.main()
