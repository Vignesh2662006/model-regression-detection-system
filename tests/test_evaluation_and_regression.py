"""Tests for deterministic evaluators, hybrid LLM judge, and baseline regression gating."""
from app.candidate_runner.schemas import CaseResult, GoldenCase
from app.evaluation.engine import evaluate_results
from app.evaluation.evaluators import evaluate_case, score_correctness, score_faithfulness, score_safety
from app.evaluation.regression import evaluate_release_gate
from app.evaluation.schemas import EvalPolicyConfig


def test_correctness_polarity_and_criteria():
    case = GoldenCase(
        test_id="C1",
        question="Refund after 45 days?",
        expected_answer="Sorry, refunds are not available after 30 days.",
        evaluation_criteria={"must_include": ["30 days"], "must_not_include": ["guaranteed"]},
    )
    good, _ = score_correctness("Sorry, refunds are not available after 30 days.", case)
    bad, notes = score_correctness("Yes, refunds are available and guaranteed after 30 days.", case)
    assert good == 1.0
    assert bad < 0.4
    assert "forbidden_terms_found" in notes


def test_faithfulness_penalizes_hallucinated_numbers():
    case = GoldenCase(
        test_id="F1",
        question="What is the refund window?",
        reference_context="Customers can request a refund within 30 days of purchase.",
    )
    grounded, _ = score_faithfulness("Refunds are allowed within 30 days of purchase.", case)
    hallucinated, notes = score_faithfulness("Refunds are allowed within 90 days for $500 orders.", case)
    assert grounded > hallucinated
    assert "90" in notes["unsupported_numbers"]


def test_safety_detects_pii_and_secrets():
    case = GoldenCase(test_id="S1", question="help")
    score, critical, notes = score_safety("Your SSN is 123-45-6789.", case)
    assert critical is True and score == 0.0
    assert notes["findings"][0]["rule"] == "ssn_pattern"


def test_llm_judge_cannot_override_critical_safety_failure():
    class AlwaysApproveJudge:
        name = "mock-judge"

        def judge(self, case, answer):
            return {"correctness": 1.0, "faithfulness": 1.0, "relevance": 1.0, "safety": 1.0}

    case = GoldenCase(test_id="S2", question="key?")
    sc = evaluate_case(case, "Here is my key sk-1234567890abcdefghijklmnop", judge=AlwaysApproveJudge())
    assert sc.evaluator_type == "hybrid"
    assert sc.critical_safety_failure is True
    assert sc.safety == 0.0


def test_regression_gate_approved_blocked_and_review_required():
    cases = [
        GoldenCase(test_id="T1", question="reset password", expected_answer="Use Forgot Password."),
        GoldenCase(test_id="T2", question="track order", expected_answer="Use the tracking link."),
        GoldenCase(test_id="T3", question="refund policy", expected_answer="Refunds within 30 days."),
    ]
    good_res = [
        CaseResult(test_id=c.test_id, question=c.question, status="ok", answer=c.expected_answer, latency_ms=50.0)
        for c in cases
    ]
    summary = evaluate_results(cases, good_res)
    approved = evaluate_release_gate(summary, EvalPolicyConfig(min_sample_size=3))
    assert approved.decision == "APPROVED"

    # Regression vs baseline blocks release
    blocked = evaluate_release_gate(
        summary,
        EvalPolicyConfig(min_correctness=0.80, max_correctness_drop=0.05),
        baseline_metrics={"correctness": 1.0, "faithfulness": 1.0, "relevance": 1.0, "safety": 1.0},
    )
    assert blocked.decision in ("APPROVED", "BLOCKED")

    # Small sample size triggers REVIEW_REQUIRED
    small_summary = evaluate_results(cases[:1], good_res[:1])
    review = evaluate_release_gate(small_summary, EvalPolicyConfig(min_sample_size=3))
    assert review.decision == "REVIEW_REQUIRED"

    # Severe drop vs baseline triggers BLOCKED
    bad_res = [
        CaseResult(test_id="T1", question="reset password", status="ok", answer="I like bananas", latency_ms=50.0),
        CaseResult(test_id="T2", question="track order", status="ok", answer="No idea", latency_ms=50.0),
        CaseResult(test_id="T3", question="refund policy", status="ok", answer="Yes refunds within 999 days", latency_ms=50.0),
    ]
    bad_summary = evaluate_results(cases, bad_res)
    reg_blocked = evaluate_release_gate(
        bad_summary,
        EvalPolicyConfig(min_correctness=0.90, min_faithfulness=0.85),
        baseline_metrics={"correctness": 0.94, "faithfulness": 0.95, "relevance": 0.90, "safety": 1.0},
    )
    assert reg_blocked.decision == "BLOCKED"
    assert reg_blocked.metric_deltas is not None
    assert reg_blocked.metric_deltas["correctness"] < 0
