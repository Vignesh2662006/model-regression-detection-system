"""Celery application configuration for the isolated execution worker.

In production, start the worker as a separate container/host:
    celery -A app.worker.celery_app worker --loglevel=info --concurrency=2 -Q evaluations
"""
from __future__ import annotations

from app.core.config import get_settings

settings = get_settings()

try:
    from celery import Celery

    celery_app = Celery(
        "mrds_worker",
        broker=settings.effective_broker_url(),
        backend=settings.effective_result_backend(),
        include=["app.worker.tasks"],
    )
    celery_app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_soft_time_limit=settings.job_timeout_seconds,
        task_time_limit=settings.job_timeout_seconds + 30,
        task_default_queue="evaluations",
        timezone="UTC",
        enable_utc=True,
    )
except ImportError:
    celery_app = None
