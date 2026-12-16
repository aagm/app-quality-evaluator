"""Coverage report parsers (Cobertura XML, LCOV, JSON) and test runner invocation."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET

from qeval.config import DEFAULT_TEST_TIMEOUT_SECONDS
from qeval.progress import report as report_progress


class ToolExecutionError(RuntimeError):
    """Raised when `--run-tests` fails while executing the project test suite."""


class TestRunnerUnavailableError(ToolExecutionError):
    """Raised when no usable test runner (or its coverage plugin) is available: an environment problem."""

    __test__ = False  # not a pytest test class despite the name


class TestRunnerTimeoutError(ToolExecutionError):
    """Raised when the test suite does not finish within `tests.timeout_seconds`."""

    __test__ = False  # not a pytest test class despite the name


@dataclass
class CoverageReportData:
    """Parsed execution coverage percentages from XML, LCOV, or JSON artifacts."""

    line_coverage: float
    branch_coverage: float | None
    source_file: str
    file_coverage: dict[str, float] = field(default_factory=dict)
    path: Path | None = None
    line_hits: dict[str, dict[int, bool]] = field(default_factory=dict)
    source_dirs: list[str] = field(default_factory=list)


LineHits = dict[str, dict[int, bool]]


def _record_hit(hits: LineHits, filename: str, line: int, covered: bool) -> None:
    """Merge one executable line into `hits` (a line is covered if any record executed it)."""
    lines = hits.setdefault(filename.replace("\\", "/"), {})
    lines[line] = lines.get(line, False) or covered


def _cobertura_line_hits(root: ET.Element) -> tuple[LineHits, list[str]]:
    """Extract per-line hits from Cobertura `<class><lines><line>` and the `<source>` roots."""
    hits: LineHits = {}
    for cls_el in root.iter("class"):
        filename = cls_el.attrib.get("filename")
        for line_el in cls_el.iter("line") if filename else ():
            number, count = line_el.attrib.get("number", ""), line_el.attrib.get("hits", "0")
            if number.isdigit():
                _record_hit(hits, filename, int(number), count not in ("0", ""))
    sources = [el.text.strip() for el in root.iter("source") if el.text and el.text.strip()]
    return hits, sources


def _lcov_da(raw: str) -> tuple[int, bool] | None:
    """Parse one LCOV `DA:<line>,<count>[,<checksum>]` record."""
    number, _, rest = raw[3:].partition(",")
    if not number.strip().isdigit():
        return None
    return int(number), rest.split(",")[0].strip() not in ("0", "")


def _lcov_line_hits(lines: list[str]) -> LineHits:
    """Extract per-line hits from LCOV `SF:` / `DA:<line>,<count>` records."""
    hits: LineHits = {}
    current = ""
    for raw in lines:
        if raw.startswith("SF:"):
            current = raw[3:].strip()
            continue
        record = _lcov_da(raw) if raw.startswith("DA:") and current else None
        if record is not None:
            _record_hit(hits, current, *record)
    return hits


def _covpy_file_lines(info: dict[str, object]) -> list[tuple[int, bool]]:
    """Executed and missing lines of one coverage.py JSON file entry."""
    executed = [(n, True) for n in info.get("executed_lines") or [] if isinstance(n, int)]
    missing = [(n, False) for n in info.get("missing_lines") or [] if isinstance(n, int)]
    return executed + missing


def _covpy_line_hits(files: dict[object, object]) -> LineHits:
    """Extract per-line hits from coverage.py JSON `executed_lines` / `missing_lines`."""
    hits: LineHits = {}
    for fname, info in files.items():
        for number, covered in _covpy_file_lines(info) if isinstance(info, dict) else []:
            _record_hit(hits, str(fname), number, covered)
    return hits


def _istanbul_line_hits(data: dict[str, object]) -> LineHits:
    """Extract per-line hits from an Istanbul `coverage-final.json` (statement start lines)."""
    hits: LineHits = {}
    for key, info in data.items():
        if not (isinstance(info, dict) and isinstance(info.get("statementMap"), dict) and isinstance(info.get("s"), dict)):
            continue
        filename = str(info.get("path") or key)
        for stmt_id, loc in info["statementMap"].items():
            line = loc.get("start", {}).get("line") if isinstance(loc, dict) else None
            if isinstance(line, int):
                _record_hit(hits, filename, line, bool(info["s"].get(stmt_id, 0)))
    return hits


def _istanbul_report(data: dict[str, object], path: Path) -> CoverageReportData | None:
    """Build a report from Istanbul `coverage-final.json` when it carries statement data."""
    hits = _istanbul_line_hits(data)
    total = sum(len(lines) for lines in hits.values())
    if not total:
        return None
    covered = sum(sum(lines.values()) for lines in hits.values())
    file_cov = {name: round(100.0 * sum(lines.values()) / len(lines), 2) for name, lines in hits.items() if lines}
    return CoverageReportData(
        line_coverage=round(100.0 * covered / total, 2), branch_coverage=None,
        source_file=path.name, file_coverage=file_cov, line_hits=hits,
    )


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
    line_hits, source_dirs = _cobertura_line_hits(root)
    return CoverageReportData(
        line_coverage=round(line_pct, 2),
        branch_coverage=round(branch_pct, 2) if branch_pct is not None else None,
        source_file=path.name,
        file_coverage=_extract_cobertura_files(root),
        line_hits=line_hits,
        source_dirs=source_dirs,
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
        line_hits=_lcov_line_hits(lines),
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


def _covpy_report(data: dict[str, object], file_cov: dict[str, float], path: Path) -> CoverageReportData | None:
    """Build a report from coverage.py JSON (`totals` + `files`), or None for other JSON shapes."""
    totals = data.get("totals")
    if not (isinstance(totals, dict) and totals.get("percent_covered") is not None):
        return None
    files = data.get("files")
    return CoverageReportData(
        line_coverage=round(float(totals["percent_covered"]), 2),
        branch_coverage=None,
        source_file=path.name,
        file_coverage=file_cov,
        line_hits=_covpy_line_hits(files) if isinstance(files, dict) else {},
    )


def _parse_coverage_json(path: Path) -> CoverageReportData | None:
    """Parse coverage.py JSON or Jest/Vitest `coverage-summary.json`."""
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None

    file_cov = _extract_json_file_cov(data)
    covpy = _covpy_report(data, file_cov, path)
    if covpy is not None:
        return covpy

    total = data.get("total")
    if not (isinstance(total, dict) and isinstance(total.get("lines"), dict)):
        return _istanbul_report(data, path)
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
    raise TestRunnerUnavailableError("No se detectó un runner de tests compatible para `--run-tests`.")


def _failure_summary(output: str) -> str:
    """Prefer the runner's `FAILED`/`ERROR` lines; fall back to the tail of its output."""
    failed = [line.strip() for line in output.splitlines() if line.startswith(("FAILED ", "ERROR "))]
    if failed:
        extra = f" (+{len(failed) - 5} más)" if len(failed) > 5 else ""
        return "; ".join(failed[:5]) + extra
    return output[-300:]


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    """Kill the runner and every child it spawned (npm/pnpm start whole process trees)."""
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass


def _run_with_timeout(cmd: list[str], root_path: Path, timeout: int) -> tuple[int, str]:
    """Run `cmd` non-interactively; return `(returncode, output)` or raise on timeout."""
    env = {**os.environ, "CI": os.environ.get("CI", "1")}  # CI=1: vitest/jest never enter watch mode
    proc = subprocess.Popen(
        cmd, cwd=root_path, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, start_new_session=(os.name == "posix"),
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        proc.communicate()
        raise TestRunnerTimeoutError(
            f"Los tests (`{shlex.join(cmd)}`) no terminaron en {timeout} s y se detuvieron. "
            "Ajusta `[tests] timeout_seconds` o define `[tests] command` en `.qeval.toml` "
            "con solo los tests unitarios (sin e2e ni servicios externos)."
        ) from None
    return proc.returncode, (stderr or stdout or "").strip()


def run_project_tests(
    root_path: Path,
    command: list[str] | None = None,
    timeout: int = DEFAULT_TEST_TIMEOUT_SECONDS,
) -> None:
    """Invoke the project's test runner with coverage generation enabled, within `timeout` seconds."""
    cmd = list(command) if command else _resolve_test_command(root_path)
    report_progress(f"Ejecutando tests: `{shlex.join(cmd)}` (límite {timeout} s)…")
    try:
        returncode, output = _run_with_timeout(cmd, root_path, timeout)
    except FileNotFoundError as exc:
        raise TestRunnerUnavailableError(f"No se encontró el runner de tests `{cmd[0]}`.") from exc
    if returncode != 0:
        if "unrecognized arguments: --cov" in output or "No module named pytest" in output:
            raise TestRunnerUnavailableError("pytest o pytest-cov no están instalados en el entorno del proyecto.")
        raise ToolExecutionError(f"El runner de tests falló (código {returncode}): {_failure_summary(output)}")
