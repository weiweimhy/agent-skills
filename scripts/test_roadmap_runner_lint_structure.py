import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNNER_SCRIPT = REPO_ROOT / "roadmap-runner" / "scripts" / "run_roadmap.py"
ROADMAP_TEMPLATE = REPO_ROOT / "roadmap-runner" / "templates" / "roadmap_template.md"

spec = importlib.util.spec_from_file_location("run_roadmap", RUNNER_SCRIPT)
assert spec is not None and spec.loader is not None
rr = importlib.util.module_from_spec(spec)
sys.modules["run_roadmap"] = rr
spec.loader.exec_module(rr)


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _issue_codes(result: dict, severity: str | None = None) -> list[str]:
    return [
        item["code"]
        for item in result["issues"]
        if severity is None or item["severity"] == severity
    ]


class TestRoadmapLintStructure(unittest.TestCase):
    def test_lightweight_single_file_two_stages_no_structure_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **S1** 补齐参数校验\n"
                        "- [ ] **S2** 更新错误码映射\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertNotIn("no_spec_coverage", _issue_codes(result))
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(result))

    def test_detail_heavy_exact_threshold_30_vs_31_and_line_number(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            lines_30 = "\n".join(f"  - 实现细则 {i}" for i in range(1, 31))
            lines_31 = "\n".join(f"  - 实现细则 {i}" for i in range(1, 32))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/R30.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 存储层迁移改造\n"
                        f"{lines_30}\n"
                    ),
                    "docs/R31.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 存储层迁移改造\n"
                        f"{lines_31}\n"
                    ),
                },
            )
            res_30 = rr.lint_roadmap(repo, repo / "docs" / "R30.md")
            self.assertEqual(res_30["error_count"], 0)
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(res_30))

            res_31 = rr.lint_roadmap(repo, repo / "docs" / "R31.md")
            self.assertEqual(res_31["error_count"], 0)
            self.assertNotIn("no_spec_coverage", _issue_codes(res_31))
            heavy_issues = [i for i in res_31["issues"] if i["code"] == "roadmap_detail_heavy"]
            self.assertEqual(len(heavy_issues), 1)
            self.assertEqual(heavy_issues[0]["severity"], "warning")
            self.assertEqual(heavy_issues[0]["line"], 5)

    def test_complex_single_stage_with_spec_does_not_warn_detail_heavy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            detail_lines = "\n".join(f"  - 补充说明 {i}" for i in range(1, 36))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/specs/storage.md": "# Storage Spec\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 存储层迁移改造 | Spec: [存储 Spec](specs/storage.md)\n"
                        f"{detail_lines}\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(result))

    def test_long_plan_stage_without_spec_warns_detail_heavy_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            detail_lines = "\n".join(f"  - 方案细节 {i}" for i in range(1, 33))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-P1** [PLAN] 调研存储方案\n"
                        f"{detail_lines}\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertNotIn("no_spec_coverage", _issue_codes(result))
            self.assertEqual(_issue_codes(result, "warning").count("roadmap_detail_heavy"), 1)

    def test_three_pending_non_plan_stages_without_spec_warns_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 模块 A\n"
                        "- [ ] **M1-S2** 模块 B\n"
                        "- [ ] **M1-S3** 模块 C\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertEqual(_issue_codes(result, "warning").count("no_spec_coverage"), 1)
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(result))

    def test_shared_module_spec_across_stages_produces_no_structure_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/specs/auth.md": "# Auth Module Spec\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 登录接口 | Spec: [认证模块](specs/auth.md)\n"
                        "- [ ] **M1-S2** Token 刷新 | Spec: [认证模块](specs/auth.md)\n"
                        "- [ ] **M1-S3** 权限拦截器 | Spec: [认证模块](specs/auth.md)\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertEqual(result["warning_count"], 0)

    def test_pure_plan_stages_do_not_warn_no_spec_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-P1** [PLAN] 调研认证方案\n"
                        "- [ ] **M2-P1** [PLAN] 调研缓存方案\n"
                        "- [ ] **M3-P1** [PLAN] 调研监控方案\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertNotIn("no_spec_coverage", _issue_codes(result))

    def test_many_done_blocked_and_cancelled_stages_with_history_do_not_warn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            history = "\n".join(f"  - 历史记录 {i}" for i in range(1, 36))
            done_blocks = "\n".join(
                f"- [x] **M0-S{idx}** 已完成阶段 {idx}\n{history}" for idx in range(1, 5)
            )
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        f"{done_blocks}\n"
                        "- [-] **M0-S9** 已取消阶段\n"
                        f"{history}\n"
                        "- [ ] **M1-S1** 收尾优化\n"
                        "- [ ] **M1-S2** 文档补齐\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertNotIn("no_spec_coverage", _issue_codes(result))
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(result))

    def test_multiline_html_comment_does_not_trigger_detail_heavy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            comment_body = "\n".join(f"注释说明行 {i}" for i in range(1, 36))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 轻量阶段\n"
                        "<!--\n"
                        f"{comment_body}\n"
                        "-->\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(result))

    def test_fenced_code_block_lines_inside_stage_still_count_toward_detail_heavy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            code_body = "\n".join(f"print({i})" for i in range(1, 32))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 嵌入大段代码示例的阶段\n"
                        "```python\n"
                        f"{code_body}\n"
                        "```\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertEqual(_issue_codes(result, "warning").count("roadmap_detail_heavy"), 1)

    def test_atx_and_setext_headings_truncate_stage_body_accurately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            stage_30 = "\n".join(f"  - 说明 {i}" for i in range(1, 31))
            manual_lines = "\n".join(f"- 人工核对项 {i}" for i in range(1, 40))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/ATX.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 轻量阶段\n"
                        f"{stage_30}\n\n"
                        "## 人工验收 / 非自动项\n\n"
                        f"{manual_lines}\n"
                    ),
                    "docs/SetextEq.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 轻量阶段\n"
                        f"{stage_30}\n\n"
                        "人工验收\n"
                        "========\n\n"
                        f"{manual_lines}\n"
                    ),
                    "docs/SetextDash.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 轻量阶段\n"
                        f"{stage_30}\n\n"
                        "人工验收\n"
                        "--------\n\n"
                        f"{manual_lines}\n"
                    ),
                },
            )
            for name in ("ATX.md", "SetextEq.md", "SetextDash.md"):
                result = rr.lint_roadmap(repo, repo / "docs" / name)
                self.assertEqual(result["error_count"], 0, f"{name}: {result['issues']}")
                self.assertNotIn("roadmap_detail_heavy", _issue_codes(result), name)

    def test_single_char_markdown_link_list_item_does_not_truncate_stage_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            detail_lines = "\n".join(f"  - 实现细则 {i}" for i in range(1, 32))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 实现功能\n"
                        "  - [a](specs/ref.md)\n"
                        f"{detail_lines}\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 0)
            self.assertEqual(_issue_codes(result, "warning").count("roadmap_detail_heavy"), 1)

    def test_blocked_and_malformed_stages_truncate_previous_stage_and_preserve_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            after_lines = "\n".join(f"  - 后续备注 {i}" for i in range(1, 36))
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Blocked.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 轻量阶段\n"
                        "- [!] **M1-S2** 阻塞阶段\n"
                        f"{after_lines}\n"
                    ),
                    "docs/Malformed.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 轻量阶段\n"
                        "* [ ] **M1-S2** 错误列表符阶段\n"
                        f"{after_lines}\n"
                    ),
                },
            )
            res_blocked = rr.lint_roadmap(repo, repo / "docs" / "Blocked.md")
            self.assertIn("blocked_stage", _issue_codes(res_blocked, "error"))
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(res_blocked))

            res_malformed = rr.lint_roadmap(repo, repo / "docs" / "Malformed.md")
            self.assertIn("malformed_stage_line", _issue_codes(res_malformed, "error"))
            self.assertNotIn("roadmap_detail_heavy", _issue_codes(res_malformed))

    def test_broken_spec_links_keep_error_without_duplicate_no_spec_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _write_files(
                repo,
                {
                    "docs/architecture.md": "# Architecture\n",
                    "docs/Roadmap.md": (
                        "# Roadmap\n\n"
                        "- 默认验证命令：`pytest -q`\n\n"
                        "- [ ] **M1-S1** 缺失文件 | Spec: [不存在](specs/missing.md)\n"
                        "- [ ] **M1-S2** 错误语法 | Spec: specs/raw-text.md\n"
                        "- [ ] **M1-S3** 正常阶段\n"
                    ),
                },
            )
            result = rr.lint_roadmap(repo, repo / "docs" / "Roadmap.md")
            self.assertEqual(result["error_count"], 2)
            self.assertIn("missing_spec_file", _issue_codes(result, "error"))
            self.assertIn("invalid_spec_syntax", _issue_codes(result, "error"))
            self.assertNotIn("no_spec_coverage", _issue_codes(result))

    def test_roadmap_template_execution_contract_scope_and_multi_roadmap_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            template_text = ROADMAP_TEMPLATE.read_text(encoding="utf-8")
            populated = (
                template_text.replace("<module-a>", "src/mod_a")
                .replace("<tests/module-a>", "tests/mod_a")
                .replace("<项目快速验证命令>", "python -m unittest")
                .replace("<定向单测命令>", "python -m unittest tests.mod_a")
                .replace("<集成验证命令>", "python -m unittest discover -s tests")
            )
            _write_files(
                repo,
                {
                    "src/mod_a/__init__.py": "",
                    "tests/mod_a/__init__.py": "",
                    "docs/architecture.md": "# Architecture\n",
                    "docs/specs/module-a.md": "# Module A\n",
                    "docs/specs/module-a-integration.md": "# Module A Integration\n",
                    "docs/Roadmap.md": populated,
                    "docs/A.md": populated,
                    "docs/B.md": populated,
                },
            )
            roadmap_file = repo / "docs" / "Roadmap.md"
            result = rr.lint_roadmap(repo, roadmap_file)
            self.assertEqual(result["error_count"], 0, result["issues"])
            self.assertEqual(result["warning_count"], 0, result["issues"])

            meta = rr.parse_roadmap(repo, roadmap_file)
            self.assertEqual(meta.next_stage.stage_id, "M1-S1")
            self.assertTrue(meta.next_stage.is_plan)
            self.assertEqual(meta.next_stage.spec_path, "docs/specs/module-a.md")
            self.assertEqual(meta.handoff_dir, "")

            handoff_default = rr.resolve_handoff_dir(
                repo, "docs/Roadmap.md", header_handoff_dir=meta.handoff_dir
            )
            self.assertEqual(handoff_default, "docs/handoff")
            self.assertEqual(
                rr.find_scope_violations(
                    ["docs/specs/module-a.md", "docs/Roadmap.md", "docs/handoff/M1-S1-plan.md"],
                    meta.scope_paths,
                    "docs/Roadmap.md",
                    handoff_default,
                ),
                [],
            )

            meta_a = rr.parse_roadmap(repo, repo / "docs" / "A.md")
            meta_b = rr.parse_roadmap(repo, repo / "docs" / "B.md")
            handoff_a = rr.resolve_handoff_dir(repo, "docs/A.md", header_handoff_dir=meta_a.handoff_dir)
            handoff_b = rr.resolve_handoff_dir(repo, "docs/B.md", header_handoff_dir=meta_b.handoff_dir)
            self.assertEqual(handoff_a, "docs/handoff/A")
            self.assertEqual(handoff_b, "docs/handoff/B")
            self.assertNotEqual(handoff_a, handoff_b)


if __name__ == "__main__":
    unittest.main()
