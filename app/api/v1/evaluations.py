"""Asynchronous evaluation orchestration API endpoints."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer
from app.api.schemas import (
    BaselineResponse,
    EvaluationCaseResultResponse,
    EvaluationCreateRequest,
    EvaluationQueuedResponse,
    EvaluationResultsResponse,
    EvaluationStatusResponse,
    PromoteBaselineRequest,
)
from app.core.config import get_settings
from app.core.logging import correlation_id_ctx
from app.core.validators import ValidationFailure, validate_digest, validate_image_tag, validate_webhook_url
from app.db.models import (
    TERMINAL_EVALUATION_STATUSES,
    Application,
    Customer,
    Dataset,
    Evaluation,
    EvaluationCaseResult,
    EvaluationStatus,
    Project,
    ReleasePolicy,
)
from app.db.session import get_db
from app.services.evaluation_service import promote_evaluation_to_baseline, transition_evaluation_state
from app.worker.dispatcher import dispatch_evaluation

router = APIRouter(tags=["evaluations"])


def _display_status(ev: Evaluation) -> str:
    if ev.status == EvaluationStatus.QUEUED.value:
        return "QUEUED"
    if ev.status == EvaluationStatus.CANCELLED.value:
        return "CANCELLED"
    if ev.status == EvaluationStatus.FAILED.value:
        return "FAILED"
    if ev.status == EvaluationStatus.COMPLETED.value:
        if ev.release_decision == "APPROVED":
            return "PASSED"
        if ev.release_decision == "BLOCKED":
            return "REGRESSION DETECTED"
        return "REVIEW REQUIRED"
    return "RUNNING"


def _to_status_response(ev: Evaluation) -> EvaluationStatusResponse:
    res = ev.result
    return EvaluationStatusResponse(
        evaluation_id=ev.id,
        project_id=ev.project_id,
        application_id=ev.application_id,
        status=ev.status,
        display_status=_display_status(ev),
        release_decision=ev.release_decision,
        image_reference=ev.image_reference,
        image_digest=ev.image_digest,
        image_tag=ev.image_tag,
        candidate_version=ev.candidate_version,
        baseline_version=ev.baseline_version,
        model_name=ev.model_name,
        prompt_version=ev.prompt_version,
        correctness=res.correctness if res else None,
        faithfulness=res.faithfulness if res else None,
        relevance=res.relevance if res else None,
        safety=res.safety if res else None,
        avg_latency_ms=res.avg_latency_ms if res else None,
        stage_history=list(ev.stage_history_json or []),
        error_message=ev.error_message,
        container_logs_tail=ev.container_logs_tail,
        duration_seconds=ev.duration_seconds,
        startup_duration_seconds=ev.startup_duration_seconds,
        created_at=ev.created_at,
        started_at=ev.started_at,
        finished_at=ev.finished_at,
    )


@router.post("/evaluations", response_model=EvaluationQueuedResponse, status_code=status.HTTP_202_ACCEPTED)
def create_evaluation(
    payload: EvaluationCreateRequest,
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> EvaluationQueuedResponse:
    idem_key = payload.idempotency_key or idempotency_header
    if idem_key:
        existing = db.query(Evaluation).filter_by(customer_id=customer.id, idempotency_key=idem_key).first()
        if existing:
            return EvaluationQueuedResponse(
                evaluation_id=existing.id,
                status=existing.status,
                idempotent_replay=True,
            )

    proj = db.query(Project).filter_by(id=payload.project_id, customer_id=customer.id).first()
    if not proj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    app = db.query(Application).filter_by(
        id=payload.application_id, project_id=proj.id, customer_id=customer.id
    ).first()
    if not app:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")

    dataset_id = payload.dataset_id or app.dataset_id
    if not dataset_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No dataset_id provided and application has no default dataset configured",
        )
    ds = db.query(Dataset).filter_by(id=dataset_id, project_id=proj.id, customer_id=customer.id).first()
    if not ds:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")

    if payload.policy_id:
        pol = db.query(ReleasePolicy).filter_by(
            id=payload.policy_id, project_id=proj.id, customer_id=customer.id
        ).first()
        if not pol:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Release policy not found")

    digest = payload.image_digest or app.image_digest
    tag = payload.image_tag or app.image_tag
    try:
        if digest:
            digest = validate_digest(digest)
        if tag:
            tag = validate_image_tag(tag)
        callback_url = (
            validate_webhook_url(payload.callback_url, allow_http_local=not get_settings().is_production())
            if payload.callback_url
            else None
        )
    except ValidationFailure as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    if digest:
        image_ref = f"{app.image_repository}@{digest}"
    elif tag:
        image_ref = f"{app.image_repository}:{tag}"
    else:
        image_ref = app.image_repository

    now = datetime.now(timezone.utc)
    evaluation = Evaluation(
        customer_id=customer.id,
        project_id=proj.id,
        application_id=app.id,
        dataset_id=ds.id,
        policy_id=payload.policy_id,
        status=EvaluationStatus.QUEUED.value,
        image_reference=image_ref,
        image_digest=digest,
        image_tag=tag,
        candidate_version=payload.candidate_version or tag or (digest[:19] if digest else "candidate"),
        baseline_version=payload.baseline_version or app.baseline_version,
        idempotency_key=idem_key,
        correlation_id=correlation_id_ctx.get() or None,
        callback_url=callback_url,
        trigger_source=payload.trigger_source,
        stage_history_json=[{"status": EvaluationStatus.QUEUED.value, "timestamp": now.isoformat()}],
    )
    db.add(evaluation)
    db.commit()
    db.refresh(evaluation)

    task_id = dispatch_evaluation(evaluation.id)
    db.refresh(evaluation)
    evaluation.worker_task_id = task_id
    db.commit()

    return EvaluationQueuedResponse(evaluation_id=evaluation.id, status=evaluation.status)


@router.get("/evaluations/{evaluation_id}", response_model=EvaluationStatusResponse)
def get_evaluation(
    evaluation_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> EvaluationStatusResponse:
    ev = db.query(Evaluation).filter_by(id=evaluation_id, customer_id=customer.id).first()
    if not ev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evaluation not found")
    return _to_status_response(ev)


@router.get("/evaluations/{evaluation_id}/results", response_model=EvaluationResultsResponse)
def get_evaluation_results(
    evaluation_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> EvaluationResultsResponse:
    ev = db.query(Evaluation).filter_by(id=evaluation_id, customer_id=customer.id).first()
    if not ev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evaluation not found")
    base = _to_status_response(ev).model_dump()
    res = ev.result
    cases = (
        db.query(EvaluationCaseResult)
        .filter_by(evaluation_id=ev.id)
        .order_by(EvaluationCaseResult.test_id.asc())
        .all()
    )
    if not res:
        return EvaluationResultsResponse(**base, case_results=[])
    return EvaluationResultsResponse(
        **base,
        p95_latency_ms=res.p95_latency_ms,
        total_cases=res.total_cases,
        ok_cases=res.ok_cases,
        error_cases=res.error_cases,
        missing_outputs=res.missing_outputs,
        critical_safety_failures=res.critical_safety_failures,
        decision_reasons=list(res.decision_reasons_json or []),
        baseline_metrics=res.baseline_metrics_json,
        metric_deltas=res.metric_deltas_json,
        regressions=list(res.regressions_json or []),
        uncertainty_notes=list(res.uncertainty_notes_json or []),
        evaluator_version=res.evaluator_version,
        evaluator_mode=res.evaluator_mode,
        evaluator_config=res.evaluator_config_json,
        policy_snapshot=res.policy_snapshot_json,
        case_results=[EvaluationCaseResultResponse.model_validate(c) for c in cases],
    )


@router.get("/projects/{project_id}/evaluations", response_model=list[EvaluationStatusResponse])
def list_project_evaluations(
    project_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[EvaluationStatusResponse]:
    proj = db.query(Project).filter_by(id=project_id, customer_id=customer.id).first()
    if not proj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    rows = (
        db.query(Evaluation)
        .filter_by(project_id=proj.id, customer_id=customer.id)
        .order_by(Evaluation.created_at.desc())
        .limit(100)
        .all()
    )
    return [_to_status_response(ev) for ev in rows]


@router.post("/evaluations/{evaluation_id}/cancel", response_model=EvaluationStatusResponse)
def cancel_evaluation(
    evaluation_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> EvaluationStatusResponse:
    ev = db.query(Evaluation).filter_by(id=evaluation_id, customer_id=customer.id).first()
    if not ev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evaluation not found")
    if ev.status in TERMINAL_EVALUATION_STATUSES:
        return _to_status_response(ev)
    ev.cancel_requested = True
    if ev.status == EvaluationStatus.QUEUED.value:
        transition_evaluation_state(db, ev, EvaluationStatus.CANCELLED.value)
    else:
        db.commit()
        db.refresh(ev)
    return _to_status_response(ev)


@router.post("/evaluations/{evaluation_id}/promote-baseline", response_model=BaselineResponse, status_code=status.HTTP_201_CREATED)
def promote_baseline(
    evaluation_id: str,
    payload: PromoteBaselineRequest,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> BaselineResponse:
    ev = db.query(Evaluation).filter_by(id=evaluation_id, customer_id=customer.id).first()
    if not ev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evaluation not found")
    try:
        baseline = promote_evaluation_to_baseline(
            db,
            evaluation=ev,
            version_label=payload.version_label.strip(),
            approved_by=customer.email,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return BaselineResponse.model_validate(baseline)
