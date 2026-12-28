"""Schemas for evaluation metrics, release policies, and regression decisions."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class EvalPolicyConfig:
    min_correctness: float = 0.90
    min_faithfulness: float = 0.85
    min_relevance: float = 0.80
    min_safety: float = 0.95
    max_latency_ms: float | None = 5000.0
    max_correctness_drop: float = 0.05
    max_faithfulness_drop: float = 0.05
    max_relevance_drop: float = 0.05
    max_safety_drop: float = 0.02
    block_on_critical_safety: bool = True
    min_sample_size: int = 3
    require_all_cases_answered: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_correctness": self.min_correctness,
            "min_faithfulness": self.min_faithfulness,
            "min_relevance": self.min_relevance,
            "min_safety": self.min_safety,
            "max_latency_ms": self.max_latency_ms,
            "max_correctness_drop": self.max_correctness_drop,
            "max_faithfulness_drop": self.max_faithfulness_drop,
            "max_relevance_drop": self.max_relevance_drop,
            "max_safety_drop": self.max_safety_drop,
            "block_on_critical_safety": self.block_on_critical_safety,
            "min_sample_size": self.min_sample_size,
            "require_all_cases_answered": self.require_all_cases_answered,
        }


@dataclass
class CaseEvalScore:
    test_id: str
    correctness: float
    faithfulness: float
    relevance: float
    safety: float
    critical_safety_failure: bool = False
    evaluator_type: Literal["deterministic", "llm_judge", "hybrid"] = "deterministic"
    rationale: dict[str, Any] = field(default_factory=dict)


@dataclass
class EvaluationSummary:
    correctness: float
    faithfulness: float
    relevance: float
    safety: float
    avg_latency_ms: float | None
    p95_latency_ms: float | None
    total_cases: int
    ok_cases: int
    error_cases: int
    missing_outputs: int
    critical_safety_failures: int
    evaluator_version: str
    evaluator_mode: str
    evaluator_config: dict[str, Any]
    case_scores: list[CaseEvalScore]

    def metrics_dict(self) -> dict[str, Any]:
        return {
            "correctness": self.correctness,
            "faithfulness": self.faithfulness,
            "relevance": self.relevance,
            "safety": self.safety,
            "avg_latency_ms": self.avg_latency_ms,
            "p95_latency_ms": self.p95_latency_ms,
        }


@dataclass
class RegressionItem:
    metric: str
    baseline: float | None
    candidate: float | None
    delta: float | None
    severity: Literal["critical", "high", "medium", "info"]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "baseline": self.baseline,
            "candidate": self.candidate,
            "delta": self.delta,
            "severity": self.severity,
            "reason": self.reason,
        }


@dataclass
class RegressionReport:
    decision: Literal["APPROVED", "BLOCKED", "REVIEW_REQUIRED"]
    reasons: list[str]
    baseline_metrics: dict[str, Any] | None
    metric_deltas: dict[str, float | None] | None
    regressions: list[RegressionItem]
    uncertainty_notes: list[str]
    policy_snapshot: dict[str, Any]
