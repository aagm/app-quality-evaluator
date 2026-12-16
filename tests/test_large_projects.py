"""Large and monorepo projects: `--run-tests` never hangs, the test mapping stays fast, progress is reported."""

from __future__ import annotations

import os
from pathlib import Path
import random
import re
import tempfile
import time
import unittest
from unittest import mock

from qeval.config import ConfigError, QEvalConfig, load_config
from qeval.diffcov import evaluate_change_coverage
from qeval.evaluators.coverage_parsers import TestRunnerTimeoutError, TestRunnerUnavailableError, ToolExecutionError, run_project_tests
from qeval.evaluators.tests_coverage import _compute_module_test_mapping, _contains_bounded
from qeval.pipeline import run_scan_pipeline
from qeval.progress import set_reporter


class _Module:
    """Minimal stand-in for `ParsedModule`: only what the test mapping reads."""

    def __init__(self, rel_path: str, content: str = "") -> None:
        self.rel_path = rel_path
        self.file = mock.Mock(content=content)


def _old_mapping(source_modules: list[_Module], test_modules: list[_Module]) -> float:
    """The previous (quadratic) implementation, kept as the reference for equivalence."""
    eligible = [m for m in source_modules if Path(m.rel_path).name not in ("__init__.py", "index.ts", "index.js")]
    if not eligible:
        return 100.0 if test_modules else 0.0
    if not test_modules:
        return 0.0
    stems = {Path(t.rel_path).stem.lower() for t in test_modules}
    contents = [t.file.content for t in test_modules]
    covered = 0
    for mod in eligible:
        stem = Path(mod.rel_path).stem.lower()
        if stems & {f"test_{stem}", f"{stem}_test", f"{stem}.test", f"{stem}.spec"}:
            covered += 1
        elif any(re.search(rf"\b{re.escape(stem)}\b", content) for content in contents):
            covered += 1
    return covered / len(eligible) * 100.0


@unittest.skipUnless(os.name == "posix", "process groups and `sh` are POSIX-only")
class RunTestsTimeoutTests(unittest.TestCase):
    """`--run-tests` is bounded in time and non-interactive."""

    def test_hung_suite_is_stopped_with_its_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            # The grandchild keeps the output pipe open: killing only `sh` would still hang.
            with self.assertRaises(TestRunnerTimeoutError) as caught:
                run_project_tests(Path(tmp), ["sh", "-c", "sleep 60 & sleep 60"], timeout=1)
            self.assertLess(time.monotonic() - started, 15)
            self.assertIn("timeout_seconds", str(caught.exception))

    def test_runner_gets_no_stdin_and_ci_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CI", None)
            # `read` fails at once on /dev/null; on an inherited terminal it would wait forever.
            run_project_tests(Path(tmp), ["sh", "-c", 'test "$CI" = 1 && ! read line'], timeout=10)

    def test_failing_and_missing_runners(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ToolExecutionError) as failed:
                run_project_tests(Path(tmp), ["sh", "-c", "echo 'FAILED tests/test_x.py::test_y'; exit 1"], timeout=10)
            self.assertNotIsInstance(failed.exception, TestRunnerTimeoutError)
            self.assertIn("FAILED tests/test_x.py::test_y", str(failed.exception))
            with self.assertRaises(TestRunnerUnavailableError):
                run_project_tests(Path(tmp), ["qeval-no-such-runner-xyz"], timeout=10)

    def test_check_reports_timeout_as_not_run_rather_than_failing(self) -> None:
        config = QEvalConfig()
        config.test_run.command = ["sh", "-c", "sleep 60"]
        config.test_run.timeout_seconds = 1
        with tempfile.TemporaryDirectory() as tmp:
            result, findings = evaluate_change_coverage(Path(tmp), "HEAD", mock.Mock(), config, run_tests=True)
        self.assertEqual(result.status, "no-report")
        self.assertEqual(findings, [])


class TestRunConfigTests(unittest.TestCase):
    """`[tests]` in `.qeval.toml`."""

    def _load(self, toml: str) -> QEvalConfig:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".qeval.toml").write_text(toml, encoding="utf-8")
            return load_config(Path(tmp))

    def test_defaults(self) -> None:
        cfg = self._load("")
        self.assertIsNone(cfg.test_run.command)
        self.assertEqual(cfg.test_run.timeout_seconds, 600)

    def test_command_and_timeout(self) -> None:
        cfg = self._load('[tests]\ncommand = ["pnpm", "--filter", "api", "test"]\ntimeout_seconds = 120\n')
        self.assertEqual(cfg.test_run.command, ["pnpm", "--filter", "api", "test"])
        self.assertEqual(cfg.test_run.timeout_seconds, 120)
        self.assertEqual(self._load('[tests]\ncommand = "npm run test:unit"\n').test_run.command, ["npm", "run", "test:unit"])

    def test_invalid_values(self) -> None:
        for bad in ('command = []', 'command = [1, 2]', "timeout_seconds = 0", 'timeout_seconds = "10"', "timeout_seconds = true"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self._load(f"[tests]\n{bad}\n")

    def test_thresholds_tests_section_is_unaffected(self) -> None:
        cfg = self._load("[thresholds.tests]\nmin_line_coverage = 70.0\n")
        self.assertEqual(cfg.tests.min_line_coverage, 70.0)
        self.assertIsNone(cfg.test_run.command)


class ModuleTestMappingTests(unittest.TestCase):
    """The indexed mapping gives the same answers as the old regex search, much faster."""

    def test_same_result_as_previous_implementation(self) -> None:
        tests = [
            _Module("tests/test_orders.py", "from app.orders import place_order\nimport user_service\n"),
            _Module("src/cart.spec.ts", "import { Cart } from './cart';\nimport x from '../lib/date-utils';\n"),
            _Module("e2e/flows.test.ts", "describe('Checkout', () => { visit('/payment.gateway'); });"),
            _Module("tests/test_misc.py", "users = load()  # `users` must not count as `user`\nCONFIG_ñandú = 1\n"),
        ]
        sources = [
            _Module(path) for path in (
                "app/orders.py", "app/user_service.py", "app/user.py", "src/cart.ts", "lib/date-utils.ts",
                "lib/payment.gateway.ts", "app/Checkout.tsx", "app/checkout.py", "app/config_ñandú.py",
                "app/unused.py", "app/__init__.py", "src/index.ts", "lib/date.ts", "lib/utils.ts",
            )
        ]
        self.assertEqual(_compute_module_test_mapping(sources, tests), _old_mapping(sources, tests))
        self.assertEqual(_compute_module_test_mapping(sources, []), 0.0)
        self.assertEqual(_compute_module_test_mapping([_Module("app/__init__.py")], tests), 100.0)

    def test_bounded_search_matches_regex(self) -> None:
        rng = random.Random(7)
        alphabet = "ab_-.[]/ ñ1\n"
        needles = ["a-b", "[id]", ".env", "a.b", "-a", "b-", "ñ-a", "a", "_a", "[...slug]", "a b", "b]"]
        for _ in range(3000):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
            needle = rng.choice(needles)
            expected = re.search(rf"\b{re.escape(needle)}\b", text) is not None
            self.assertEqual(_contains_bounded(text, needle), expected, (text, needle))

    def test_scales_to_large_projects(self) -> None:
        body = "\n".join(f"import module_{i} from './module_{i}';\nexpect(fn_{i}()).toBe({i});" for i in range(200))
        tests = [_Module(f"tests/suite_{n}.test.ts", body) for n in range(500)]
        sources = [_Module(f"src/component_{n}.ts") for n in range(1500)]
        started = time.monotonic()
        _compute_module_test_mapping(sources, tests)
        self.assertLess(time.monotonic() - started, 5)


class ProgressTests(unittest.TestCase):
    """The pipeline reports each stage when a reporter is installed, and is silent otherwise."""

    def tearDown(self) -> None:
        set_reporter(None)

    def test_stages_are_reported(self) -> None:
        messages: list[str] = []
        set_reporter(messages.append)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "app.py").write_text('"""App."""\n\n\ndef add(a: int, b: int) -> int:\n    """Add."""\n    return a + b\n', encoding="utf-8")
            run_scan_pipeline(Path(tmp))
        self.assertTrue(any(m.startswith("Buscando archivos") for m in messages))
        self.assertTrue(any(m.startswith("Analizando 1 archivos") for m in messages))
        self.assertEqual([m for m in messages if m.startswith("Evaluando")], [
            "Evaluando maintainability…", "Evaluando complexity…", "Evaluando tests…", "Evaluando security…",
        ])


if __name__ == "__main__":
    unittest.main()
