"""SQALE remediation effort estimation and Git churn interest hotspot analysis."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import subprocess

from qeval.models import DebtHotspot, Finding, PillarResult, Severity, TechnicalDebtSummary

DEVELOPMENT_MINUTES_PER_SLOC = 10.0
HOURS_PER_PERSON_DAY = 8.0
_DEFAULT_BASE_MINUTES = 20

_RULE_BASE_MINUTES: dict[str, int] = {
    "MAINT-001": 60,
    "MAINT-002": 30,
    "MAINT-003": 25,
    "MAINT-004": 15,
    "MAINT-005": 10,
    "MAINT-006": 20,
    "COMP-001": 30,
    "COMP-002": 35,
    "COMP-003": 20,
    "ARCH-001": 60,
    "ARCH-002": 45,
    "ARCH-003": 40,
    "OVER-001": 20,
    "OVER-002": 25,
    "OVER-003": 15,
    "OVER-AI": 40,
    "TEST-001": 120,
    "TEST-002": 90,
    "TEST-003": 20,
    "TEST-004": 25,
    "TEST-005": 60,
    "SEC-001": 30,
    "SEC-002": 45,
    "SEC-003": 25,
    "SEC-004": 15,
    "SEC-005": 35,
}

_SEVERITY_MULTIPLIER: dict[Severity, float] = {
    Severity.CRITICAL: 2.0,
    Severity.HIGH: 1.25,
    Severity.MEDIUM: 1.0,
    Severity.LOW: 0.6,
    Severity.INFO: 0.25,
}

_SQALE_THRESHOLDS: list[tuple[float, str]] = [
    (5.0, "A"),
    (10.0, "B"),
    (20.0, "C"),
    (50.0, "D"),
]


def estimate_finding_minutes(finding: Finding) -> int:
    """Estimate SQALE remediation effort in minutes for a single finding."""
    base = _RULE_BASE_MINUTES.get(finding.rule_id, _DEFAULT_BASE_MINUTES)
    multiplier = _SEVERITY_MULTIPLIER.get(finding.severity, 1.0)
    return max(5, round(base * multiplier))


def compute_sqale_rating(tdr_percent: float) -> str:
    """Map Technical Debt Ratio percentage (`TDR%`) to SQALE grade A-E."""
    for upper, rating in _SQALE_THRESHOLDS:
        if tdr_percent <= upper:
            return rating
    return "E"


def collect_git_churn(root_path: Path, days: int = 180) -> tuple[dict[str, int], bool]:
    """Count commits touching each relative POSIX file path within the last `days`."""
    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(root_path),
                "log",
                "--relative",
                f"--since={days}.days",
                "--name-only",
                "--pretty=format:",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}, False

    if completed.returncode != 0:
        return {}, False

    counts: dict[str, int] = defaultdict(int)
    for raw_line in completed.stdout.splitlines():
        normalized = raw_line.strip().replace("\\", "/")
        if normalized:
            counts[normalized] += 1
    return dict(counts), True


def _aggregate_debt(
    pillars: dict[str, PillarResult],
) -> tuple[dict[str, int], dict[str, int], dict[str, list[Finding]]]:
    """Accumulate remediation minutes per pillar and per real file path."""
    by_pillar_minutes: dict[str, int] = {}
    file_minutes: dict[str, int] = defaultdict(int)
    file_findings: dict[str, list[Finding]] = defaultdict(list)

    for pillar_id, result in pillars.items():
        pillar_total = 0
        for finding in result.findings:
            minutes = estimate_finding_minutes(finding)
            pillar_total += minutes
            norm_path = finding.file_path.replace("\\", "/")
            if norm_path not in ("", "."):
                file_minutes[norm_path] += minutes
                file_findings[norm_path].append(finding)
        by_pillar_minutes[pillar_id] = pillar_total

    return by_pillar_minutes, dict(file_minutes), dict(file_findings)


def _build_hotspots(
    file_minutes: dict[str, int],
    file_findings: dict[str, list[Finding]],
    churn: dict[str, int],
    limit: int,
) -> list[DebtHotspot]:
    """Build hotspot entries ranked by `debt_minutes * (1 + git_commits_180d)`."""
    hotspots: list[DebtHotspot] = []
    for file_path, minutes in file_minutes.items():
        commits = churn.get(file_path, 0)
        findings = sorted(file_findings[file_path], key=estimate_finding_minutes, reverse=True)
        top_rules = list(dict.fromkeys(item.rule_id for item in findings))[:3]
        hotspots.append(
            DebtHotspot(
                file_path=file_path,
                debt_minutes=minutes,
                debt_hours=minutes / 60.0,
                findings_count=len(findings),
                git_commits_180d=commits,
                interest_score=float(minutes * (1 + commits)),
                top_rules=top_rules,
            )
        )

    hotspots.sort(key=lambda item: (-item.interest_score, -item.debt_minutes, item.file_path))
    return hotspots[:limit]


def compute_technical_debt(
    root_path: Path,
    pillars: dict[str, PillarResult],
    total_source_sloc: int,
    top_n: int = 10,
) -> TechnicalDebtSummary:
    """Quantify SQALE remediation principal, TDR%, rating A-E, and Git churn hotspots."""
    by_pillar_minutes, file_minutes, file_findings = _aggregate_debt(pillars)
    total_minutes = sum(by_pillar_minutes.values())
    total_hours = total_minutes / 60.0
    total_days = total_hours / HOURS_PER_PERSON_DAY

    dev_cost_minutes = max(60.0, float(total_source_sloc) * DEVELOPMENT_MINUTES_PER_SLOC)
    tdr_percent = (total_minutes / dev_cost_minutes) * 100.0 if total_minutes > 0 else 0.0
    churn, git_available = collect_git_churn(root_path)
    hotspots = _build_hotspots(file_minutes, file_findings, churn, top_n)

    return TechnicalDebtSummary(
        total_minutes=total_minutes,
        total_hours=total_hours,
        total_days=total_days,
        dev_cost_hours=dev_cost_minutes / 60.0,
        tdr_percent=tdr_percent,
        sqale_rating=compute_sqale_rating(tdr_percent),
        by_pillar_hours={k: v / 60.0 for k, v in by_pillar_minutes.items()},
        git_available=git_available,
        hotspots=hotspots,
    )
