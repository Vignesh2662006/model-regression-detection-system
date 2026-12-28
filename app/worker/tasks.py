"""Execution worker task implementing the isolated evaluation pipeline."""
from __future__ import annotations

from typing import Callable

from app.candidate_runner.docker_manager import DockerManager
from app.candidate_runner.docker_runner import ExecutionOutcome, execute_customer_image
from app.core.config import get_settings
from app.core.logging import (
    correlation_id_ctx,
    customer_id_ctx,
    evaluation_id_ctx,
    get_logger,
)
from app.db.models import (
    TERMINAL_EVALUATION_STATUSES,
    Application,
    Evaluation,
    EvaluationStatus,
)
from app.db import session as db_session
from app.services.evaluation_service import (
    build_execution_spec,
    finalize_evaluation,
    load_dataset_cases,
    notify_evaluation_started,
    transition_evaluation_state,
)
from app.worker.celery_app import celery_app

logger = get_logger(__name__)


def run_evaluation_job(
    evaluation_id: str,
    *,
    docker: DockerManager | None = None,
    executor: Callable = execute_customer_image,
) -> str:
    """Execute a queued evaluation job end-to-end with logging context, cancellation, and recovery."""
    db = db_session.SessionLocal()
    cid_tok = eid_tok = tid_tok = None
    try:
        evaluation = db.query(Evaluation).filter_by(id=evaluation_id).first()
        if not evaluation:
            logger.error("evaluation_not_found", extra={"evaluation_id": evaluation_id})
            return "NOT_FOUND"

        cid_tok = correlation_id_ctx.set(evaluation.correlation_id or evaluation.id)
        eid_tok = evaluation_id_ctx.set(evaluation.id)
        tid_tok = customer_id_ctx.set(evaluation.customer_id)

        if evaluation.status in TERMINAL_EVALUATION_STATUSES:
            return evaluation.status
        if evaluation.cancel_requested:
            transition_evaluation_state(db, evaluation, EvaluationStatus.CANCELLED.value)
            return EvaluationStatus.CANCELLED.value

        app = db.query(Application).filter_by(
            id=evaluation.application_id, customer_id=evaluation.customer_id
        ).first()
        if not app:
            transition_evaluation_state(
                db, evaluation, EvaluationStatus.FAILED.value, error_message="Application not found"
            )
            return EvaluationStatus.FAILED.value

        cases = load_dataset_cases(db, evaluation.dataset_id, evaluation.customer_id)
        if not cases:
            transition_evaluation_state(
                db,
                evaluation,
                EvaluationStatus.FAILED.value,
                error_message="Golden dataset is missing or contains zero test cases",
            )
            return EvaluationStatus.FAILED.value

        spec = build_execution_spec(db, evaluation, app)
        notify_evaluation_started(db, evaluation)

        def on_state(new_state: str, meta: dict | None = None) -> None:
            db.refresh(evaluation)
            if evaluation.status not in TERMINAL_EVALUATION_STATUSES:
                transition_evaluation_state(db, evaluation, new_state, metadata=meta)

        def is_cancelled() -> bool:
            db.refresh(evaluation)
            return bool(evaluation.cancel_requested)

        logger.info("worker_executing_evaluation", extra={"image": spec.image_repository})
        outcome: ExecutionOutcome = executor(
            spec,
            cases,
            docker=docker,
            on_state=on_state,
            is_cancelled=is_cancelled,
        )
        finalize_evaluation(db, evaluation, cases, outcome)
        return evaluation.status

    except Exception as exc:  # noqa: BLE001
        logger.exception("worker_unhandled_error", extra={"error": str(exc)})
        try:
            evaluation = db.query(Evaluation).filter_by(id=evaluation_id).first()
            if evaluation and evaluation.status not in TERMINAL_EVALUATION_STATUSES:
                transition_evaluation_state(
                    db, evaluation, EvaluationStatus.FAILED.value, error_message=str(exc)
                )
        except Exception:  # noqa: BLE001
            pass
        return EvaluationStatus.FAILED.value
    finally:
        if cid_tok is not None:
            correlation_id_ctx.reset(cid_tok)
        if eid_tok is not None:
            evaluation_id_ctx.reset(eid_tok)
        if tid_tok is not None:
            customer_id_ctx.reset(tid_tok)
        db.close()


def reap_stuck_evaluations(timeout_seconds: int | None = None) -> list[str]:
    """Mark evaluations stuck in non-terminal states past timeout as FAILED."""
    from datetime import datetime, timedelta, timezone

    cfg = get_settings()
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds or cfg.stuck_job_timeout_seconds)
    reaped: list[str] = []
    db = db_session.SessionLocal()
    try:
        candidates = (
            db.query(Evaluation)
            .filter(Evaluation.status.notin_(list(TERMINAL_EVALUATION_STATUSES)))
            .all()
        )
        for ev in candidates:
            ref_time = ev.started_at or ev.created_at
            if ref_time.tzinfo is None:
                ref_time = ref_time.replace(tzinfo=timezone.utc)
            if ref_time < cutoff:
                transition_evaluation_state(
                    db,
                    ev,
                    EvaluationStatus.FAILED.value,
                    error_message="Evaluation exceeded stuck-job timeout and was marked FAILED by reaper.",
                )
                reaped.append(ev.id)
        return reaped
    finally:
        db.close()


def cleanup_orphan_containers(docker: DockerManager | None = None) -> list[str]:
    """Remove MRDS-managed containers that do not correspond to any active evaluation."""
    dm = docker or DockerManager()
    db = db_session.SessionLocal()
    try:
        active_rows = (
            db.query(Evaluation.id)
            .filter(Evaluation.status.notin_(list(TERMINAL_EVALUATION_STATUSES)))
            .all()
        )
        active_ids = {row[0] for row in active_rows}
    finally:
        db.close()
    return dm.remove_orphan_containers(active_ids)


if celery_app is not None:
    settings = get_settings()

    @celery_app.task(
        name="mrds.run_evaluation",
        bind=True,
        max_retries=settings.worker_max_retries,
        retry_backoff=True,
        retry_backoff_max=120,
        retry_jitter=True,
    )
    def run_evaluation_celery_task(self, evaluation_id: str) -> str:
        try:
            return run_evaluation_job(evaluation_id)
        except Exception as exc:  # noqa: BLE001
            raise self.retry(exc=exc)

    @celery_app.task(name="mrds.reap_stuck_evaluations")
    def reap_stuck_evaluations_task() -> list[str]:
        return reap_stuck_evaluations()

    @celery_app.task(name="mrds.cleanup_orphan_containers")
    def cleanup_orphan_containers_task() -> list[str]:
        return cleanup_orphan_containers()
