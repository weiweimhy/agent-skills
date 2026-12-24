import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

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


def _init_git_repo(repo: Path, files: dict[str, str], branch: str = "runner-dev") -> None:
    _git(repo, "init", "-b", branch)
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")


def _make_fake_svn(
    wc_root: Path,
    base_files: dict[str, str],
    *,
    revision_box: list[str] | None = None,
    target_revisions: dict[str, str] | None = None,
    prop_map: dict[str, dict[str, str]] | None = None,
    rel_url: str = "^/trunk",
):
    """构造纯本地模拟 SVN 执行器：依据真实磁盘文件与基线动态生成 svn info/status/proplist --xml。"""
    rev_state = revision_box if revision_box is not None else ["100"]
    tgt_revs = target_revisions if target_revisions is not None else {}
    props_state = prop_map if prop_map is not None else {}
    svn_calls: list[list[str]] = []

    def fake_run_svn(repo: Path, args: list[str], *, svn_bin: str = "svn", timeout: int = 120):
        svn_calls.append(list(args))
        if args and args[0] == "info":
            rel_sub = ""
            try:
                sub = repo.resolve().relative_to(wc_root.resolve()).as_posix()
                rel_sub = "" if sub == "." else f"/{sub}"
            except ValueError:
                rel_sub = ""
            extra_targets = args[args.index("--") + 1 :] if "--" in args else ["."]
            entries: list[str] = []
            for t in extra_targets:
                t_norm = t.replace("\\", "/")
                t_rev = tgt_revs.get(t_norm, rev_state[0])
                t_suffix = "" if t_norm == "." else f"/{t_norm}"
                entries.append(
                    f'<entry kind="dir" path="{escape(t_norm)}" revision="{escape(t_rev)}">\n'
                    f"<url>https://svn.example.com/repo/trunk{escape(rel_sub + t_suffix)}</url>\n"
                    f"<relative-url>{escape(rel_url + rel_sub + t_suffix)}</relative-url>\n"
                    f"<wc-info><wcroot-abspath>{escape(str(wc_root.resolve()))}</wcroot-abspath></wc-info>\n"
                    "</entry>"
                )
            xml = '<?xml version="1.0" encoding="UTF-8"?>\n<info>\n' + "\n".join(entries) + "\n</info>\n"
            return subprocess.CompletedProcess([svn_bin, *args], 0, xml, "")

        if args and args[0] == "proplist":
            targets = args[args.index("--") + 1 :] if "--" in args else []
            blocks: list[str] = []
            for t in targets:
                t_norm = t.replace("\\", "/")
                p_dict = props_state.get(t_norm, {})
                prop_xml = "".join(
                    f'<property name="{escape(k)}">{escape(v)}</property>'
                    for k, v in sorted(p_dict.items())
                )
                blocks.append(f'<target path="{escape(t_norm)}">{prop_xml}</target>')
            xml = '<?xml version="1.0" encoding="UTF-8"?>\n<properties>' + "".join(blocks) + "</properties>\n"
            return subprocess.CompletedProcess([svn_bin, *args], 0, xml, "")

        if args and args[0] == "status":
            repo_res = repo.resolve()
            entries_xml: list[str] = []
            repo_base: dict[str, str] = {}
            for rel, content in base_files.items():
                full = (wc_root / rel).resolve()
                try:
                    sub_rel = full.relative_to(repo_res).as_posix()
                except ValueError:
                    continue
                repo_base[sub_rel] = content

            tracked_dirs = set()
            for rel in repo_base:
                cur = Path(rel).parent
                while str(cur) not in ("", "."):
                    tracked_dirs.add(cur.as_posix())
                    cur = cur.parent

            for rel, base_content in sorted(repo_base.items()):
                target = repo_res / rel
                has_prop = rel in props_state
                prop_attr = "modified" if has_prop else "none"
                if not target.exists():
                    entries_xml.append(
                        f'<entry path="{escape(rel)}"><wc-status item="deleted" props="{prop_attr}"/></entry>'
                    )
                elif target.is_file() and target.read_text(encoding="utf-8") != base_content:
                    entries_xml.append(
                        f'<entry path="{escape(rel)}"><wc-status item="modified" props="{prop_attr}"/></entry>'
                    )
                elif has_prop:
                    entries_xml.append(
                        f'<entry path="{escape(rel)}"><wc-status item="normal" props="modified"/></entry>'
                    )

            def scan_unversioned(cur_dir: Path) -> None:
                for child in sorted(cur_dir.iterdir(), key=lambda p: p.name):
                    if child.name in (".svn", ".git"):
                        continue
                    rel = child.relative_to(repo_res).as_posix()
                    if child.is_dir():
                        if rel in tracked_dirs:
                            scan_unversioned(child)
                        else:
                            entries_xml.append(
                                f'<entry path="{escape(rel)}"><wc-status item="unversioned" props="none"/></entry>'
                            )
                    else:
                        if rel not in repo_base:
                            entries_xml.append(
                                f'<entry path="{escape(rel)}"><wc-status item="unversioned" props="none"/></entry>'
                            )

            scan_unversioned(repo_res)
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<status><target path=".">\n'
                + "\n".join(entries_xml)
                + "\n</target></status>\n"
            )
            return subprocess.CompletedProcess([svn_bin, *args], 0, xml, "")

        return subprocess.CompletedProcess([svn_bin, *args], 1, "", f"unexpected svn cmd: {args}")

    return fake_run_svn, svn_calls


class MultiRoadmapScopeAndSvnTests(unittest.TestCase):
    def test_multi_roadmap_discovery_handoff_isolation_and_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "docs/Roadmap.md": "# Main Roadmap\n\n- [ ] **M1-S1** 主线任务\n",
                    "docs/Roadmap-billing.md": (
                        "# Billing Roadmap\n\n"
                        "作用范围：`modules/billing`, `tests/billing`\n"
                        "默认验证命令：`python -c \"print('ok')\"`\n\n"
                        "- [ ] **B1-S1** 计费核心\n"
                    ),
                    "modules/auth/architecture.md": "# Auth Arch\n",
                    "modules/auth/Roadmap.md": (
                        "# Auth Roadmap\n\n"
                        "作用范围：`./`, `tests/auth`\n"
                        "默认验证命令：`python -c \"print('auth')\"`\n\n"
                        "- [x] **A1-S1** 已完成\n"
                        "- [ ] **A1-S2** 鉴权中间件\n"
                    ),
                    "modules/auth/auth.py": "x = 1\n",
                    "modules/billing/bill.py": "y = 1\n",
                    "tests/auth/test_auth.py": "assert True\n",
                    "tests/billing/test_bill.py": "assert True\n",
                    "node_modules/pkg/Roadmap.md": "# Ignored\n- [ ] **X1** skip\n",
                },
            )

            list_args = rr.build_arg_parser().parse_args(["--repo", str(repo), "--list-roadmaps"])
            rc, report = rr.run_roadmap_pipeline(list_args)
            self.assertEqual(rc, 0)
            self.assertEqual(report["overall_status"], "roadmaps_listed")
            by_path = {item["path"]: item for item in report["roadmaps"]}
            self.assertEqual(
                set(by_path.keys()),
                {"docs/Roadmap.md", "docs/Roadmap-billing.md", "modules/auth/Roadmap.md"},
            )
            self.assertEqual(by_path["docs/Roadmap.md"]["handoff_dir"], "docs/handoff")
            self.assertEqual(by_path["docs/Roadmap-billing.md"]["handoff_dir"], "docs/handoff/Roadmap-billing")
            self.assertEqual(by_path["modules/auth/Roadmap.md"]["handoff_dir"], "modules/auth/handoff")
            self.assertEqual(by_path["modules/auth/Roadmap.md"]["scope_paths"], ["modules/auth", "tests/auth"])

            # 绝对路径传入 --roadmap 且同目录有 architecture.md 不应报 missing_architecture_doc
            abs_auth_rm = str((repo / "modules" / "auth" / "Roadmap.md").resolve())
            lint_args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--roadmap", abs_auth_rm, "--lint"]
            )
            rc_lint, lint_report = rr.run_roadmap_pipeline(lint_args)
            self.assertEqual(rc_lint, 0)
            self.assertEqual(lint_report["overall_status"], "lint_passed")
            self.assertEqual(lint_report["roadmap"], "modules/auth/Roadmap.md")
            self.assertEqual(lint_report["handoff_dir"], "modules/auth/handoff")
            self.assertEqual(lint_report["scope_paths"], ["modules/auth", "tests/auth"])
            issue_codes = {i["code"] for i in lint_report["lint"]["issues"]}
            self.assertNotIn("missing_architecture_doc", issue_codes)

    def test_git_scoped_module_preserves_dirty_and_staged_out_of_scope_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "other/wip.py": "wip = 1\n",
                    "other/staged.py": "staged = 1\n",
                    "modules/auth/login.py": "v = 1\n",
                    "docs/roadmaps/auth.md": (
                        "# Auth Roadmap\n\n"
                        "默认验证命令：`python -c \"print('ok')\"`\n\n"
                        "- [ ] **A1-S1** 登录逻辑\n"
                        "- [ ] **A1-S2** 令牌刷新\n"
                    ),
                },
            )
            # 制造作用域外 3 种脏改动：已修改未暂存、已修改且已暂存、未追踪新文件
            (repo / "other" / "wip.py").write_text("wip = 2\n", encoding="utf-8")
            (repo / "other" / "staged.py").write_text("staged = 2\n", encoding="utf-8")
            _git(repo, "add", "--", "other/staged.py")
            (repo / "other" / "untracked.txt").write_text("my notes\n", encoding="utf-8")

            prompts_seen: list[str] = []

            def fake_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                prompts_seen.append(prompt)
                rm = r / "docs" / "roadmaps" / "auth.md"
                text = rm.read_text(encoding="utf-8")
                if "- [ ] **A1-S1**" in text:
                    (r / "modules" / "auth" / "login.py").write_text("v = 2\n", encoding="utf-8")
                    handoff_rel = "docs/roadmaps/handoff/auth/A1-S1-login.md"
                    hf = r / handoff_rel
                    hf.parent.mkdir(parents=True, exist_ok=True)
                    hf.write_text("A1-S1 handoff details " * 8, encoding="utf-8")
                    rm.write_text(text.replace("- [ ] **A1-S1**", "- [x] **A1-S1**"), encoding="utf-8")
                    payload = {
                        "status": "done",
                        "stage_id": "A1-S1",
                        "summary": "login done",
                        "handoff_doc": handoff_rel,
                        "changed_files": ["modules/auth/login.py", "docs/roadmaps/auth.md", handoff_rel],
                        "verify_commands": [{"cmd": "python -c \"print('ok')\"", "passed": True}],
                        "commit_message": "feat(auth): 完成登录逻辑",
                        "blocker_reason": "",
                    }
                else:
                    (r / "modules" / "auth" / "token.py").write_text("t = 1\n", encoding="utf-8")
                    handoff_rel = "docs/roadmaps/handoff/auth/A1-S2-token.md"
                    hf = r / handoff_rel
                    hf.parent.mkdir(parents=True, exist_ok=True)
                    hf.write_text("A1-S2 handoff details " * 8, encoding="utf-8")
                    rm.write_text(text.replace("- [ ] **A1-S2**", "- [x] **A1-S2**"), encoding="utf-8")
                    payload = {
                        "status": "done",
                        "stage_id": "A1-S2",
                        "summary": "token done",
                        "handoff_doc": handoff_rel,
                        "changed_files": ["modules/auth/token.py", "docs/roadmaps/auth.md", handoff_rel],
                        "verify_commands": [{"cmd": "python -c \"print('ok')\"", "passed": True}],
                        "commit_message": "feat(auth): 完成令牌刷新",
                        "blocker_reason": "",
                    }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            def fake_verify(r: Path, verify_cmd: str, timeout_sec: int = 600):
                return rr.ProcessResult(0, "ok", "", False, 0.05)

            args = rr.build_arg_parser().parse_args(
                [
                    "--repo",
                    str(repo),
                    "--roadmap",
                    "docs/roadmaps/auth.md",
                    "--scope",
                    "modules/auth",
                    "--max-stages",
                    "2",
                ]
            )
            rc, report = rr.run_roadmap_pipeline(args, agy_executor=fake_agy, verify_executor=fake_verify)
            self.assertEqual(rc, 0, report)
            self.assertEqual(report["overall_status"], "all_done")
            self.assertEqual(report["ignored_dirty_count"], 3)
            self.assertEqual(len(report["stages_committed"]), 2)
            self.assertIn("模块作用域隔离", prompts_seen[0])
            self.assertIn("docs/roadmaps/handoff/auth", prompts_seen[0])

            # 验证两次提交均未混入作用域外文件
            for rec in report["stages_committed"]:
                self.assertTrue(rec["committed"])
                committed_files = _git(repo, "show", "--name-only", "--format=", rec["commit_hash"]).splitlines()
                for cf in committed_files:
                    self.assertFalse(cf.startswith("other/"), f"Out-of-scope file leaked into commit: {cf}")

            # 验证作用域外 3 个脏改动（含已暂存状态）毫发无损
            status_after = _git(repo, "status", "--porcelain=v1", "-uall")
            self.assertIn("M  other/staged.py", status_after)
            self.assertIn(" M other/wip.py", status_after)
            self.assertIn("?? other/untracked.txt", status_after)
            self.assertEqual((repo / "other" / "wip.py").read_text(encoding="utf-8"), "wip = 2\n")
            self.assertEqual((repo / "other" / "staged.py").read_text(encoding="utf-8"), "staged = 2\n")
            self.assertEqual((repo / "other" / "untracked.txt").read_text(encoding="utf-8"), "my notes\n")

    def test_scope_gate_blocks_tampering_out_of_scope_dirty_file_and_header_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "other/wip.py": "v1\n",
                    "modules/auth/Roadmap.md": (
                        "# Auth\n\n"
                        "作用范围：`modules/auth`\n"
                        "默认验证命令：`python -c \"print(1)\"`\n\n"
                        "- [ ] **A1-S1** 阶段一\n"
                    ),
                    "modules/auth/a.py": "a = 1\n",
                },
            )
            (repo / "other" / "wip.py").write_text("v2_user_wip\n", encoding="utf-8")

            def tamper_out_of_scope_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                # Worker 越界修改了本就处于脏状态的 other/wip.py
                (r / "other" / "wip.py").write_text("v3_corrupted_by_worker\n", encoding="utf-8")
                (r / "modules" / "auth" / "a.py").write_text("a = 2\n", encoding="utf-8")
                hf = r / "modules" / "auth" / "handoff" / "A1-S1.md"
                hf.parent.mkdir(parents=True, exist_ok=True)
                hf.write_text("handoff content " * 10, encoding="utf-8")
                rm = r / "modules" / "auth" / "Roadmap.md"
                rm.write_text(rm.read_text(encoding="utf-8").replace("- [ ] **A1-S1**", "- [x] **A1-S1**"), encoding="utf-8")
                payload = {
                    "status": "done",
                    "stage_id": "A1-S1",
                    "summary": "done",
                    "handoff_doc": "modules/auth/handoff/A1-S1.md",
                    "changed_files": ["modules/auth/a.py"],
                    "verify_commands": [],
                    "commit_message": "feat(auth): a1",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--roadmap", "modules/auth/Roadmap.md", "--max-stages", "1"]
            )
            rc, report = rr.run_roadmap_pipeline(
                args,
                agy_executor=tamper_out_of_scope_agy,
                verify_executor=lambda r, c, t=600: rr.ProcessResult(0, "ok", "", False, 0.05),
            )
            self.assertEqual(rc, 1)
            self.assertIn("越权修改作用域外文件", report["stopped_reason"])
            self.assertIn("other/wip.py", report["stopped_reason"])

            # 恢复 other/wip.py 并测试篡改头部 作用范围: 被拦截
            (repo / "other" / "wip.py").write_text("v2_user_wip\n", encoding="utf-8")
            _git(repo, "checkout", "--", "modules/auth/a.py", "modules/auth/Roadmap.md")
            (repo / "modules" / "auth" / "handoff" / "A1-S1.md").unlink()

            def tamper_header_scope_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                (r / "modules" / "auth" / "a.py").write_text("a = 3\n", encoding="utf-8")
                hf = r / "modules" / "auth" / "handoff" / "A1-S1.md"
                hf.parent.mkdir(parents=True, exist_ok=True)
                hf.write_text("handoff content " * 10, encoding="utf-8")
                rm = r / "modules" / "auth" / "Roadmap.md"
                text = rm.read_text(encoding="utf-8")
                text = text.replace("作用范围：`modules/auth`", "作用范围：`modules/auth`, `other`")
                text = text.replace("- [ ] **A1-S1**", "- [x] **A1-S1**")
                rm.write_text(text, encoding="utf-8")
                payload = {
                    "status": "done",
                    "stage_id": "A1-S1",
                    "summary": "done",
                    "handoff_doc": "modules/auth/handoff/A1-S1.md",
                    "changed_files": ["modules/auth/a.py"],
                    "verify_commands": [],
                    "commit_message": "feat(auth): a1",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            rc2, report2 = rr.run_roadmap_pipeline(
                args,
                agy_executor=tamper_header_scope_agy,
                verify_executor=lambda r, c, t=600: rr.ProcessResult(0, "ok", "", False, 0.05),
            )
            self.assertEqual(rc2, 1)
            self.assertIn("头部作用范围被篡改", report2["stopped_reason"])

    def test_svn_repo_multi_stage_no_commit_with_dirty_other_module_and_batch2_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wc_root = Path(tmp) / "svn_proj"
            (wc_root / ".svn").mkdir(parents=True)
            base_files = {
                "other/legacy.cs": "// old\n",
                "modules/inv/item.py": "item = 1\n",
                "modules/inv/Roadmap.md": (
                    "# Inventory Roadmap\n\n"
                    "作用范围：`modules/inv`\n"
                    "默认验证命令：`python -c \"print('inv')\"`\n\n"
                    "- [ ] **I1-S1** 道具模型\n"
                    "- [ ] **I1-S2** 背包容器\n"
                    "- [ ] **I1-S3** 叠加规则\n"
                ),
            }
            for rel, content in base_files.items():
                p = wc_root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")

            # 作用域外已有未提交修改和未版本控制文件
            (wc_root / "other" / "legacy.cs").write_text("// user wip in other module\n", encoding="utf-8")
            (wc_root / "other" / "scratch.tmp").write_text("temp\n", encoding="utf-8")

            rev_box = ["501"]
            fake_svn, svn_calls = _make_fake_svn(wc_root, base_files, revision_box=rev_box)
            prompts_seen: list[str] = []

            def fake_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                prompts_seen.append(prompt)
                rm = r / "modules" / "inv" / "Roadmap.md"
                text = rm.read_text(encoding="utf-8")
                if "- [ ] **I1-S1**" in text:
                    (r / "modules" / "inv" / "item.py").write_text("item = 2\n", encoding="utf-8")
                    hf_rel = "modules/inv/handoff/I1-S1-item.md"
                    (r / hf_rel).parent.mkdir(parents=True, exist_ok=True)
                    (r / hf_rel).write_text("I1-S1 handoff details " * 8, encoding="utf-8")
                    rm.write_text(text.replace("- [ ] **I1-S1**", "- [x] **I1-S1**"), encoding="utf-8")
                    sid, msg = "I1-S1", "feat(inv): 实现道具模型"
                elif "- [ ] **I1-S2**" in text:
                    (r / "modules" / "inv" / "bag.py").write_text("bag = []\n", encoding="utf-8")
                    hf_rel = "modules/inv/handoff/I1-S2-bag.md"
                    (r / hf_rel).write_text("I1-S2 handoff details " * 8, encoding="utf-8")
                    rm.write_text(text.replace("- [ ] **I1-S2**", "- [x] **I1-S2**"), encoding="utf-8")
                    sid, msg = "I1-S2", "feat(inv): 实现背包容器"
                else:
                    (r / "modules" / "inv" / "stack.py").write_text("stack = 99\n", encoding="utf-8")
                    hf_rel = "modules/inv/handoff/I1-S3-stack.md"
                    (r / hf_rel).write_text("I1-S3 handoff details " * 8, encoding="utf-8")
                    rm.write_text(text.replace("- [ ] **I1-S3**", "- [x] **I1-S3**"), encoding="utf-8")
                    sid, msg = "I1-S3", "feat(inv): 实现叠加规则"
                payload = {
                    "status": "done",
                    "stage_id": sid,
                    "summary": f"{sid} finished",
                    "handoff_doc": hf_rel,
                    "changed_files": [hf_rel],
                    "verify_commands": [{"cmd": "python -c \"print('inv')\"", "passed": True}],
                    "commit_message": msg,
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            with mock.patch.object(rr, "run_svn", side_effect=fake_svn):
                # 第 1 批推进 2 个阶段（自动检测 SVN，不执行 svn commit，隔离 other/ 脏文件）
                args1 = rr.build_arg_parser().parse_args(
                    [
                        "--repo",
                        str(wc_root),
                        "--roadmap",
                        "modules/inv/Roadmap.md",
                        "--max-stages",
                        "2",
                    ]
                )
                rc1, rep1 = rr.run_roadmap_pipeline(
                    args1,
                    agy_executor=fake_agy,
                    verify_executor=lambda r, c, t=600: rr.ProcessResult(0, "ok", "", False, 0.05),
                )
                self.assertEqual(rc1, 0, rep1)
                self.assertEqual(rep1["vcs"], "svn")
                self.assertFalse(rep1["commit_enabled"])
                self.assertEqual(rep1["overall_status"], "max_stages_reached")
                self.assertEqual(rep1["ignored_dirty_count"], 2)
                self.assertEqual(len(rep1["stages_committed"]), 2)
                self.assertFalse(rep1["stages_committed"][0]["committed"])
                self.assertFalse(rep1["stages_committed"][1]["committed"])
                # Stage 2 的差分不应包含 Stage 1 的交接文档或作用域外文件
                s2_files = set(rep1["stages_committed"][1]["changed_files"])
                self.assertIn("modules/inv/bag.py", s2_files)
                self.assertIn("modules/inv/handoff/I1-S2-bag.md", s2_files)
                self.assertNotIn("modules/inv/handoff/I1-S1-item.md", s2_files)
                self.assertNotIn("other/legacy.cs", s2_files)
                # 确认从未调用 svn commit 且未在 .svn 中创建锁文件
                self.assertFalse(any(c and c[0] == "commit" for c in svn_calls))
                self.assertEqual(list((wc_root / ".svn").iterdir()), [])
                self.assertIn("SVN", prompts_seen[0])
                self.assertIn("svn commit", prompts_seen[0])

                # 第 2 批直接 --resume-dirty 续跑 I1-S3（此时 I1-S1/I1-S2 在本地未提交）
                args2 = rr.build_arg_parser().parse_args(
                    [
                        "--repo",
                        str(wc_root),
                        "--roadmap",
                        "modules/inv/Roadmap.md",
                        "--max-stages",
                        "2",
                        "--resume-dirty",
                    ]
                )
                rc2, rep2 = rr.run_roadmap_pipeline(
                    args2,
                    agy_executor=fake_agy,
                    verify_executor=lambda r, c, t=600: rr.ProcessResult(0, "ok", "", False, 0.05),
                )
                self.assertEqual(rc2, 0, rep2)
                self.assertEqual(rep2["overall_status"], "all_done")
                self.assertEqual(len(rep2["stages_committed"]), 1)
                self.assertEqual(rep2["stages_committed"][0]["stage_id"], "I1-S3")

                # 也支持直接把 --repo 指向 SVN 子目录（modules/inv）做 --lint
                sub_lint_args = rr.build_arg_parser().parse_args(
                    ["--repo", str(wc_root / "modules" / "inv"), "--roadmap", "Roadmap.md", "--lint"]
                )
                rc_sub, rep_sub = rr.run_roadmap_pipeline(sub_lint_args)
                self.assertEqual(rc_sub, 0, rep_sub)
                self.assertEqual(rep_sub["vcs"], "svn")
                self.assertEqual(rep_sub["overall_status"], "lint_passed")

    def test_svn_blocks_out_of_scope_tamper_and_revision_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wc_root = Path(tmp) / "svn_proj"
            (wc_root / ".svn").mkdir(parents=True)
            base_files = {
                "other/a.txt": "base\n",
                "mod/Roadmap.md": "# Mod\n\n作用范围：`mod`\n\n- [ ] **M1-S1** 阶段一\n",
                "mod/code.py": "x = 1\n",
            }
            for rel, content in base_files.items():
                p = wc_root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            (wc_root / "other" / "a.txt").write_text("dirty_before\n", encoding="utf-8")

            rev_box = ["200"]
            fake_svn, _ = _make_fake_svn(wc_root, base_files, revision_box=rev_box)

            def svn_update_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                # 模拟 Worker 违规执行了 svn update 导致 revision 变化
                rev_box[0] = "205"
                payload = {
                    "status": "done",
                    "stage_id": "M1-S1",
                    "summary": "done",
                    "handoff_doc": "mod/handoff/M1-S1.md",
                    "changed_files": ["mod/code.py"],
                    "verify_commands": [],
                    "commit_message": "feat(mod): m1",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            with mock.patch.object(rr, "run_svn", side_effect=fake_svn):
                args = rr.build_arg_parser().parse_args(
                    ["--repo", str(wc_root), "--roadmap", "mod/Roadmap.md", "--max-stages", "1"]
                )
                rc, rep = rr.run_roadmap_pipeline(
                    args,
                    agy_executor=svn_update_agy,
                    verify_executor=lambda r, c, t=600: rr.ProcessResult(0, "ok", "", False, 0.05),
                )
                self.assertEqual(rc, 1)
                self.assertIn("SVN 工作副本基线版本/URL", rep["stopped_reason"])

    def test_git_no_commit_mode_progresses_without_committing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "docs/Roadmap.md": "# R\n\n- [ ] **S1** 阶段一\n- [ ] **S2** 阶段二\n",
                    "src/a.py": "a = 1\n",
                },
            )
            head_before = _git(repo, "rev-parse", "HEAD")

            def fake_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                rm = r / "docs" / "Roadmap.md"
                text = rm.read_text(encoding="utf-8")
                if "- [ ] **S1**" in text:
                    (r / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
                    hf_rel = "docs/handoff/S1.md"
                    (r / hf_rel).parent.mkdir(parents=True, exist_ok=True)
                    (r / hf_rel).write_text("S1 handoff details " * 8, encoding="utf-8")
                    rm.write_text(text.replace("- [ ] **S1**", "- [x] **S1**"), encoding="utf-8")
                    sid = "S1"
                else:
                    (r / "src" / "b.py").write_text("b = 1\n", encoding="utf-8")
                    hf_rel = "docs/handoff/S2.md"
                    (r / hf_rel).write_text("S2 handoff details " * 8, encoding="utf-8")
                    rm.write_text(text.replace("- [ ] **S2**", "- [x] **S2**"), encoding="utf-8")
                    sid = "S2"
                payload = {
                    "status": "done",
                    "stage_id": sid,
                    "summary": f"{sid} done",
                    "handoff_doc": hf_rel,
                    "changed_files": [hf_rel],
                    "verify_commands": [],
                    "commit_message": f"feat: {sid}",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--no-commit", "--max-stages", "2"]
            )
            rc, rep = rr.run_roadmap_pipeline(
                args,
                agy_executor=fake_agy,
                verify_executor=lambda r, c, t=600: rr.ProcessResult(0, "ok", "", False, 0.05),
            )
            self.assertEqual(rc, 0, rep)
            self.assertEqual(rep["overall_status"], "all_done")
            self.assertFalse(rep["commit_enabled"])
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), head_before)
            self.assertEqual(len(rep["stages_committed"]), 2)
            self.assertIn("src/a.py", rep["touched_files"])
            self.assertIn("src/b.py", rep["touched_files"])

    def test_p0_resume_dirty_rejects_worktree_header_scope_conflict_with_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "docs/Roadmap.md": "# R\n\n作用范围：`modules/a`\n\n- [ ] **A1** 阶段一\n",
                    "modules/a/a.py": "a = 1\n",
                    "modules/b/user.py": "b = 1\n",
                },
            )
            # 工作区临时把作用域扩大到 modules/b，且 modules/b/user.py 有用户未提交改动
            (repo / "docs" / "Roadmap.md").write_text(
                "# R\n\n作用范围：`modules/a`, `modules/b`\n\n- [ ] **A1** 阶段一\n",
                encoding="utf-8",
            )
            (repo / "modules" / "b" / "user.py").write_text("b = user_wip\n", encoding="utf-8")

            worker_called = False

            def should_not_run(*_a, **_kw):
                nonlocal worker_called
                worker_called = True
                return rr.ProcessResult(0, "{}", "", False, 0.01)

            args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--resume-dirty", "--max-stages", "1"]
            )
            rc, rep = rr.run_roadmap_pipeline(args, agy_executor=should_not_run)
            self.assertEqual(rc, 1)
            self.assertFalse(worker_called)
            self.assertIn("头部安全元数据", rep["stopped_reason"])
            self.assertIn("作用范围", rep["stopped_reason"])

    def test_p1_handoff_dir_priority_header_beats_config_and_list_roadmaps_reflects_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    ".roadmap-runner.json": json.dumps({
                        "scope_paths": ["modules/default"],
                        "handoff_dir": "cfg_handoff",
                    }),
                    "docs/Roadmap-header.md": (
                        "# H\n\n交接目录：`hdr_handoff`\n\n- [ ] **H1** 阶段一\n"
                    ),
                    "docs/Roadmap-plain.md": "# P\n\n- [ ] **P1** 阶段一\n",
                },
            )
            lint_args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--roadmap", "docs/Roadmap-header.md", "--lint"]
            )
            rc, rep = rr.run_roadmap_pipeline(lint_args)
            self.assertEqual(rc, 0, rep)
            self.assertEqual(rep["handoff_dir"], "hdr_handoff")

            cli_args = rr.build_arg_parser().parse_args(
                [
                    "--repo",
                    str(repo),
                    "--roadmap",
                    "docs/Roadmap-header.md",
                    "--handoff-dir",
                    "cli_handoff",
                    "--lint",
                ]
            )
            rc2, rep2 = rr.run_roadmap_pipeline(cli_args)
            self.assertEqual(rc2, 0, rep2)
            self.assertEqual(rep2["handoff_dir"], "cli_handoff")

            list_args = rr.build_arg_parser().parse_args(["--repo", str(repo), "--list-roadmaps"])
            rc3, rep3 = rr.run_roadmap_pipeline(list_args)
            self.assertEqual(rc3, 0, rep3)
            by_path = {item["path"]: item for item in rep3["roadmaps"]}
            self.assertEqual(by_path["docs/Roadmap-header.md"]["handoff_dir"], "hdr_handoff")
            self.assertEqual(by_path["docs/Roadmap-plain.md"]["handoff_dir"], "cfg_handoff")
            self.assertEqual(by_path["docs/Roadmap-plain.md"]["scope_paths"], ["modules/default"])

    def test_p1_handoff_must_be_inside_target_handoff_dir_and_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "modules/a/Roadmap.md": "# A\n\n作用范围：`modules/a`\n\n- [ ] **A1** 阶段一\n",
                    "modules/a/README.md": "readme\n",
                },
            )

            def bad_handoff_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                (r / "modules" / "a" / "README.md").write_text("pretend handoff " * 12, encoding="utf-8")
                rm = r / "modules" / "a" / "Roadmap.md"
                rm.write_text(rm.read_text(encoding="utf-8").replace("- [ ] **A1**", "- [x] **A1**"), encoding="utf-8")
                payload = {
                    "status": "done",
                    "stage_id": "A1",
                    "summary": "done",
                    "handoff_doc": "modules/a/README.md",
                    "changed_files": ["modules/a/README.md"],
                    "verify_commands": [],
                    "commit_message": "feat(a): a1",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--roadmap", "modules/a/Roadmap.md", "--max-stages", "1"]
            )
            rc, rep = rr.run_roadmap_pipeline(args, agy_executor=bad_handoff_agy)
            self.assertEqual(rc, 1)
            self.assertIn("交接文档必须直接位于目标交接目录", rep["stopped_reason"])

    def test_p1_git_snapshot_detects_mm_index_replacement_and_literal_pathspec_brackets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "other/mm.py": "A\n",
                    "other/a.py": "other_a_v1\n",
                    "modules/m/Roadmap.md": "# M\n\n作用范围：`modules/m`\n\n- [ ] **M1** 阶段一\n",
                    "modules/m/[a].py": "bracket_v1\n",
                    "modules/m/a.py": "plain_a_v1\n",
                },
            )
            # 1) 构造作用域外 MM 文件（HEAD=A, index=B, worktree=C）
            (repo / "other" / "mm.py").write_text("B\n", encoding="utf-8")
            _git(repo, "add", "--", "other/mm.py")
            (repo / "other" / "mm.py").write_text("C\n", encoding="utf-8")

            def replace_index_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                # Worker 隐蔽替换 index B -> D 后恢复工作区磁盘内容为 C（状态仍为 MM）
                (r / "other" / "mm.py").write_text("D\n", encoding="utf-8")
                _git(r, "add", "--", "other/mm.py")
                (r / "other" / "mm.py").write_text("C\n", encoding="utf-8")
                (r / "modules" / "m" / "[a].py").write_text("bracket_v2\n", encoding="utf-8")
                hf = r / "modules" / "m" / "handoff" / "M1.md"
                hf.parent.mkdir(parents=True, exist_ok=True)
                hf.write_text("M1 handoff " * 12, encoding="utf-8")
                rm = r / "modules" / "m" / "Roadmap.md"
                rm.write_text(rm.read_text(encoding="utf-8").replace("- [ ] **M1**", "- [x] **M1**"), encoding="utf-8")
                payload = {
                    "status": "done",
                    "stage_id": "M1",
                    "summary": "done",
                    "handoff_doc": "modules/m/handoff/M1.md",
                    "changed_files": ["modules/m/[a].py"],
                    "verify_commands": [],
                    "commit_message": "feat(m): m1",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            args = rr.build_arg_parser().parse_args(
                ["--repo", str(repo), "--roadmap", "modules/m/Roadmap.md", "--max-stages", "1"]
            )
            rc, rep = rr.run_roadmap_pipeline(args, agy_executor=replace_index_agy)
            self.assertEqual(rc, 1)
            self.assertIn("越权修改作用域外文件", rep["stopped_reason"])
            self.assertIn("other/mm.py", rep["stopped_reason"])

            # 2) 验证字面量 pathspec：含方括号文件名 modules/m/[a].py 定向提交不得误匹配 modules/m/a.py
            _git(repo, "checkout", "--", "modules/m/[a].py", "modules/m/Roadmap.md")
            (repo / "modules" / "m" / "handoff" / "M1.md").unlink()
            (repo / "modules" / "m" / "a.py").write_text("plain_a_v2\n", encoding="utf-8")
            # 仅把 modules/m/[a].py 纳入 scoped_files，确认 modules/m/a.py 不会被 glob [a] 误提交
            (repo / "modules" / "m" / "[a].py").write_text("bracket_v3\n", encoding="utf-8")
            short_hash, _ = rr.commit_stage_changes(
                repo,
                "feat(m): bracket only",
                "M1",
                "modules/m/handoff/M1.md",
                scoped_files=["modules/m/[a].py"],
                has_head=True,
            )
            committed = _git(repo, "show", "--name-only", "--format=", short_hash).splitlines()
            self.assertEqual(committed, ["modules/m/[a].py"])
            self.assertIn("modules/m/a.py", rr.get_git_status_map(repo))
            self.assertEqual(rr.get_git_status_map(repo)["modules/m/a.py"], " M")

    def test_p1_malformed_scope_header_fails_closed_instead_of_full_repo_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(
                repo,
                {
                    "docs/Roadmap.md": "# R\n\n作用范围：modules/a\n\n- [ ] **S1** 阶段一\n",
                },
            )
            args = rr.build_arg_parser().parse_args(["--repo", str(repo), "--dry-run"])
            rc, rep = rr.run_roadmap_pipeline(args)
            self.assertEqual(rc, 1)
            self.assertIn("拒绝启动", rep["stopped_reason"])

    def test_p1_svn_prop_tamper_partial_rev_drift_cap_fail_closed_and_report_wc_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wc_root = Path(tmp) / "svn_wc"
            (wc_root / ".svn").mkdir(parents=True)
            base_files = {
                "other/p.txt": "base\n",
                "modules/a/Roadmap.md": "# A\n\n作用范围：`modules/a`\n\n- [ ] **A1** 阶段一\n",
                "modules/a/x.py": "x = 1\n",
            }
            for rel, content in base_files.items():
                p = wc_root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")

            # 1) 作用域外已有 props=modified，Worker 二次篡改属性值必须被 proplist 哈希捕获
            prop_map = {"other/p.txt": {"custom:tag": "v1"}}
            tgt_revs = {".": "100", "modules/a": "100", "modules/a/Roadmap.md": "100"}
            fake_svn, _ = _make_fake_svn(wc_root, base_files, target_revisions=tgt_revs, prop_map=prop_map)

            def tamper_prop_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                prop_map["other/p.txt"]["custom:tag"] = "v2_tampered"
                (r / "modules" / "a" / "x.py").write_text("x = 2\n", encoding="utf-8")
                hf = r / "modules" / "a" / "handoff" / "A1.md"
                hf.parent.mkdir(parents=True, exist_ok=True)
                hf.write_text("A1 handoff " * 12, encoding="utf-8")
                rm = r / "modules" / "a" / "Roadmap.md"
                rm.write_text(rm.read_text(encoding="utf-8").replace("- [ ] **A1**", "- [x] **A1**"), encoding="utf-8")
                payload = {
                    "status": "done",
                    "stage_id": "A1",
                    "summary": "done",
                    "handoff_doc": "modules/a/handoff/A1.md",
                    "changed_files": ["modules/a/x.py"],
                    "verify_commands": [],
                    "commit_message": "feat(a): a1",
                    "blocker_reason": "",
                }
                return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

            with mock.patch.object(rr, "run_svn", side_effect=fake_svn):
                args = rr.build_arg_parser().parse_args(
                    ["--repo", str(wc_root), "--roadmap", "modules/a/Roadmap.md", "--max-stages", "1"]
                )
                rc, rep = rr.run_roadmap_pipeline(args, agy_executor=tamper_prop_agy)
                self.assertEqual(rc, 1)
                self.assertIn("越权修改作用域外文件", rep["stopped_reason"])
                self.assertIn("other/p.txt", rep["stopped_reason"])

                # 2) 局部子目录 revision 漂移（入口 . 仍为 100，仅 modules/a 变为 105）
                prop_map["other/p.txt"]["custom:tag"] = "v1"
                (wc_root / "modules" / "a" / "x.py").write_text("x = 1\n", encoding="utf-8")
                (wc_root / "modules" / "a" / "Roadmap.md").write_text(base_files["modules/a/Roadmap.md"], encoding="utf-8")
                (wc_root / "modules" / "a" / "handoff" / "A1.md").unlink()
                (wc_root / "modules" / "a" / "handoff").rmdir()

                def partial_update_agy(r: Path, cmd: list[str], prompt: str, timeout_sec: int, env: dict[str, str]):
                    tgt_revs["modules/a"] = "105"
                    payload = {
                        "status": "done",
                        "stage_id": "A1",
                        "summary": "done",
                        "handoff_doc": "modules/a/handoff/A1.md",
                        "changed_files": [],
                        "verify_commands": [],
                        "commit_message": "feat(a): a1",
                        "blocker_reason": "",
                    }
                    return rr.ProcessResult(0, json.dumps(payload), "", False, 0.1)

                rc2, rep2 = rr.run_roadmap_pipeline(args, agy_executor=partial_update_agy)
                self.assertEqual(rc2, 1)
                self.assertIn("SVN 工作副本基线版本/URL", rep2["stopped_reason"])

                # 3) 超上限未版本控制目录必须 fail-closed 报错
                tgt_revs["modules/a"] = "100"
                big_dir = wc_root / "other" / "big_cache"
                big_dir.mkdir(parents=True)
                for idx in range(5):
                    (big_dir / f"f{idx}.txt").write_text("x", encoding="utf-8")
                with mock.patch.object(rr, "UNVERSIONED_OUT_OF_SCOPE_DIR_CAP", 3):
                    rc3, rep3 = rr.run_roadmap_pipeline(args, agy_executor=partial_update_agy)
                self.assertEqual(rc3, 1)
                self.assertIn("未版本控制文件的目录", rep3["stopped_reason"])

                # 4) SVN 子目录运行时 --report-json 写入同工作副本兄弟目录必须被拦截
                sibling_report = wc_root / "modules" / "b" / "leaked.json"
                sub_rc = rr.main([
                    "--repo",
                    str(wc_root / "modules" / "a"),
                    "--roadmap",
                    "Roadmap.md",
                    "--lint",
                    "--report-json",
                    str(sibling_report),
                ])
                self.assertEqual(sub_rc, 0)
                self.assertFalse(sibling_report.exists())

    def test_p2_handoff_collision_nested_scope_and_windows_case_compare(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            hd_space = rr.resolve_handoff_dir(repo, "docs/Roadmap A.md")
            hd_dash = rr.resolve_handoff_dir(repo, "docs/Roadmap-A.md")
            self.assertNotEqual(hd_space, hd_dash)
            self.assertEqual(hd_dash, "docs/handoff/Roadmap-A")

            # docs/Roadmap.md 的 docs/handoff 不得授权改写子目录 docs/handoff/Roadmap-B/old.md
            self.assertTrue(
                rr.is_path_in_effective_scope("docs/handoff/M1-S1.md", ["src"], "docs/Roadmap.md", "docs/handoff")
            )
            self.assertFalse(
                rr.is_path_in_effective_scope(
                    "docs/handoff/Roadmap-B/old.md", ["src"], "docs/Roadmap.md", "docs/handoff"
                )
            )
            # strasse 不应因 Unicode casefold 误匹配 straße
            self.assertFalse(rr.is_path_within_prefixes("strasse/x", ["straße"]))

    def test_r2_fail_closed_head_read_svn_info_mixed_bare_scope_and_early_report_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) Git: HEAD 追踪的 Roadmap 读取失败必须 fail-closed
            git_repo = root / "git_repo"
            git_repo.mkdir()
            _init_git_repo(git_repo, {"docs/Roadmap.md": "# R\n\n- [ ] **S1** 阶段一\n"})
            real_run_git = rr.run_git

            def failing_show(repo: Path, args: list[str], *a, **kw):
                if args and args[0] == "show":
                    return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: corrupt object")
                return real_run_git(repo, args, *a, **kw)

            with mock.patch.object(rr, "run_git", side_effect=failing_show):
                with self.assertRaises(RuntimeError):
                    rr._read_head_roadmap_strict(git_repo, "docs/Roadmap.md")

            # 2) SVN: 目标路径 svn info 非零且非 unversioned 必须 fail-closed
            svn_wc = root / "svn_wc"
            (svn_wc / ".svn").mkdir(parents=True)
            (svn_wc / "mod").mkdir(parents=True)
            (svn_wc / "mod" / "Roadmap.md").write_text("# M\n- [ ] **M1** x\n", encoding="utf-8")
            vcs = rr.VcsInfo(vcs_type="svn", root=svn_wc, wc_root=svn_wc)

            def failing_target_svn(repo: Path, args: list[str], *, svn_bin: str = "svn", timeout: int = 120):
                if "--" in args:
                    return subprocess.CompletedProcess([svn_bin, *args], 1, "", "svn: E155036: working copy locked")
                xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<info><entry kind="dir" path="." revision="10">'
                    "<url>https://svn.example.com/trunk</url>"
                    "<relative-url>^/trunk</relative-url>"
                    f"<wc-info><wcroot-abspath>{escape(str(svn_wc.resolve()))}</wcroot-abspath></wc-info>"
                    "</entry></info>"
                )
                return subprocess.CompletedProcess([svn_bin, *args], 0, xml, "")

            with mock.patch.object(rr, "run_svn", side_effect=failing_target_svn):
                with self.assertRaises(RuntimeError):
                    rr.get_vcs_head_state(vcs, targets=["mod/Roadmap.md"])

            # 3) 头部混合裸路径（`a`, b）与重复声明行必须拒绝，且 straße/strasse 去重不折叠
            rm_path = git_repo / "docs" / "Roadmap.md"
            with self.assertRaises(ValueError):
                rr._validate_roadmap_header_contracts(
                    git_repo, rm_path, "作用范围：`a`, b\n- [ ] **S1** x\n", "docs/Roadmap.md"
                )
            with self.assertRaises(ValueError):
                rr._validate_roadmap_header_contracts(
                    git_repo, rm_path, "作用范围：`a`\n作用范围：`b`\n- [ ] **S1** x\n", "docs/Roadmap.md"
                )
            _, valid_de, invalid_de = rr._extract_header_scope_paths(
                git_repo, rm_path, "作用范围：`straße`, `strasse`\n- [ ] **S1** x\n"
            )
            self.assertEqual(invalid_de, [])
            self.assertEqual(valid_de, ["straße", "strasse"])

            # 4) SVN 子目录配置加载提前失败时，--report-json 写入同工作副本兄弟目录仍被拦截
            sub_a = svn_wc / "modules" / "a"
            sub_b = svn_wc / "modules" / "b"
            sub_a.mkdir(parents=True)
            sub_b.mkdir(parents=True)
            (sub_a / ".roadmap-runner.json").write_text("{bad json", encoding="utf-8")
            leaked_report = sub_b / "early-leaked.json"
            rc_early = rr.main(["--repo", str(sub_a), "--report-json", str(leaked_report)])
            self.assertEqual(rc_early, 1)
            self.assertFalse(leaked_report.exists())

            # 5) POSIX 下 _normalize_vcs_path 不改写字面反斜杠
            with mock.patch.object(rr.os, "name", "posix"):
                self.assertEqual(rr._normalize_vcs_path("src\\other"), "src\\other")


if __name__ == "__main__":
    unittest.main()
