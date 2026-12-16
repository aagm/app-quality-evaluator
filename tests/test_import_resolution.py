"""AGENT-002 in monorepos: `src` layouts with a stray `__init__.py`, import names that drop the
distribution's dashes, and modules supplied by a runtime and typed through `@types/` (no false positives)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import textwrap
import unittest

from qeval.evaluators.agent_js_imports import _typed_module
from qeval.pipeline import run_scan_pipeline


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")


def _unresolved(root: Path) -> list[str]:
    report, _ = run_scan_pipeline(root)
    return [
        f"{f.file_path}: {f.title}"
        for pillar in report.pillars.values()
        for f in pillar.findings
        if f.rule_id == "AGENT-002"
    ]


class PythonMonorepoImportTests(unittest.TestCase):
    """A Python service under `service/src/app`, imported as `app` (hatch `packages = ["src/app"]`)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _write(self.root, "service/pyproject.toml", """\
            [project]
            name = "service"
            dependencies = ["python-json-logger==4.2.0", "fastapi"]
            """)
        _write(self.root, "service/src/__init__.py", "")  # stray: makes `src` look like a package
        _write(self.root, "service/src/app/__init__.py", "")
        _write(self.root, "service/src/app/settings.py", '"""Settings."""\n\nDEBUG = False\n')
        _write(self.root, "service/src/app/logging_config.py", """\
            \"\"\"Logging.\"\"\"

            from pythonjsonlogger import json as jsonlogger

            from app.settings import DEBUG

            FORMATTER = jsonlogger.JsonFormatter() if DEBUG else None
            """)
        _write(self.root, "service/tests/test_settings.py", """\
            from app.settings import DEBUG


            def test_debug_is_off() -> None:
                assert DEBUG is False
            """)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_src_layout_and_dashed_distribution_resolve(self) -> None:
        self.assertEqual(_unresolved(self.root), [])

    def test_real_mistakes_are_still_reported(self) -> None:
        _write(self.root, "service/src/app/broken.py", """\
            \"\"\"Broken imports.\"\"\"

            from app.does_not_exist import thing
            from app.settings import NOT_DEFINED
            import pythonjsonlogr

            VALUE = (thing, NOT_DEFINED, pythonjsonlogr)
            """)
        problems = " | ".join(_unresolved(self.root))
        self.assertIn("app.does_not_exist", problems)
        self.assertIn("NOT_DEFINED", problems)
        self.assertIn("pythonjsonlogr", problems)


class TypesPackageImportTests(unittest.TestCase):
    """`@types/k6` declares the `k6` module that the k6 runtime supplies."""

    def test_runtime_module_typed_by_types_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "load-tests/package.json", '{"name": "load-tests", "devDependencies": {"@types/k6": "2.2.1"}}')
            _write(root, "load-tests/k6/api.ts", """\
                import http from "k6/http";
                import { check } from "k6";
                import { thing } from "k7";

                export default function () {
                  check(http.get("http://localhost"), { ok: (r) => r.status === 200 });
                  return thing;
                }
                """)
            problems = _unresolved(root)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("`k7`", problems[0])

    def test_typed_module_names(self) -> None:
        self.assertEqual(_typed_module("@types/k6"), "k6")
        self.assertEqual(_typed_module("@types/babel__core"), "@babel/core")


if __name__ == "__main__":
    unittest.main()
