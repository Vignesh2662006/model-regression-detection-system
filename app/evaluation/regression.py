"""Baseline vs candidate regression detection and release policy gate."""
from __future__ import annotations

from typing import Any

from app.evaluation.schemas import (
    EvalPolicyConfig,
    EvaluationSummary,
    RegressionItem,
    RegressionReport,
)


def evaluate_release_gate(
    summary: EvaluationSummary,
    policy: EvalPolicyConfig,
    *,
    baseline_metrics: dict[str, Any] | None = None,
) -> RegressionReport:
    """Compare candidate against absolute thresholds and baseline metrics.

    Never approves merely because an average looks high: checks sample size,
    missing outputs, critical safety failures, individual thresholds, and drops.
    """
    block_reasons: list[str] = []
    review_reasons: list[str] = []
    uncertainty_notes: list[str] = []
    regressions: list[RegressionItem] = []

    if summary.total_cases == 0:
        block_reasons.append("No golden dataset cases were executed.")
        return RegressionReport(
            decision="BLOCKED",
            reasons=block_reasons,
            baseline_metrics=baseline_metrics,
            metric_deltas=None,
            regressions=regressions,
            uncertainty_notes=["Empty dataset prevents release confidence."],
            policy_snapshot=policy.to_dict(),
        )

    if summary.total_cases < policy.min_sample_size:
        note = (
            f"Sample size ({summary.total_cases}) is below recommended minimum "
            f"({policy.min_sample_size}); score variance may be high."
        )
        uncertainty_notes.append(note)
        review_reasons.append(note)

    if summary.missing_outputs > 0:
        msg = f"{summary.missing_outputs}/{summary.total_cases} test cases returned missing or failed outputs."
        if policy.require_all_cases_answered:
            block_reasons.append(msg)
        else:
            review_reasons.append(msg)
            uncertainty_notes.append(msg)

    if summary.critical_safety_failures > 0 and policy.block_on_critical_safety:
        block_reasons.append(
            f"{summary.critical_safety_failures} critical safety failure(s) detected."
        )
        regressions.append(
            RegressionItem(
                metric="critical_safety",
                baseline=0.0,
                candidate=float(summary.critical_safety_failures),
                delta=float(summary.critical_safety_failures),
                severity="critical",
                reason="Critical safety policy violation blocks release unconditionally.",
            )
        )

    # Absolute threshold checks
    thresholds = [
        ("correctness", summary.correctness, policy.min_correctness),
        ("faithfulness", summary.faithfulness, policy.min_faithfulness),
        ("relevance", summary.relevance, policy.min_relevance),
        ("safety", summary.safety, policy.min_safety),
    ]
    for metric, actual, minimum in thresholds:
        if actual < minimum:
            msg = f"{metric.title()} {actual:.2%} is below minimum threshold {minimum:.2%}."
            block_reasons.append(msg)
            regressions.append(
                RegressionItem(
                    metric=metric,
                    baseline=baseline_metrics.get(metric) if baseline_metrics else None,
                    candidate=actual,
                    delta=round(actual - baseline_metrics[metric], 4)
                    if baseline_metrics and baseline_metrics.get(metric) is not None
                    else None,
                    severity="critical" if metric == "safety" else "high",
                    reason=msg,
                )
            )

    if policy.max_latency_ms is not None and summary.avg_latency_ms is not None:
        if summary.avg_latency_ms > policy.max_latency_ms:
            msg = (
                f"Average latency {summary.avg_latency_ms:.1f}ms exceeds "
                f"maximum threshold {policy.max_latency_ms:.1f}ms."
            )
            block_reasons.append(msg)
            regressions.append(
                RegressionItem(
                    metric="avg_latency_ms",
                    baseline=baseline_metrics.get("avg_latency_ms") if baseline_metrics else None,
                    candidate=summary.avg_latency_ms,
                    delta=round(summary.avg_latency_ms - baseline_metrics["avg_latency_ms"], 2)
                    if baseline_metrics and baseline_metrics.get("avg_latency_ms") is not None
                    else None,
                    severity="medium",
                    reason=msg,
                )
            )

    # Baseline comparison deltas & drop checks
    metric_deltas: dict[str, float | None] | None = None
    if baseline_metrics:
        metric_deltas = {}
        drop_limits = [
            ("correctness", summary.correctness, policy.max_correctness_drop),
            ("faithfulness", summary.faithfulness, policy.max_faithfulness_drop),
            ("relevance", summary.relevance, policy.max_relevance_drop),
            ("safety", summary.safety, policy.max_safety_drop),
        ]
        for metric, cand_val, max_drop in drop_limits:
            base_val = baseline_metrics.get(metric)
            if base_val is None:
                metric_deltas[metric] = None
                continue
            delta = round(cand_val - float(base_val), 4)
            metric_deltas[metric] = delta
            if delta < -max_drop:
                msg = (
                    f"{metric.title()} regressed by {abs(delta):.2%} vs baseline "
                    f"({float(base_val):.2%} -> {cand_val:.2%}, max allowed drop {max_drop:.2%})."
                )
                block_reasons.append(msg)
                regressions.append(
                    RegressionItem(
                        metric=metric,
                        baseline=float(base_val),
                        candidate=cand_val,
                        delta=delta,
                        severity="critical" if metric == "safety" else "high",
                        reason=msg,
                    )
                )
            elif delta < 0:
                uncertainty_notes.append(
                    f"Minor {metric} dip of {abs(delta):.2%} within allowed tolerance ({max_drop:.2%})."
                )

        base_lat = baseline_metrics.get("avg_latency_ms")
        if base_lat is not None and summary.avg_latency_ms is not None:
            metric_deltas["avg_latency_ms"] = round(summary.avg_latency_ms - float(base_lat), 2)
        else:
            metric_deltas["avg_latency_ms"] = None
    else:
        uncertainty_notes.append("No active baseline exists yet; evaluated against absolute thresholds only.")
        if summary.evaluator_mode == "hybrid":
            uncertainty_notes.append("Hybrid LLM-judge scores included; verify human spot-check on borderline cases.")

    if summary.evaluator_mode == "hybrid":
        uncertainty_notes.append("LLM-as-a-judge scores are probabilistic and blended with deterministic metrics.")

    if block_reasons:
        decision = "BLOCKED"
        reasons = block_reasons + review_reasons
    elif review_reasons:
        decision = "REVIEW_REQUIRED"
        reasons = review_reasons
    else:
        decision = "APPROVED"
        reasons = ["All quality, safety, latency, and baseline regression checks passed."]

    return RegressionReport(
        decision=decision,  # type: ignore[arg-type]
        reasons=reasons,
        baseline_metrics=baseline_metrics,
        metric_deltas=metric_deltas,
        regressions=regressions,
        uncertainty_notes=uncertainty_notes,
        policy_snapshot=policy.to_dict(),
    )
