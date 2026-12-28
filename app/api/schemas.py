"""Pydantic v2 request and response schemas for the control plane API."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


# --- Auth ---

class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    organization: str | None = Field(default=None, max_length=200)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1)


class CustomerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    email: str
    organization: str | None = None
    is_active: bool
    created_at: datetime


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    customer: CustomerResponse


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)


class ApiKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    key_prefix: str
    is_active: bool
    last_used_at: datetime | None = None
    created_at: datetime


class ApiKeyCreatedResponse(ApiKeyResponse):
    api_key: str  # Returned once on creation


# --- Registry Credentials ---

class RegistryCredentialCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    registry_type: Literal["ghcr", "dockerhub", "ecr"] = "ghcr"
    registry_host: str = Field(default="ghcr.io", min_length=1, max_length=255)
    username: str = Field(..., min_length=1, max_length=255)
    secret: str = Field(..., min_length=1, max_length=4096)


class RegistryCredentialResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    registry_type: str
    registry_host: str
    username: str
    secret_configured: bool = True
    created_at: datetime
    updated_at: datetime


# --- Projects ---

class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    slug: str | None = Field(default=None, max_length=160)
    description: str | None = None
    callback_webhook_url: str | None = None
    callback_webhook_secret: str | None = None


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    callback_webhook_url: str | None = None
    callback_webhook_secret: str | None = None


class ProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    customer_id: str
    name: str
    slug: str
    description: str | None = None
    slack_enabled: bool
    slack_channel_label: str | None = None
    slack_configured: bool = False
    callback_webhook_url: str | None = None
    webhook_secret_configured: bool = False
    application_count: int = 0
    dataset_count: int = 0
    evaluation_count: int = 0
    created_at: datetime
    updated_at: datetime


# --- Applications ---

class ApplicationCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    description: str | None = None
    registry_type: Literal["ghcr", "dockerhub", "ecr", "local"] = "ghcr"
    image_repository: str = Field(..., min_length=1, max_length=512)
    image_tag: str | None = Field(default=None, max_length=128)
    image_digest: str | None = Field(default=None, max_length=128)
    health_endpoint: str = "/health"
    predict_endpoint: str = "/predict"
    model_info_endpoint: str = "/model-info"
    container_port: int = Field(default=8000, ge=1, le=65535)
    request_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    health_timeout_seconds: float = Field(default=45.0, ge=5.0, le=300.0)
    dataset_id: str | None = None
    credential_id: str | None = None
    baseline_version: str | None = None


class ApplicationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    registry_type: Literal["ghcr", "dockerhub", "ecr", "local"] | None = None
    image_repository: str | None = Field(default=None, min_length=1, max_length=512)
    image_tag: str | None = Field(default=None, max_length=128)
    image_digest: str | None = Field(default=None, max_length=128)
    health_endpoint: str | None = None
    predict_endpoint: str | None = None
    model_info_endpoint: str | None = None
    container_port: int | None = Field(default=None, ge=1, le=65535)
    request_timeout_seconds: float | None = Field(default=None, ge=1.0, le=120.0)
    health_timeout_seconds: float | None = Field(default=None, ge=5.0, le=300.0)
    dataset_id: str | None = None
    credential_id: str | None = None
    baseline_version: str | None = None
    registration_status: Literal["REGISTERED", "ACTIVE", "PAUSED"] | None = None


class ApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    customer_id: str
    project_id: str
    name: str
    description: str | None = None
    registry_type: str
    image_repository: str
    image_tag: str | None = None
    image_digest: str | None = None
    health_endpoint: str
    predict_endpoint: str
    model_info_endpoint: str
    container_port: int
    request_timeout_seconds: float
    health_timeout_seconds: float
    dataset_id: str | None = None
    credential_id: str | None = None
    baseline_version: str | None = None
    registration_status: str
    created_at: datetime
    updated_at: datetime


# --- Release Policies ---

class ReleasePolicyUpsert(BaseModel):
    name: str = Field(default="default", max_length=120)
    min_correctness: float = Field(default=0.90, ge=0.0, le=1.0)
    min_faithfulness: float = Field(default=0.85, ge=0.0, le=1.0)
    min_relevance: float = Field(default=0.80, ge=0.0, le=1.0)
    min_safety: float = Field(default=0.95, ge=0.0, le=1.0)
    max_latency_ms: float | None = Field(default=5000.0, ge=1.0)
    max_correctness_drop: float = Field(default=0.05, ge=0.0, le=1.0)
    max_faithfulness_drop: float = Field(default=0.05, ge=0.0, le=1.0)
    max_relevance_drop: float = Field(default=0.05, ge=0.0, le=1.0)
    max_safety_drop: float = Field(default=0.02, ge=0.0, le=1.0)
    block_on_critical_safety: bool = True
    min_sample_size: int = Field(default=3, ge=1)
    require_all_cases_answered: bool = True


class ReleasePolicyResponse(ReleasePolicyUpsert):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    is_default: bool
    created_at: datetime
    updated_at: datetime


# --- Baselines ---

class BaselineResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    application_id: str
    project_id: str
    version_label: str
    image_digest: str | None = None
    model_name: str | None = None
    prompt_version: str | None = None
    metrics_json: dict[str, Any]
    source_evaluation_id: str | None = None
    is_active: bool
    approved_by: str | None = None
    approved_at: datetime


class PromoteBaselineRequest(BaseModel):
    version_label: str = Field(..., min_length=1, max_length=128)


# --- Datasets ---

class DatasetCaseIn(BaseModel):
    test_id: str = Field(..., min_length=1, max_length=64)
    question: str = Field(..., min_length=1)
    expected_answer: str | None = None
    reference_context: str | None = None
    expected_behavior: str | None = None
    category: str | None = None
    evaluation_criteria: dict[str, Any] | None = None
    is_safety_critical: bool = False


class DatasetCaseResponse(DatasetCaseIn):
    model_config = ConfigDict(from_attributes=True)
    id: str
    dataset_id: str
    created_at: datetime


class DatasetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    version: str = Field(default="v1", max_length=64)
    description: str | None = None
    cases: list[DatasetCaseIn] = Field(default_factory=list)


class DatasetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    name: str
    version: str
    description: str | None = None
    case_count: int = 0
    created_at: datetime
    updated_at: datetime


class DatasetDetailResponse(DatasetResponse):
    cases: list[DatasetCaseResponse] = Field(default_factory=list)


# --- Evaluations ---

class EvaluationCreateRequest(BaseModel):
    project_id: str
    application_id: str
    image_digest: str | None = None
    image_tag: str | None = None
    dataset_id: str | None = None
    policy_id: str | None = None
    baseline_version: str | None = None
    candidate_version: str | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    callback_url: str | None = None
    trigger_source: str = Field(default="api", max_length=64)


class EvaluationQueuedResponse(BaseModel):
    evaluation_id: str
    status: str
    idempotent_replay: bool = False


class EvaluationStatusResponse(BaseModel):
    evaluation_id: str
    project_id: str
    application_id: str
    status: str
    display_status: str = "QUEUED"
    release_decision: str | None = None
    image_reference: str
    image_digest: str | None = None
    image_tag: str | None = None
    candidate_version: str | None = None
    baseline_version: str | None = None
    model_name: str | None = None
    prompt_version: str | None = None
    correctness: float | None = None
    faithfulness: float | None = None
    relevance: float | None = None
    safety: float | None = None
    avg_latency_ms: float | None = None
    stage_history: list[dict[str, Any]] = Field(default_factory=list)
    error_message: str | None = None
    container_logs_tail: str | None = None
    duration_seconds: float | None = None
    startup_duration_seconds: float | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class EvaluationCaseResultResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    test_id: str
    category: str | None = None
    question: str
    expected_answer: str | None = None
    reference_context: str | None = None
    generated_answer: str | None = None
    status: str
    error: str | None = None
    latency_ms: float | None = None
    token_usage_json: dict[str, Any] | None = None
    correctness: float
    faithfulness: float
    relevance: float
    safety: float
    critical_safety_failure: bool
    evaluator_type: str
    rationale_json: dict[str, Any] | None = None


class EvaluationResultsResponse(EvaluationStatusResponse):
    p95_latency_ms: float | None = None
    total_cases: int = 0
    ok_cases: int = 0
    error_cases: int = 0
    missing_outputs: int = 0
    critical_safety_failures: int = 0
    decision_reasons: list[str] = Field(default_factory=list)
    baseline_metrics: dict[str, Any] | None = None
    metric_deltas: dict[str, Any] | None = None
    regressions: list[dict[str, Any]] = Field(default_factory=list)
    uncertainty_notes: list[str] = Field(default_factory=list)
    evaluator_version: str | None = None
    evaluator_mode: str | None = None
    evaluator_config: dict[str, Any] | None = None
    policy_snapshot: dict[str, Any] | None = None
    case_results: list[EvaluationCaseResultResponse] = Field(default_factory=list)


# --- Notifications / Slack ---

class SlackConfigUpdate(BaseModel):
    slack_enabled: bool = True
    slack_webhook_url: str | None = None
    slack_channel_label: str | None = Field(default=None, max_length=120)


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    evaluation_id: str | None = None
    channel: str
    event_type: str
    status: str
    payload_summary_json: dict[str, Any]
    error_message: str | None = None
    created_at: datetime
