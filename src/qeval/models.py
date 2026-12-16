"""Data models defining the evaluation contract for `qeval`."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import json
from typing import Any


class Severity(str, Enum):
    """Severity levels ordered from highest to lowest impact."""

    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


SEVERITY_ORDER: dict[Severity, int] = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
    Severity.INFO: 4,
}


@dataclass
class Finding:
    """Actionable issue detected by a static or AI evaluator."""

    rule_id: str
    pillar: str
    severity: Severity
    title: str
    message: str
    file_path: str
    line_start: int
    line_end: int
    measured_value: float | int | str | None = None
    threshold: float | int | str | None = None
    recommendation: str = ""
    source: str = "static"

    def to_dict(self) -> dict[str, Any]:
        """Serialize finding to a plain dictionary."""
        return {
            "rule_id": self.rule_id,
            "pillar": self.pillar,
            "severity": self.severity.value if isinstance(self.severity, Enum) else self.severity,
            "title": self.title,
            "message": self.message,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "measured_value": self.measured_value,
            "threshold": self.threshold,
            "recommendation": self.recommendation,
            "source": self.source,
        }


@dataclass
class MetricValue:
    """Measured quantitative metric inside a pillar."""

    id: str
    name: str
    value: float | int | str
    unit: str
    status: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize metric to a dictionary."""
        return asdict(self)


@dataclass
class HubModuleInfo:
    """Afferent/efferent coupling metrics for a hub module."""

    module: str
    ca: int
    ce: int
    instability: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize hub module details to a dictionary."""
        return asdict(self)


@dataclass
class DependencyGraphSummary:
    """Summary of internal module coupling and detected circular cycles."""

    total_modules: int = 0
    total_edges: int = 0
    circular_cycles: list[list[str]] = field(default_factory=list)
    hub_modules: list[HubModuleInfo] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize dependency graph summary to a dictionary."""
        return {
            "total_modules": self.total_modules,
            "total_edges": self.total_edges,
            "circular_cycles": self.circular_cycles,
            "hub_modules": [hub.to_dict() for hub in self.hub_modules],
        }


@dataclass
class PillarRawResult:
    """Intermediate output returned by an evaluator prior to scoring."""

    pillar: str
    metrics: list[MetricValue] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    metric_scores: list[float] = field(default_factory=list)
    coverage_mode: str | None = None
    dependency_graph: DependencyGraphSummary | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class PillarResult:
    """Scored evaluation result for a single quality pillar."""

    score: float
    weight: float
    metrics: list[MetricValue] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    coverage_mode: str | None = None
    dependency_graph: DependencyGraphSummary | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize pillar result according to the output schema."""
        data: dict[str, Any] = {
            "score": round(self.score, 2),
            "weight": round(self.weight, 4),
            "metrics": [metric.to_dict() for metric in self.metrics],
            "findings": [finding.to_dict() for finding in self.findings],
        }
        if self.coverage_mode is not None:
            data["coverage_mode"] = self.coverage_mode
        if self.dependency_graph is not None:
            data["dependency_graph"] = self.dependency_graph.to_dict()
        return data


@dataclass
class ProjectMetadata:
    """Metadata describing the scanned project and file distribution."""

    name: str
    root_path: str
    languages: list[str]
    files_scanned: dict[str, int]
    total_sloc: int
    test_sloc: int
    language_breakdown: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize project metadata to a dictionary."""
        return {
            "name": self.name,
            "root_path": self.root_path,
            "languages": self.languages,
            "language_breakdown": self.language_breakdown,
            "files_scanned": self.files_scanned,
            "total_sloc": self.total_sloc,
            "test_sloc": self.test_sloc,
        }


@dataclass
class DebtHotspot:
    """File-level technical debt hotspot weighted by recent Git churn."""

    file_path: str
    debt_minutes: int
    debt_hours: float
    findings_count: int
    git_commits_180d: int
    interest_score: float
    top_rules: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize debt hotspot to a plain dictionary."""
        return {
            "file_path": self.file_path,
            "debt_minutes": self.debt_minutes,
            "debt_hours": round(self.debt_hours, 2),
            "findings_count": self.findings_count,
            "git_commits_180d": self.git_commits_180d,
            "interest_score": round(self.interest_score, 2),
            "top_rules": self.top_rules,
        }


@dataclass
class TechnicalDebtSummary:
    """SQALE remediation effort, Technical Debt Ratio, and churn hotspots."""

    total_minutes: int
    total_hours: float
    total_days: float
    dev_cost_hours: float
    tdr_percent: float
    sqale_rating: str
    by_pillar_hours: dict[str, float] = field(default_factory=dict)
    git_available: bool = False
    hotspots: list[DebtHotspot] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize technical debt summary to a plain dictionary."""
        return {
            "total_minutes": self.total_minutes,
            "total_hours": round(self.total_hours, 2),
            "total_days": round(self.total_days, 2),
            "dev_cost_hours": round(self.dev_cost_hours, 2),
            "tdr_percent": round(self.tdr_percent, 2),
            "sqale_rating": self.sqale_rating,
            "by_pillar_hours": {k: round(v, 2) for k, v in self.by_pillar_hours.items()},
            "git_available": self.git_available,
            "hotspots": [item.to_dict() for item in self.hotspots],
        }


@dataclass
class ReportSummary:
    """Aggregated quality scores, grade, and gate verdict."""

    global_score: float
    grade: str
    quality_gate_passed: bool
    gate_failures: list[str]
    counts_by_severity: dict[str, int]
    technical_debt: TechnicalDebtSummary | None = None
    suppressed: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize report summary to a dictionary."""
        return {
            "global_score": round(self.global_score, 2),
            "grade": self.grade,
            "quality_gate_passed": self.quality_gate_passed,
            "gate_failures": self.gate_failures,
            "counts_by_severity": self.counts_by_severity,
            "technical_debt": (
                self.technical_debt.to_dict() if self.technical_debt is not None else None
            ),
            "suppressed": self.suppressed,
        }


@dataclass
class EvaluationReport:
    """Top-level report emitted by `qeval scan`."""

    project: ProjectMetadata
    summary: ReportSummary
    pillars: dict[str, PillarResult]
    schema_version: str = "1.0.0"
    tool_version: str = "0.4.0"
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    def to_dict(self) -> dict[str, Any]:
        """Convert report into a nested JSON-compatible dictionary."""
        return {
            "schema_version": self.schema_version,
            "tool_version": self.tool_version,
            "timestamp": self.timestamp,
            "project": self.project.to_dict(),
            "summary": self.summary.to_dict(),
            "pillars": {name: result.to_dict() for name, result in self.pillars.items()},
        }

    def model_dump(self) -> dict[str, Any]:
        """Provide Pydantic-compatible dictionary export alias."""
        return self.to_dict()

    def to_json(self, indent: int = 2) -> str:
        """Render the evaluation report as formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)
