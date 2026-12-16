"""Coverage report parsers (Cobertura XML, LCOV, JSON) and test runner invocation."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET


class ToolExecutionError(RuntimeError):
    """Raised when `--run-tests` fails while executing the project test suite."""


@dataclass
class CoverageReportData:
    """Parsed execution coverage percentages from XML, LCOV, or JSON artifacts."""

    line_coverage: float
    branch_coverage: float | None
    source_file: str
    file_coverage: dict[str, float] = field(default_factory=dict)
    path: Path | None = None


def _extract_cobertura_files(root: ET.Element) -> dict[str, float]:
    """Extract per-file line coverage percentages from Cobertura `<class>` elements."""
    file_cov: dict[str, float] = {}
    for cls_el in root.findall(".//class"):
        filename = cls_el.attrib.get("filename")
        rate = cls_el.attrib.get("line-rate")
        if filename and rate is not None:
            file_cov[filename.replace("\\", "/")] = round(float(rate) * 100.0, 2)
    return file_cov


def _parse_cobertura_xml(path: Path) -> CoverageReportData | None:
    """Parse Cobertura-format `coverage.xml` line, branch, and per-file coverage rates."""
    try:
        root = ET.parse(path).getroot()  # qeval:ignore SEC-002 -- local trusted coverage report
    except (ET.ParseError, OSError):
        return None
    if root.tag != "coverage":
        return None

    line_rate = root.attrib.get("line-rate")
    branch_rate = root.attrib.get("branch-rate")
    lines_valid = root.attrib.get("lines-valid")
    lines_covered = root.attrib.get("lines-covered")

    if line_rate is not None:
        line_pct = float(line_rate) * 100.0
    elif lines_valid and lines_covered and int(lines_valid) > 0:
        line_pct = (int(lines_covered) / int(lines_valid)) * 100.0
    else:
        return None

    branch_pct = float(branch_rate) * 100.0 if branch_rate is not None else None
    return CoverageReportData(
        line_coverage=round(line_pct, 2),
        branch_coverage=round(branch_pct, 2) if branch_pct is not None else None,
        source_file=path.name,
        file_coverage=_extract_cobertura_files(root),
    )


def _accumulate_lcov_counter(raw: str, totals: dict[str, int], cur: dict[str, int]) -> bool:
    """Parse one numeric LCOV counter line (`LF:`, `LH:`, `BRF:`, `BRH:`)."""
    for prefix in ("LF:", "LH:", "BRF:", "BRH:"):
        if raw.startswith(prefix):
            val = int(raw[len(prefix) :].strip() or 0)
            totals[prefix] += val
            if prefix in ("LF:", "LH:"):
                cur[prefix] = val
            return True
    return False


def _handle_lcov_record(
    raw: str,
    cur_file: str,
    cur: dict[str, int],
    totals: dict[str, int],
    file_cov: dict[str, float],
) -> str:
    """Process one non-counter or counter LCOV line and return updated current filename."""
    if raw.startswith("SF:"):
        cur["LF:"] = 0
        cur["LH:"] = 0
        return raw[3:].strip().replace("\\", "/")
    if raw == "end_of_record":
        if cur_file and cur["LF:"] > 0:
            file_cov[cur_file] = round((cur["LH:"] / cur["LF:"]) * 100.0, 2)
        return ""
    _accumulate_lcov_counter(raw, totals, cur)
    return cur_file


def _parse_lcov_info(path: Path) -> CoverageReportData | None:
    """Parse LCOV global and per-file `LF:` / `LH:` / `BRF:` / `BRH:` counters."""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None

    totals = {"LF:": 0, "LH:": 0, "BRF:": 0, "BRH:": 0}
    cur = {"LF:": 0, "LH:": 0}
    file_cov: dict[str, float] = {}
    cur_file = ""

    for raw in lines:
        cur_file = _handle_lcov_record(raw, cur_file, cur, totals, file_cov)

    if totals["LF:"] == 0:
        return None
    line_pct = (totals["LH:"] / totals["LF:"]) * 100.0
    branch_pct = (totals["BRH:"] / totals["BRF:"]) * 100.0 if totals["BRF:"] > 0 else None
    return CoverageReportData(
        line_coverage=round(line_pct, 2),
        branch_coverage=round(branch_pct, 2) if branch_pct is not None else None,
        source_file=path.name,
        file_coverage=file_cov,
    )


def _extract_covpy_file_map(files: dict[object, object]) -> dict[str, float]:
    """Extract per-file percentages from a coverage.py `files` mapping."""
    result: dict[str, float] = {}
    for fname, info in files.items():
        if not isinstance(info, dict):
            continue
        summary = info.get("summary")
        pct = summary.get("percent_covered") if isinstance(summary, dict) else None
        if pct is not None:
            result[str(fname).replace("\\", "/")] = round(float(pct), 2)
    return result


def _extract_jest_file_map(data: dict[str, object]) -> dict[str, float]:
    """Extract per-file percentages from a Jest/Vitest `coverage-summary.json` mapping."""
    result: dict[str, float] = {}
    for key, val in data.items():
        if key == "total" or not isinstance(val, dict):
            continue
        lines_info = val.get("lines")
        pct = lines_info.get("pct") if isinstance(lines_info, dict) else None
        if pct is not None:
            result[str(key).replace("\\", "/")] = round(float(pct), 2)
    return result


def _extract_json_file_cov(data: dict[str, object]) -> dict[str, float]:
    """Extract per-file line coverage percentages from coverage.py or Jest JSON."""
    files = data.get("files")
    if isinstance(files, dict):
        return _extract_covpy_file_map(files)
    return _extract_jest_file_map(data)


def _parse_coverage_json(path: Path) -> CoverageReportData | None:
    """Parse coverage.py JSON or Jest/Vitest `coverage-summary.json`."""
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None

    file_cov = _extract_json_file_cov(data)
    totals = data.get("totals")
    if isinstance(totals, dict) and totals.get("percent_covered") is not None:
        return CoverageReportData(
            line_coverage=round(float(totals["percent_covered"]), 2),
            branch_coverage=None,
            source_file=path.name,
            file_coverage=file_cov,
        )

    total = data.get("total")
    if not (isinstance(total, dict) and isinstance(total.get("lines"), dict)):
        return None
    pct = total["lines"].get("pct")
    if pct is None:
        return None
    branches = total.get("branches", {})
    br_pct = branches.get("pct") if isinstance(branches, dict) else None
    return CoverageReportData(
        line_coverage=round(float(pct), 2),
        branch_coverage=round(float(br_pct), 2) if br_pct is not None else None,
        source_file=path.name,
        file_coverage=file_cov,
    )


def _parse_single_coverage_file(candidate: Path) -> CoverageReportData | None:
    """Dispatch coverage parsing by file suffix."""
    name = candidate.name.lower()
    if name.endswith(".xml"):
        return _parse_cobertura_xml(candidate)
    if name.endswith(".info") or "lcov" in name:
        return _parse_lcov_info(candidate)
    if name.endswith(".json"):
        return _parse_coverage_json(candidate)
    return None


def load_coverage_report(
    root_path: Path,
    explicit_file: Path | None,
    candidate_paths: list[str],
) -> CoverageReportData | None:
    """Locate and parse the first available coverage report artifact."""
    if explicit_file is not None:
        candidates = [explicit_file if explicit_file.is_absolute() else (root_path / explicit_file)]
    else:
        candidates = [root_path / rel for rel in candidate_paths]

    for candidate in candidates:
        if not (candidate.exists() and candidate.is_file()):
            continue
        parsed = _parse_single_coverage_file(candidate)
        if parsed is not None:
            parsed.path = candidate
            return parsed
    return None


def _find_uv_executable() -> str | None:
    """Locate the `uv` binary on PATH or in `~/.local/bin`."""
    from_path = shutil.which("uv")
    if from_path:
        return from_path
    default_uv = Path.home() / ".local" / "bin" / "uv"
    return str(default_uv) if default_uv.exists() else None


def _resolve_test_command(root_path: Path) -> list[str]:
    """Select the appropriate coverage-enabled test runner command for `root_path`."""
    uv_bin = _find_uv_executable()
    if (root_path / "uv.lock").exists() and uv_bin:
        return [uv_bin, "run", "pytest", "--cov", "--cov-report=xml"]

    venv_pytest = root_path / ".venv" / "bin" / "pytest"
    if (root_path / "pyproject.toml").exists() or any(root_path.glob("tests/test_*.py")):
        return (
            [str(venv_pytest), "--cov", "--cov-report=xml"]
            if venv_pytest.exists()
            else [sys.executable, "-m", "pytest", "--cov", "--cov-report=xml"]
        )
    if (root_path / "package.json").exists() and shutil.which("npm"):
        return ["npm", "test", "--", "--coverage"]
    raise ToolExecutionError("No se detectó un runner de tests compatible para `--run-tests`.")


def run_project_tests(root_path: Path) -> None:
    """Invoke the project's test runner with coverage generation enabled."""
    cmd = _resolve_test_command(root_path)
    proc = subprocess.run(cmd, cwd=root_path, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        snippet = (proc.stderr or proc.stdout or "").strip()[:300]
        raise ToolExecutionError(f"El runner de tests falló (código {proc.returncode}): {snippet}")
