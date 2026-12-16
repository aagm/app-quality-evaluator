"""Unit tests for config, scanner, parsers, and maintainability duplication/MI."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from qeval.config import ConfigError, load_config
from qeval.evaluators.maintainability import MaintainabilityEvaluator
from qeval.parsers import build_project_context
from qeval.scanner import extract_inline_ignores, scan_project


class ScannerAndParsersTestCase(unittest.TestCase):
    """Tests file discovery, `.gitignore` handling, parsers, and maintainability metrics."""

    def test_scanner_respects_gitignore_and_detects_unignored_env(self) -> None:
        """Scanner skips gitignored paths and flags unignored `.env` files."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text("ignored_dir/\n*.log\n", encoding="utf-8")
            (root / "ignored_dir").mkdir()
            (root / "ignored_dir" / "skip.py").write_text("x = 1\n", encoding="utf-8")
            (root / "app.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
            (root / ".env").write_text("SECRET=value\n", encoding="utf-8")
            (root / ".env.example").write_text("SECRET=placeholder\n", encoding="utf-8")

            scan = scan_project(root)
            rels = [f.rel_path for f in scan.source_files]
            self.assertEqual(rels, ["app.py"])
            self.assertIn(".env", scan.sensitive_unignored_files)
            self.assertNotIn(".env.example", scan.sensitive_unignored_files)

    def test_inline_ignore_extraction_line_and_next_line(self) -> None:
        """Inline comment suppresses current line; standalone comment suppresses next line."""
        lines = [
            "# qeval:ignore OVER-001",
            "class SoloABC: pass",
            "token = 'abc'  # qeval:ignore SEC-001, SEC-003 -- test",
        ]
        ignored = extract_inline_ignores(lines)
        self.assertIn("OVER-001", ignored[2])
        self.assertEqual(ignored[3], {"SEC-001", "SEC-003"})

    def test_config_loads_toml_and_validates_weights(self) -> None:
        """Custom `.qeval.toml` loads thresholds and rejects invalid weight sums."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".qeval.toml").write_text(
                '[project]\nname = "demo"\n[weights]\nmaintainability = 0.9\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(root)

            (root / ".qeval.toml").write_text(
                '[project]\nname = "demo"\ntype = "library"\n[quality_gate]\nfail_under = 80.0\n',
                encoding="utf-8",
            )
            cfg = load_config(root)
            self.assertEqual(cfg.project_name, "demo")
            self.assertEqual(cfg.project_type, "library")
            self.assertEqual(cfg.quality_gate.fail_under, 80.0)

    def test_maintainability_detects_dry_clones_and_long_functions(self) -> None:
        """MaintainabilityEvaluator flags duplicated code blocks and functions > 50 lines."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repeated = "\n".join(
                [
                    "    total = 0",
                    "    for item in items:",
                    "        if item > 0:",
                    "            total += item * 2",
                    "        else:",
                    "            total += 1",
                    "    return total",
                ]
            )
            long_body = "\n".join(f"    val += {i}" for i in range(55))
            (root / "a.py").write_text(
                f'"""Mod A."""\n\ndef compute_a(items: list[int]) -> int:\n{repeated}\n',
                encoding="utf-8",
            )
            (root / "b.py").write_text(
                f'"""Mod B."""\n\ndef compute_b(items: list[int]) -> int:\n{repeated}\n\n'
                f'def long_fn(val: int) -> int:\n{long_body}\n    return val\n',
                encoding="utf-8",
            )

            cfg = load_config(root)
            scan = scan_project(root)
            ctx = build_project_context(scan, cfg)
            res = MaintainabilityEvaluator().evaluate(ctx)

            dup_metric = next(m for m in res.metrics if m.id == "MAINT-003")
            self.assertGreater(float(dup_metric.value), 5.0)
            self.assertTrue(any(f.rule_id == "MAINT-002" for f in res.findings))

    def test_jsts_and_generic_parsers_extract_metrics(self) -> None:
        """JsTsParser and GenericParser handle TS imports/tests and Go functions."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "helper.ts").write_text(
                "export function add(a: number, b: number): number {\n  return a + b;\n}\n",
                encoding="utf-8",
            )
            (root / "src" / "app.ts").write_text(
                "import { add } from './helper';\n"
                "export function run(x: number): number {\n"
                "  if (x > 0) { return add(x, 1); }\n"
                "  return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "src" / "app.test.ts").write_text(
                "it('adds numbers', () => {\n  expect(1 + 1).toBe(2);\n});\n",
                encoding="utf-8",
            )
            (root / "main.go").write_text(
                "package main\nfunc Compute(x int) int {\n  if x > 0 { return x }\n  return 0\n}\n",
                encoding="utf-8",
            )

            cfg = load_config(root)
            ctx = build_project_context(scan_project(root), cfg)
            app_mod = ctx.all_modules_by_path["src/app.ts"]
            self.assertEqual(app_mod.imports[0].target_module, "src/helper.ts")
            test_mod = ctx.all_modules_by_path["src/app.test.ts"]
            self.assertEqual(test_mod.functions[0].assertion_count, 1)
            go_mod = ctx.all_modules_by_path["main.go"]
            self.assertEqual(go_mod.functions[0].name, "Compute")


    def test_all_unittest_and_mock_assertions_count(self) -> None:
        """assertRaisesRegex, assertGreater, assertIsNotNone and mock assert_* are assertions."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text("def f() -> int:\n    return 1\n", encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests" / "test_app.py").write_text(
                "import unittest\n\n\n"
                "class T(unittest.TestCase):\n"
                "    def test_a(self) -> None:\n"
                "        with self.assertRaisesRegex(ValueError, 'x'):\n"
                "            int('x')\n"
                "        self.assertGreater(2, 1)\n"
                "        self.assertIsNotNone(1)\n"
                "        self.m.assert_awaited_once()\n",
                encoding="utf-8",
            )
            ctx = build_project_context(scan_project(root), load_config(root))
            test_fn = ctx.all_modules_by_path["tests/test_app.py"].functions[0]
            self.assertEqual(test_fn.assertion_count, 4)

if __name__ == "__main__":
    unittest.main()
