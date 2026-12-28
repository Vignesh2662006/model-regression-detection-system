"""Queue dispatcher decoupling control plane API requests from execution workers."""
from __future__ import annotations

import threading
import uuid

from app.core.config import get_settings
from app.core.logging import get_logger
from app.worker.celery_app import celery_app
from app.worker.tasks import run_evaluation_job

logger = get_logger(__name__)


def dispatch_evaluation(evaluation_id: str) -> str:
    """Enqueue an evaluation job and return the task ID.

    Backends:
    - `celery`: Enqueues to Redis broker for the separate execution worker container.
    - `thread`: Starts a daemon background thread (zero-dependency async local mode).
    - `eager`:  Runs synchronously (tests).
    """
    settings = get_settings()
    backend = settings.queue_backend.strip().lower()

    if backend == "celery" and celery_app is not None:
        from app.worker.tasks import run_evaluation_celery_task
        async_result = run_evaluation_celery_task.delay(evaluation_id)
        logger.info("evaluation_enqueued_celery", extra={"evaluation_id": evaluation_id, "task_id": async_result.id})
        return str(async_result.id)

    if backend == "eager":
        task_id = f"eager-{uuid.uuid4().hex[:8]}"
        run_evaluation_job(evaluation_id)
        return task_id

    task_id = f"thread-{uuid.uuid4().hex[:8]}"
    thread = threading.Thread(
        target=run_evaluation_job,
        args=(evaluation_id,),
        name=f"eval-worker-{evaluation_id}",
        daemon=True,
    )
    thread.start()
    logger.info("evaluation_enqueued_thread", extra={"evaluation_id": evaluation_id, "task_id": task_id})
    return task_id
