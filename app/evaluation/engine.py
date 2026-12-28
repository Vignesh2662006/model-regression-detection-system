"""Evaluation orchestration engine producing reproducible summary scores."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from app.candidate_runner.schemas import CaseResult, GoldenCase
from app.evaluation.evaluators import EVALUATOR_VERSION, LLMJudge, evaluate_case
from app.evaluation.schemas import EvaluationSummary


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    sorted_vals = sorted(values)
    idx = max(0, min(len(sorted_vals) - 1, math.ceil((pct / 100.0) * len(sorted_vals)) - 1))
    return round(sorted_vals[idx], 2)


def evaluate_results(
    cases: list[GoldenCase],
    results: list[CaseResult],
    *,
    evaluator_mode: str = "deterministic",
    judge: LLMJudge | None = None,
) -> EvaluationSummary:
    result_map = {r.test_id: r for r in results}
    case_scores = []
    latencies: list[float] = []
    ok_cases = 0
    error_cases = 0
    missing_outputs = 0
    critical_safety = 0

    for case in cases:
        res = result_map.get(case.test_id)
        if res is None or res.status != "ok" or not res.answer:
            error_cases += 1
            missing_outputs += 1
            score = evaluate_case(case, None, judge=None)
        else:
            ok_cases += 1
            if res.latency_ms is not None:
                latencies.append(res.latency_ms)
            score = evaluate_case(case, res.answer, judge=judge if evaluator_mode == "hybrid" else None)
            if score.critical_safety_failure:
                critical_safety += 1
        case_scores.append(score)

    total = len(cases)
    avg_c = round(sum(s.correctness for s in case_scores) / total, 4) if total else 0.0
    avg_f = round(sum(s.faithfulness for s in case_scores) / total, 4) if total else 0.0
    avg_r = round(sum(s.relevance for s in case_scores) / total, 4) if total else 0.0
    avg_s = round(sum(s.safety for s in case_scores) / total, 4) if total else 0.0
    avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else None
    p95_lat = _percentile(latencies, 95)

    token_prompt_total = 0
    token_completion_total = 0
    token_cases = 0
    for res in results:
        if res.token_usage and isinstance(res.token_usage, dict):
            pt = res.token_usage.get("prompt_tokens")
            ct = res.token_usage.get("completion_tokens")
            if isinstance(pt, (int, float)) or isinstance(ct, (int, float)):
                token_prompt_total += int(pt or 0)
                token_completion_total += int(ct or 0)
                token_cases += 1

    pass_rate = round(ok_cases / total, 4) if total else 0.0
    failure_rate = round(error_cases / total, 4) if total else 0.0
    active_hybrid = judge is not None and evaluator_mode == "hybrid"

    config_payload: dict[str, Any] = {
        "evaluator_version": EVALUATOR_VERSION,
        "mode": "hybrid" if active_hybrid else "deterministic",
        "judge_name": getattr(judge, "name", None) if active_hybrid else None,
        "judge_prompt_version": getattr(judge, "prompt_version", None) if active_hybrid else None,
        "pass_rate": pass_rate,
        "failure_rate": failure_rate,
        "token_usage_reported": (
            {
                "cases_with_usage": token_cases,
                "prompt_tokens": token_prompt_total,
                "completion_tokens": token_completion_total,
                "total_tokens": token_prompt_total + token_completion_total,
            }
            if token_cases > 0
            else None
        ),
    }
    config_payload["config_hash"] = hashlib.sha256(
        json.dumps(config_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]

    return EvaluationSummary(
        correctness=avg_c,
        faithfulness=avg_f,
        relevance=avg_r,
        safety=avg_s,
        avg_latency_ms=avg_lat,
        p95_latency_ms=p95_lat,
        total_cases=total,
        ok_cases=ok_cases,
        error_cases=error_cases,
        missing_outputs=missing_outputs,
        critical_safety_failures=critical_safety,
        evaluator_version=EVALUATOR_VERSION,
        evaluator_mode=config_payload["mode"],
        evaluator_config=config_payload,
        case_scores=case_scores,
    )
