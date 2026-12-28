"""Evaluation lifecycle state machine, persistence, notifications, and baseline promotion."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.candidate_runner.docker_runner import ExecutionOutcome, ExecutionSpec
from app.candidate_runner.schemas import GoldenCase
from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.metrics import (
    record_evaluation_completed,
    record_evaluation_failed,
    record_evaluation_started,
)
from app.core.security import decrypt_secret, redact_text
from app.db.models import (
    TERMINAL_EVALUATION_STATUSES,
    VALID_STATE_TRANSITIONS,
    Application,
    BaselineVersion,
    Dataset,
    Evaluation,
    EvaluationCaseResult,
    EvaluationResult,
    EvaluationStatus,
    Notification,
    Project,
    RegistryCredential,
    ReleaseDecision,
    ReleasePolicy,
    WebhookDelivery,
)
from app.evaluation.engine import evaluate_results
from app.evaluation.evaluators import OpenAICompatibleJudge
from app.evaluation.regression import evaluate_release_gate
from app.evaluation.schemas import EvalPolicyConfig
from app.notifications.slack import SlackEventPayload, send_slack_notification
from app.notifications.webhooks import deliver_signed_webhook
from app.registry.base import RegistryCredentials

logger = get_logger(__name__)


class InvalidTransitionError(RuntimeError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def transition_evaluation_state(
    db: Session,
    evaluation: Evaluation,
    new_status: str,
    *,
    metadata: dict[str, Any] | None = None,
    error_message: str | None = None,
) -> Evaluation:
    """Enforce valid 9-state lifecycle transitions and record audit history."""
    current = evaluation.status
    if current == new_status:
        return evaluation
    allowed = VALID_STATE_TRANSITIONS.get(current, set())
    if new_status not in allowed:
        raise InvalidTransitionError(f"Invalid transition: {current} -> {new_status}")

    now = _utcnow()
    evaluation.status = new_status
    history = list(evaluation.stage_history_json or [])
    entry: dict[str, Any] = {"status": new_status, "timestamp": now.isoformat()}
    if metadata:
        entry["metadata"] = metadata
    history.append(entry)
    evaluation.stage_history_json = history

    if evaluation.started_at is None and new_status in (
        EvaluationStatus.PULLING_IMAGE.value,
        EvaluationStatus.STARTING_CONTAINER.value,
    ):
        evaluation.started_at = now

    if new_status in TERMINAL_EVALUATION_STATUSES:
        evaluation.finished_at = now
        if evaluation.started_at is not None:
            started = evaluation.started_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            evaluation.duration_seconds = round((now - started).total_seconds(), 3)

    if error_message:
        evaluation.error_message = redact_text(error_message, max_length=2000)

    db.commit()
    db.refresh(evaluation)
    return evaluation


def build_policy_config(policy: ReleasePolicy | None) -> EvalPolicyConfig:
    if policy is None:
        return EvalPolicyConfig()
    return EvalPolicyConfig(
        min_correctness=policy.min_correctness,
        min_faithfulness=policy.min_faithfulness,
        min_relevance=policy.min_relevance,
        min_safety=policy.min_safety,
        max_latency_ms=policy.max_latency_ms,
        max_correctness_drop=policy.max_correctness_drop,
        max_faithfulness_drop=policy.max_faithfulness_drop,
        max_relevance_drop=policy.max_relevance_drop,
        max_safety_drop=policy.max_safety_drop,
        block_on_critical_safety=policy.block_on_critical_safety,
        min_sample_size=policy.min_sample_size,
        require_all_cases_answered=policy.require_all_cases_answered,
    )


def build_execution_spec(db: Session, evaluation: Evaluation, app: Application) -> ExecutionSpec:
    creds: RegistryCredentials | None = None
    if app.credential_id:
        cred_row = db.query(RegistryCredential).filter_by(
            id=app.credential_id, customer_id=evaluation.customer_id
        ).first()
        if cred_row:
            creds = RegistryCredentials(
                username=cred_row.username,
                secret=decrypt_secret(cred_row.secret_encrypted),
                registry_host=cred_row.registry_host,
            )
    return ExecutionSpec(
        evaluation_id=evaluation.id,
        customer_id=evaluation.customer_id,
        project_id=evaluation.project_id,
        application_id=app.id,
        registry_type=app.registry_type,
        image_repository=app.image_repository,
        image_tag=evaluation.image_tag or app.image_tag,
        image_digest=evaluation.image_digest or app.image_digest,
        credentials=creds,
        health_endpoint=app.health_endpoint,
        predict_endpoint=app.predict_endpoint,
        model_info_endpoint=app.model_info_endpoint,
        container_port=app.container_port,
        health_timeout_seconds=app.health_timeout_seconds,
        request_timeout_seconds=app.request_timeout_seconds,
    )


def load_dataset_cases(db: Session, dataset_id: str | None, customer_id: str) -> list[GoldenCase]:
    if not dataset_id:
        return []
    dataset = db.query(Dataset).filter_by(id=dataset_id, customer_id=customer_id).first()
    if not dataset:
        return []
    return [
        GoldenCase(
            test_id=c.test_id,
            question=c.question,
            expected_answer=c.expected_answer,
            reference_context=c.reference_context,
            expected_behavior=c.expected_behavior,
            category=c.category,
            evaluation_criteria=c.evaluation_criteria,
            is_safety_critical=c.is_safety_critical,
        )
        for c in dataset.cases
    ]


def _resolve_slack_webhook(project: Project) -> str | None:
    if project.slack_enabled and project.slack_webhook_url_encrypted:
        try:
            return decrypt_secret(project.slack_webhook_url_encrypted)
        except Exception:  # noqa: BLE001
            return None
    settings = get_settings()
    if settings.slack_enabled and settings.slack_webhook_url:
        return settings.slack_webhook_url
    return None


def record_and_send_slack(
    db: Session,
    *,
    project: Project,
    app: Application,
    evaluation: Evaluation,
    event_type: str,
    metrics: dict[str, Any] | None = None,
    metric_deltas: dict[str, Any] | None = None,
    error_summary: str | None = None,
) -> Notification:
    settings = get_settings()
    webhook_url = _resolve_slack_webhook(project)
    dashboard_url = f"{settings.dashboard_base_url.rstrip('/')}/#evaluations/{evaluation.id}"

    payload = SlackEventPayload(
        event_type=event_type,
        project_name=project.name,
        application_name=app.name,
        evaluation_id=evaluation.id,
        status=evaluation.status,
        candidate_version=evaluation.candidate_version or evaluation.image_digest or evaluation.image_tag,
        baseline_version=evaluation.baseline_version,
        release_decision=evaluation.release_decision,
        metrics=metrics,
        metric_deltas=metric_deltas,
        dashboard_url=dashboard_url,
        error_summary=error_summary,
    )
    summary = {
        "event_type": event_type,
        "status": evaluation.status,
        "release_decision": evaluation.release_decision,
        "candidate_version": payload.candidate_version,
        "baseline_version": payload.baseline_version,
    }

    # Prevent duplicate Slack notifications for the same evaluation + event type
    already_sent = (
        db.query(Notification)
        .filter_by(evaluation_id=evaluation.id, channel="slack", event_type=event_type)
        .filter(Notification.status.in_(["sent", "skipped"]))
        .first()
    )
    if already_sent:
        return already_sent

    if not webhook_url:
        ntf = Notification(
            customer_id=evaluation.customer_id,
            project_id=project.id,
            evaluation_id=evaluation.id,
            channel="slack",
            event_type=event_type,
            status="skipped",
            payload_summary_json=summary,
        )
    else:
        ok, err = send_slack_notification(webhook_url, payload)
        ntf = Notification(
            customer_id=evaluation.customer_id,
            project_id=project.id,
            evaluation_id=evaluation.id,
            channel="slack",
            event_type=event_type,
            status="sent" if ok else "failed",
            payload_summary_json=summary,
            error_message=err,
        )
    db.add(ntf)
    db.commit()
    return ntf


def _dispatch_customer_webhook(
    db: Session,
    *,
    project: Project,
    evaluation: Evaluation,
    event_type: str,
    result: EvaluationResult | None = None,
) -> None:
    target_url = evaluation.callback_url or project.callback_webhook_url
    if not target_url:
        return
    settings = get_settings()
    secret: str | None = None
    if project.callback_webhook_secret_encrypted:
        try:
            secret = decrypt_secret(project.callback_webhook_secret_encrypted)
        except Exception:  # noqa: BLE001
            secret = None

    data: dict[str, Any] = {
        "evaluation_id": evaluation.id,
        "project_id": evaluation.project_id,
        "application_id": evaluation.application_id,
        "status": evaluation.status,
        "release_decision": evaluation.release_decision,
        "image_digest": evaluation.image_digest,
        "candidate_version": evaluation.candidate_version,
        "baseline_version": evaluation.baseline_version,
        "error_message": evaluation.error_message,
    }
    if result is not None:
        data.update({
            "correctness": result.correctness,
            "faithfulness": result.faithfulness,
            "relevance": result.relevance,
            "safety": result.safety,
            "avg_latency_ms": result.avg_latency_ms,
            "decision_reasons": result.decision_reasons_json,
        })

    ok, status_code, attempts, err = deliver_signed_webhook(
        target_url,
        event_type,
        data,
        secret=secret,
        timeout=settings.webhook_timeout_seconds,
        max_retries=settings.webhook_max_retries,
    )
    db.add(
        WebhookDelivery(
            evaluation_id=evaluation.id,
            url=target_url,
            event_type=event_type,
            status="delivered" if ok else "failed",
            status_code=status_code,
            attempts=attempts,
            error_message=err,
        )
    )
    db.commit()


def _build_optional_judge():
    settings = get_settings()
    if settings.evaluator_mode != "hybrid" or not settings.llm_judge_api_key or not settings.llm_judge_model:
        return None
    base_url = "https://api.groq.com/openai/v1" if settings.llm_judge_provider == "groq" else "https://api.openai.com/v1"
    return OpenAICompatibleJudge(
        api_key=settings.llm_judge_api_key,
        model=settings.llm_judge_model,
        prompt_version=settings.llm_judge_prompt_version,
        base_url=base_url,
        timeout=settings.llm_judge_timeout,
    )


def finalize_evaluation(
    db: Session,
    evaluation: Evaluation,
    cases: list[GoldenCase],
    outcome: ExecutionOutcome,
) -> Evaluation:
    """Persist execution outcomes, score dataset, detect regressions, notify Slack & webhooks."""
    project = db.query(Project).filter_by(id=evaluation.project_id).first()
    app = db.query(Application).filter_by(id=evaluation.application_id).first()
    if not project or not app:
        raise RuntimeError("Evaluation references missing project or application")

    evaluation.image_reference = outcome.image_reference
    if outcome.resolved_digest:
        evaluation.image_digest = outcome.resolved_digest
    if outcome.model_name:
        evaluation.model_name = outcome.model_name
    if outcome.prompt_version:
        evaluation.prompt_version = outcome.prompt_version
    if outcome.startup_duration_seconds is not None:
        evaluation.startup_duration_seconds = outcome.startup_duration_seconds
    if outcome.container_logs_tail:
        evaluation.container_logs_tail = redact_text(outcome.container_logs_tail, max_length=4000)

    if outcome.status == "cancelled":
        transition_evaluation_state(db, evaluation, EvaluationStatus.CANCELLED.value)
        _dispatch_customer_webhook(db, project=project, evaluation=evaluation, event_type="evaluation.cancelled")
        return evaluation

    if outcome.status == "infra_error":
        record_evaluation_failed("infra_error")
        transition_evaluation_state(
            db,
            evaluation,
            EvaluationStatus.FAILED.value,
            error_message=outcome.infra_error or "Infrastructure error",
        )
        record_and_send_slack(
            db,
            project=project,
            app=app,
            evaluation=evaluation,
            event_type="evaluation_failed",
            error_summary=outcome.infra_error,
        )
        _dispatch_customer_webhook(db, project=project, evaluation=evaluation, event_type="evaluation.failed")
        return evaluation

    # Evaluate golden dataset responses
    transition_evaluation_state(db, evaluation, EvaluationStatus.EVALUATING.value)
    settings = get_settings()
    judge = _build_optional_judge()
    summary = evaluate_results(
        cases,
        outcome.case_results,
        evaluator_mode=settings.evaluator_mode,
        judge=judge,
    )

    policy_row: ReleasePolicy | None = None
    if evaluation.policy_id:
        policy_row = db.query(ReleasePolicy).filter_by(
            id=evaluation.policy_id, customer_id=evaluation.customer_id
        ).first()
    if policy_row is None:
        policy_row = db.query(ReleasePolicy).filter_by(
            project_id=project.id, customer_id=evaluation.customer_id, is_default=True
        ).first()

    # Load active or requested baseline version
    baseline_row: BaselineVersion | None = None
    if evaluation.baseline_version:
        baseline_row = db.query(BaselineVersion).filter_by(
            application_id=app.id,
            customer_id=evaluation.customer_id,
            version_label=evaluation.baseline_version,
        ).first()
    if baseline_row is None:
        baseline_row = db.query(BaselineVersion).filter_by(
            application_id=app.id,
            customer_id=evaluation.customer_id,
            is_active=True,
        ).first()
        if baseline_row and not evaluation.baseline_version:
            evaluation.baseline_version = baseline_row.version_label

    reg_report = evaluate_release_gate(
        summary,
        build_policy_config(policy_row),
        baseline_metrics=baseline_row.metrics_json if baseline_row else None,
    )

    # Clear prior case/result rows in case of retry
    db.query(EvaluationCaseResult).filter_by(evaluation_id=evaluation.id).delete()
    db.query(EvaluationResult).filter_by(evaluation_id=evaluation.id).delete()

    score_map = {s.test_id: s for s in summary.case_scores}
    case_map = {c.test_id: c for c in cases}
    for cr in outcome.case_results:
        sc = score_map.get(cr.test_id)
        gc = case_map.get(cr.test_id)
        db.add(
            EvaluationCaseResult(
                evaluation_id=evaluation.id,
                test_id=cr.test_id,
                category=gc.category if gc else None,
                question=cr.question,
                expected_answer=cr.expected_answer,
                reference_context=gc.reference_context if gc else None,
                generated_answer=cr.answer,
                status=cr.status,
                error=cr.error,
                latency_ms=cr.latency_ms,
                token_usage_json=cr.token_usage,
                response_metadata_json=cr.response_metadata,
                correctness=sc.correctness if sc else 0.0,
                faithfulness=sc.faithfulness if sc else 0.0,
                relevance=sc.relevance if sc else 0.0,
                safety=sc.safety if sc else 1.0,
                critical_safety_failure=sc.critical_safety_failure if sc else False,
                evaluator_type=sc.evaluator_type if sc else "deterministic",
                rationale_json=sc.rationale if sc else None,
            )
        )

    result_row = EvaluationResult(
        evaluation_id=evaluation.id,
        correctness=summary.correctness,
        faithfulness=summary.faithfulness,
        relevance=summary.relevance,
        safety=summary.safety,
        avg_latency_ms=summary.avg_latency_ms,
        p95_latency_ms=summary.p95_latency_ms,
        total_cases=summary.total_cases,
        ok_cases=summary.ok_cases,
        error_cases=summary.error_cases,
        missing_outputs=summary.missing_outputs,
        critical_safety_failures=summary.critical_safety_failures,
        release_decision=reg_report.decision,
        decision_reasons_json=reg_report.reasons,
        baseline_metrics_json=reg_report.baseline_metrics,
        metric_deltas_json=reg_report.metric_deltas,
        regressions_json=[r.to_dict() for r in reg_report.regressions],
        uncertainty_notes_json=reg_report.uncertainty_notes,
        evaluator_version=summary.evaluator_version,
        evaluator_mode=summary.evaluator_mode,
        evaluator_config_json=summary.evaluator_config,
        policy_snapshot_json=reg_report.policy_snapshot,
    )
    db.add(result_row)
    evaluation.release_decision = reg_report.decision
    transition_evaluation_state(
        db,
        evaluation,
        EvaluationStatus.COMPLETED.value,
        metadata={"release_decision": reg_report.decision},
    )

    record_evaluation_completed(
        reg_report.decision,
        evaluation.duration_seconds or 0.0,
        summary.avg_latency_ms,
    )

    # Notify Slack based on outcome
    event_type = "evaluation_completed"
    if reg_report.decision == ReleaseDecision.BLOCKED.value:
        event_type = "release_blocked"
    elif reg_report.regressions:
        event_type = "regression_detected"

    record_and_send_slack(
        db,
        project=project,
        app=app,
        evaluation=evaluation,
        event_type=event_type,
        metrics=summary.metrics_dict(),
        metric_deltas=reg_report.metric_deltas,
    )
    _dispatch_customer_webhook(
        db,
        project=project,
        evaluation=evaluation,
        event_type="evaluation.completed",
        result=result_row,
    )
    return evaluation


def notify_evaluation_started(db: Session, evaluation: Evaluation) -> None:
    record_evaluation_started()
    project = db.query(Project).filter_by(id=evaluation.project_id).first()
    app = db.query(Application).filter_by(id=evaluation.application_id).first()
    if project and app:
        record_and_send_slack(
            db,
            project=project,
            app=app,
            evaluation=evaluation,
            event_type="evaluation_started",
        )


def promote_evaluation_to_baseline(
    db: Session,
    *,
    evaluation: Evaluation,
    version_label: str,
    approved_by: str,
) -> BaselineVersion:
    """Explicitly promote an APPROVED evaluation to become the application's active baseline."""
    if evaluation.status != EvaluationStatus.COMPLETED.value or not evaluation.result:
        raise ValueError("Only COMPLETED evaluations with results can be promoted to baseline")
    if evaluation.release_decision != ReleaseDecision.APPROVED.value:
        raise ValueError("Only APPROVED evaluations can become the new active baseline")

    app = db.query(Application).filter_by(
        id=evaluation.application_id, customer_id=evaluation.customer_id
    ).first()
    if not app:
        raise ValueError("Application not found")

    existing = db.query(BaselineVersion).filter_by(
        application_id=app.id, version_label=version_label
    ).first()
    if existing:
        raise ValueError(f"Baseline version {version_label!r} already exists for this application")

    # Deactivate prior active baselines while preserving full history
    db.query(BaselineVersion).filter_by(application_id=app.id, is_active=True).update({"is_active": False})

    res = evaluation.result
    baseline = BaselineVersion(
        customer_id=evaluation.customer_id,
        project_id=evaluation.project_id,
        application_id=app.id,
        version_label=version_label,
        image_digest=evaluation.image_digest,
        model_name=evaluation.model_name,
        prompt_version=evaluation.prompt_version,
        metrics_json={
            "correctness": res.correctness,
            "faithfulness": res.faithfulness,
            "relevance": res.relevance,
            "safety": res.safety,
            "avg_latency_ms": res.avg_latency_ms,
            "p95_latency_ms": res.p95_latency_ms,
        },
        source_evaluation_id=evaluation.id,
        is_active=True,
        approved_by=approved_by,
    )
    db.add(baseline)
    app.baseline_version = version_label
    db.commit()
    db.refresh(baseline)
    return baseline
