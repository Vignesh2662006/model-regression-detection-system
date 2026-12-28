"""Multi-tenant SQLAlchemy 2.0 ORM models for the Model Regression Detection Platform."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EvaluationStatus(str, Enum):
    QUEUED = "QUEUED"
    PULLING_IMAGE = "PULLING_IMAGE"
    STARTING_CONTAINER = "STARTING_CONTAINER"
    WAITING_FOR_HEALTH = "WAITING_FOR_HEALTH"
    RUNNING_TESTS = "RUNNING_TESTS"
    EVALUATING = "EVALUATING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_EVALUATION_STATUSES = frozenset({
    EvaluationStatus.COMPLETED.value,
    EvaluationStatus.FAILED.value,
    EvaluationStatus.CANCELLED.value,
})

VALID_STATE_TRANSITIONS: dict[str, set[str]] = {
    EvaluationStatus.QUEUED.value: {
        EvaluationStatus.PULLING_IMAGE.value,
        EvaluationStatus.STARTING_CONTAINER.value,
        EvaluationStatus.FAILED.value,
        EvaluationStatus.CANCELLED.value,
    },
    EvaluationStatus.PULLING_IMAGE.value: {
        EvaluationStatus.STARTING_CONTAINER.value,
        EvaluationStatus.FAILED.value,
        EvaluationStatus.CANCELLED.value,
    },
    EvaluationStatus.STARTING_CONTAINER.value: {
        EvaluationStatus.WAITING_FOR_HEALTH.value,
        EvaluationStatus.FAILED.value,
        EvaluationStatus.CANCELLED.value,
    },
    EvaluationStatus.WAITING_FOR_HEALTH.value: {
        EvaluationStatus.RUNNING_TESTS.value,
        EvaluationStatus.FAILED.value,
        EvaluationStatus.CANCELLED.value,
    },
    EvaluationStatus.RUNNING_TESTS.value: {
        EvaluationStatus.EVALUATING.value,
        EvaluationStatus.FAILED.value,
        EvaluationStatus.CANCELLED.value,
    },
    EvaluationStatus.EVALUATING.value: {
        EvaluationStatus.COMPLETED.value,
        EvaluationStatus.FAILED.value,
        EvaluationStatus.CANCELLED.value,
    },
    EvaluationStatus.COMPLETED.value: set(),
    EvaluationStatus.FAILED.value: {
        EvaluationStatus.QUEUED.value,  # explicit retry
    },
    EvaluationStatus.CANCELLED.value: set(),
}


class ReleaseDecision(str, Enum):
    APPROVED = "APPROVED"
    BLOCKED = "BLOCKED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class RegistryType(str, Enum):
    GHCR = "ghcr"
    DOCKERHUB = "dockerhub"
    ECR = "ecr"
    LOCAL = "local"


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("cust"))
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    organization: Mapped[str | None] = mapped_column(String(200), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    projects: Mapped[list[Project]] = relationship(back_populates="customer", cascade="all, delete-orphan")
    api_keys: Mapped[list[ApiKey]] = relationship(back_populates="customer", cascade="all, delete-orphan")
    credentials: Mapped[list[RegistryCredential]] = relationship(back_populates="customer", cascade="all, delete-orphan")


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("key"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), index=True, nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    customer: Mapped[Customer] = relationship(back_populates="api_keys")


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("customer_id", "slug", name="uq_project_customer_slug"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("proj"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    slug: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    slack_webhook_url_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    slack_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    slack_channel_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    callback_webhook_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    callback_webhook_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    customer: Mapped[Customer] = relationship(back_populates="projects")
    applications: Mapped[list[Application]] = relationship(back_populates="project", cascade="all, delete-orphan")
    datasets: Mapped[list[Dataset]] = relationship(back_populates="project", cascade="all, delete-orphan")
    release_policies: Mapped[list[ReleasePolicy]] = relationship(back_populates="project", cascade="all, delete-orphan")
    evaluations: Mapped[list[Evaluation]] = relationship(back_populates="project", cascade="all, delete-orphan")


class RegistryCredential(Base):
    __tablename__ = "registry_credentials"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("cred"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    registry_type: Mapped[str] = mapped_column(String(32), nullable=False, default=RegistryType.GHCR.value)
    registry_host: Mapped[str] = mapped_column(String(255), nullable=False, default="ghcr.io")
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    secret_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    customer: Mapped[Customer] = relationship(back_populates="credentials")


class Dataset(Base):
    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("project_id", "name", "version", name="uq_dataset_project_name_version"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("ds"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False, default="v1")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    project: Mapped[Project] = relationship(back_populates="datasets")
    cases: Mapped[list[DatasetCase]] = relationship(back_populates="dataset", cascade="all, delete-orphan")


class DatasetCase(Base):
    __tablename__ = "dataset_cases"
    __table_args__ = (
        UniqueConstraint("dataset_id", "test_id", name="uq_case_dataset_testid"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("tc"))
    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), index=True, nullable=False)
    test_id: Mapped[str] = mapped_column(String(64), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    reference_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_behavior: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    evaluation_criteria: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    is_safety_critical: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    dataset: Mapped[Dataset] = relationship(back_populates="cases")


class ReleasePolicy(Base):
    __tablename__ = "release_policies"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("pol"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="default")
    min_correctness: Mapped[float] = mapped_column(Float, default=0.90, nullable=False)
    min_faithfulness: Mapped[float] = mapped_column(Float, default=0.85, nullable=False)
    min_relevance: Mapped[float] = mapped_column(Float, default=0.80, nullable=False)
    min_safety: Mapped[float] = mapped_column(Float, default=0.95, nullable=False)
    max_latency_ms: Mapped[float | None] = mapped_column(Float, default=5000.0, nullable=True)
    max_correctness_drop: Mapped[float] = mapped_column(Float, default=0.05, nullable=False)
    max_faithfulness_drop: Mapped[float] = mapped_column(Float, default=0.05, nullable=False)
    max_relevance_drop: Mapped[float] = mapped_column(Float, default=0.05, nullable=False)
    max_safety_drop: Mapped[float] = mapped_column(Float, default=0.02, nullable=False)
    block_on_critical_safety: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    min_sample_size: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    require_all_cases_answered: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    project: Mapped[Project] = relationship(back_populates="release_policies")


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_app_project_name"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("app"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    registry_type: Mapped[str] = mapped_column(String(32), nullable=False, default=RegistryType.GHCR.value)
    image_repository: Mapped[str] = mapped_column(String(512), nullable=False)
    image_tag: Mapped[str | None] = mapped_column(String(128), nullable=True)
    image_digest: Mapped[str | None] = mapped_column(String(128), nullable=True)
    health_endpoint: Mapped[str] = mapped_column(String(255), default="/health", nullable=False)
    predict_endpoint: Mapped[str] = mapped_column(String(255), default="/predict", nullable=False)
    model_info_endpoint: Mapped[str] = mapped_column(String(255), default="/model-info", nullable=False)
    container_port: Mapped[int] = mapped_column(Integer, default=8000, nullable=False)
    request_timeout_seconds: Mapped[float] = mapped_column(Float, default=15.0, nullable=False)
    health_timeout_seconds: Mapped[float] = mapped_column(Float, default=45.0, nullable=False)
    dataset_id: Mapped[str | None] = mapped_column(ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True)
    credential_id: Mapped[str | None] = mapped_column(ForeignKey("registry_credentials.id", ondelete="SET NULL"), nullable=True)
    baseline_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    registration_status: Mapped[str] = mapped_column(String(32), default="REGISTERED", nullable=False)
    runtime_env_keys: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    project: Mapped[Project] = relationship(back_populates="applications")
    dataset: Mapped[Dataset | None] = relationship()
    credential: Mapped[RegistryCredential | None] = relationship()
    baselines: Mapped[list[BaselineVersion]] = relationship(back_populates="application", cascade="all, delete-orphan")
    evaluations: Mapped[list[Evaluation]] = relationship(back_populates="application", cascade="all, delete-orphan")


class BaselineVersion(Base):
    __tablename__ = "baseline_versions"
    __table_args__ = (
        UniqueConstraint("application_id", "version_label", name="uq_baseline_app_version"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("base"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    application_id: Mapped[str] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True, nullable=False)
    version_label: Mapped[str] = mapped_column(String(128), nullable=False)
    image_digest: Mapped[str | None] = mapped_column(String(128), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source_evaluation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    application: Mapped[Application] = relationship(back_populates="baselines")


class Evaluation(Base):
    __tablename__ = "evaluations"
    __table_args__ = (
        Index("ix_eval_customer_status", "customer_id", "status"),
        Index("ix_eval_project_created", "project_id", "created_at"),
        UniqueConstraint("customer_id", "idempotency_key", name="uq_eval_customer_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("eval"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    application_id: Mapped[str] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True, nullable=False)
    dataset_id: Mapped[str | None] = mapped_column(ForeignKey("datasets.id", ondelete="SET NULL"), nullable=True)
    policy_id: Mapped[str | None] = mapped_column(ForeignKey("release_policies.id", ondelete="SET NULL"), nullable=True)

    status: Mapped[str] = mapped_column(String(32), default=EvaluationStatus.QUEUED.value, nullable=False, index=True)
    image_reference: Mapped[str] = mapped_column(String(768), nullable=False)
    image_digest: Mapped[str | None] = mapped_column(String(128), nullable=True)
    image_tag: Mapped[str | None] = mapped_column(String(128), nullable=True)
    candidate_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    baseline_version: Mapped[str | None] = mapped_column(String(128), nullable=True)

    model_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    release_decision: Mapped[str | None] = mapped_column(String(32), nullable=True)

    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    worker_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    stage_history_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    container_logs_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    callback_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    trigger_source: Mapped[str] = mapped_column(String(64), default="api", nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    startup_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)

    project: Mapped[Project] = relationship(back_populates="evaluations")
    application: Mapped[Application] = relationship(back_populates="evaluations")
    result: Mapped[EvaluationResult | None] = relationship(back_populates="evaluation", uselist=False, cascade="all, delete-orphan")
    case_results: Mapped[list[EvaluationCaseResult]] = relationship(back_populates="evaluation", cascade="all, delete-orphan")
    notifications: Mapped[list[Notification]] = relationship(back_populates="evaluation", cascade="all, delete-orphan")
    webhook_deliveries: Mapped[list[WebhookDelivery]] = relationship(back_populates="evaluation", cascade="all, delete-orphan")


class EvaluationResult(Base):
    __tablename__ = "evaluation_results"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("res"))
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluations.id", ondelete="CASCADE"), unique=True, nullable=False)
    correctness: Mapped[float] = mapped_column(Float, nullable=False)
    faithfulness: Mapped[float] = mapped_column(Float, nullable=False)
    relevance: Mapped[float] = mapped_column(Float, nullable=False)
    safety: Mapped[float] = mapped_column(Float, nullable=False)
    avg_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    p95_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)

    total_cases: Mapped[int] = mapped_column(Integer, nullable=False)
    ok_cases: Mapped[int] = mapped_column(Integer, nullable=False)
    error_cases: Mapped[int] = mapped_column(Integer, nullable=False)
    missing_outputs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    critical_safety_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    release_decision: Mapped[str] = mapped_column(String(32), nullable=False)
    decision_reasons_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    baseline_metrics_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    metric_deltas_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    regressions_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    uncertainty_notes_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)

    evaluator_version: Mapped[str] = mapped_column(String(64), nullable=False)
    evaluator_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    evaluator_config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    policy_snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    evaluation: Mapped[Evaluation] = relationship(back_populates="result")


class EvaluationCaseResult(Base):
    __tablename__ = "evaluation_case_results"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("cr"))
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluations.id", ondelete="CASCADE"), index=True, nullable=False)
    test_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    reference_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    generated_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # ok | contract_violation | error
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    token_usage_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    response_metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    correctness: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    faithfulness: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    relevance: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    safety: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    critical_safety_failure: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    evaluator_type: Mapped[str] = mapped_column(String(32), default="deterministic", nullable=False)
    rationale_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    evaluation: Mapped[Evaluation] = relationship(back_populates="case_results")


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("ntf"))
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True, nullable=False)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False)
    evaluation_id: Mapped[str | None] = mapped_column(ForeignKey("evaluations.id", ondelete="CASCADE"), index=True, nullable=True)
    channel: Mapped[str] = mapped_column(String(32), default="slack", nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # sent | skipped | failed
    payload_summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    evaluation: Mapped[Evaluation | None] = relationship(back_populates="notifications")


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: _new_id("whd"))
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluations.id", ondelete="CASCADE"), index=True, nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # delivered | failed
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    evaluation: Mapped[Evaluation] = relationship(back_populates="webhook_deliveries")
