"""Application configuration powered by environment variables (Pydantic Settings)."""
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_DEFAULT_JWT = "dev-insecure-jwt-secret-change-in-production-min32chars"


class ConfigError(RuntimeError):
    """Raised when production configuration is missing required secrets or unsafe."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "Model Regression Detection Platform"
    environment: str = "development"
    api_v1_prefix: str = "/api/v1"
    debug: bool = False
    dashboard_base_url: str = "http://localhost:8000"
    cors_origins: str = "http://localhost:8000,http://127.0.0.1:8000,http://localhost:5173"
    disable_docs_in_prod: bool = True

    # Database (SQLite for local dev/tests; PostgreSQL required in production)
    database_url: str = "sqlite:///./regression_platform.db"

    # Security (override all secrets in production via environment / secrets manager)
    jwt_secret_key: str = Field(default=_INSECURE_DEFAULT_JWT)
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 12  # 12 hours
    encryption_key: str = Field(default="")  # Fernet key; REQUIRED in production
    metrics_token: str = Field(default="")  # Optional bearer/header token protecting /metrics
    rate_limit_requests_per_minute: int = 120
    rate_limit_auth_per_minute: int = 20
    max_request_body_bytes: int = 2 * 1024 * 1024  # 2 MiB

    # Execution plane & queue
    queue_backend: str = "thread"  # "celery" | "thread" | "eager"
    redis_url: str = ""  # Optional unified REDIS_URL (sets broker/backend when provided)
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    worker_max_retries: int = 2
    worker_retry_backoff_seconds: float = 5.0
    job_timeout_seconds: int = 600
    stuck_job_timeout_seconds: int = 900
    worker_docker_network: str = "mrds-eval-isolated"
    worker_network_mode: str = "host_loopback"  # "host_loopback" (VM worker) | "per_job_network" (containerized worker)
    worker_self_container_name: str = ""  # Optional container name/ID when worker runs inside Docker
    worker_require_digest: bool = True
    worker_read_only_rootfs: bool = True
    worker_container_cpus: str = "1.0"
    worker_container_memory: str = "512m"
    worker_container_pids_limit: int = 256
    worker_container_user: str = ""  # Optional override e.g. "10001:10001"
    worker_default_health_timeout: float = 45.0
    worker_default_request_timeout: float = 15.0
    worker_allow_local_images: bool = False
    worker_log_tail_lines: int = 80
    worker_max_log_chars: int = 4000

    # Evaluation engine
    evaluator_mode: str = "deterministic"  # "deterministic" | "hybrid"
    llm_judge_provider: str = ""  # Optional: "groq" | "openai" | "none"
    llm_judge_api_key: str = ""
    llm_judge_model: str = ""
    llm_judge_prompt_version: str = "judge-v1.0"
    llm_judge_timeout: float = 20.0

    # Notifications (Slack & webhooks)
    slack_webhook_url: str = ""
    slack_enabled: bool = False
    webhook_timeout_seconds: float = 10.0
    webhook_max_retries: int = 3

    # Payload guardrails
    max_dataset_cases_per_upload: int = 500
    max_predict_response_chars: int = 20_000

    def effective_broker_url(self) -> str:
        return self.redis_url or self.celery_broker_url

    def effective_result_backend(self) -> str:
        return self.redis_url or self.celery_result_backend

    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    def validate_production_config(self) -> None:
        """Fail fast on startup if production is missing mandatory secrets or uses unsafe defaults."""
        if not self.is_production():
            return
        errors: list[str] = []
        if self.jwt_secret_key == _INSECURE_DEFAULT_JWT or len(self.jwt_secret_key) < 32:
            errors.append("JWT_SECRET_KEY must be a unique secret of at least 32 characters in production.")
        if not self.encryption_key:
            errors.append("ENCRYPTION_KEY (Fernet key) must be set in production.")
        if self.database_url.startswith("sqlite"):
            errors.append("DATABASE_URL must point to PostgreSQL in production (not SQLite).")
        if self.queue_backend.lower() != "celery":
            errors.append("QUEUE_BACKEND must be 'celery' in production.")
        if self.worker_allow_local_images:
            errors.append("WORKER_ALLOW_LOCAL_IMAGES must be false in production.")
        if not self.worker_require_digest:
            errors.append("WORKER_REQUIRE_DIGEST must be true in production.")
        if "*" in self.cors_origin_list():
            errors.append("CORS_ORIGINS must not contain '*' in production.")
        if errors:
            raise ConfigError("Unsafe production configuration: " + " | ".join(errors))


@lru_cache
def get_settings() -> Settings:
    return Settings()
