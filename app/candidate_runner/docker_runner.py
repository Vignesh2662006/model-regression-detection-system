"""Dedicated execution-plane runner for untrusted external customer Docker images.

Lifecycle:
1. Validate image reference & digest policy
2. Authenticate to external registry via ephemeral DOCKER_CONFIG (never persisted)
3. Pull candidate image
4. Verify immutable sha256 digest
5. Start container with strict resource & security isolation
6. Discover ephemeral localhost port & poll configured health endpoint
7. Query optional /model-info endpoint
8. Execute every golden dataset case against /predict
9. Capture redacted log tail on failure
10. Stop and remove container unconditionally in `finally`
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.candidate_runner.api_client import (
    CandidateApiError,
    CandidateClient,
    ContractError,
)
from app.candidate_runner.docker_manager import DockerError, DockerManager
from app.candidate_runner.health_checker import HealthCheckError, wait_until_healthy
from app.candidate_runner.schemas import CaseResult, GoldenCase
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.metrics import record_container_startup
from app.registry.base import RegistryCredentials, RegistryError
from app.registry.factory import get_registry_adapter

logger = get_logger(__name__)


class CancelledExecutionError(RuntimeError):
    """Raised when an evaluation is cancelled mid-flight."""


@dataclass
class ExecutionSpec:
    evaluation_id: str
    customer_id: str
    project_id: str
    application_id: str
    registry_type: str
    image_repository: str
    image_tag: str | None = None
    image_digest: str | None = None
    credentials: RegistryCredentials | None = None
    health_endpoint: str = "/health"
    predict_endpoint: str = "/predict"
    model_info_endpoint: str = "/model-info"
    container_port: int = 8000
    health_timeout_seconds: float = 45.0
    request_timeout_seconds: float = 15.0
    extra_env: dict[str, str] = field(default_factory=dict)
    skip_pull: bool = False  # True only for local pre-loaded E2E test images
    require_test_id_echo: bool = False


@dataclass
class ExecutionOutcome:
    status: str  # "ok" | "infra_error" | "cancelled"
    image_reference: str
    resolved_digest: str | None = None
    model_name: str | None = None
    prompt_version: str | None = None
    case_results: list[CaseResult] = field(default_factory=list)
    infra_error: str | None = None
    container_logs_tail: str | None = None
    startup_duration_seconds: float | None = None


def execute_customer_image(
    spec: ExecutionSpec,
    cases: list[GoldenCase],
    *,
    docker: DockerManager | None = None,
    settings: Settings | None = None,
    on_state: Callable[[str, dict[str, Any] | None], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    client_factory: Callable[..., CandidateClient] = CandidateClient,
    health_wait: Callable = wait_until_healthy,
) -> ExecutionOutcome:
    cfg = settings or get_settings()
    dm = docker or DockerManager()

    def emit(state: str, meta: dict[str, Any] | None = None) -> None:
        if on_state is not None:
            on_state(state, meta)

    def check_cancel() -> None:
        if is_cancelled is not None and is_cancelled():
            raise CancelledExecutionError("Evaluation cancelled by user")

    try:
        adapter = get_registry_adapter(spec.registry_type)
        if spec.registry_type == "local" and not cfg.worker_allow_local_images and not spec.skip_pull:
            raise RegistryError("Local images are disabled by policy (WORKER_ALLOW_LOCAL_IMAGES=false)")
        ref = adapter.normalize_reference(
            spec.image_repository,
            tag=spec.image_tag,
            digest=spec.image_digest,
        )
        adapter.validate_credentials(spec.credentials)
    except RegistryError as exc:
        return ExecutionOutcome(
            status="infra_error",
            image_reference=f"{spec.image_repository}@{spec.image_digest}" if spec.image_digest else spec.image_repository,
            infra_error=str(exc),
        )

    if cfg.worker_require_digest and not ref.is_digest_pinned and not spec.skip_pull:
        return ExecutionOutcome(
            status="infra_error",
            image_reference=ref.pull_reference,
            infra_error="Immutable image digest (sha256:...) is required by platform policy",
        )

    login_host = adapter.build_login_host(spec.credentials)
    username = spec.credentials.username if spec.credentials else None
    secret = spec.credentials.secret if spec.credentials else None

    container_id: Optional[str] = None
    per_job_network: Optional[str] = None
    worker_self = (cfg.worker_self_container_name or "").strip()
    container_name = f"mrds-{spec.evaluation_id[:16]}"
    resolved_digest: str | None = ref.digest
    model_name: str | None = None
    prompt_version: str | None = None
    startup_seconds: float | None = None
    case_results: list[CaseResult] = []
    pull_ref = ref.pull_reference

    try:
        check_cancel()
        with dm.temporary_registry_session(
            login_host if not spec.skip_pull else None,
            username if not spec.skip_pull else None,
            secret if not spec.skip_pull else None,
        ) as docker_env:
            if not spec.skip_pull:
                emit("PULLING_IMAGE", {"image_reference": pull_ref})
                logger.info("pulling_customer_image", extra={"image_reference": pull_ref})
                dm.pull_image(pull_ref, timeout=300, env=docker_env)
                check_cancel()

                if ref.digest:
                    dm.verify_digest(pull_ref, ref.digest, env=docker_env)
                    resolved_digest = ref.digest
                else:
                    resolved_digest = dm.resolve_digest(pull_ref, env=docker_env)
            else:
                resolved_digest = ref.digest or dm.resolve_digest(pull_ref)

        check_cancel()
        emit("STARTING_CONTAINER", {"image_reference": pull_ref, "resolved_digest": resolved_digest})
        start_ts = time.perf_counter()

        network_name: str | None = None
        use_per_job_net = cfg.worker_network_mode.lower() == "per_job_network"
        if use_per_job_net:
            per_job_network = f"mrds-job-{spec.evaluation_id[:16]}"
            dm.create_per_job_network(per_job_network, evaluation_id=spec.evaluation_id)
            network_name = per_job_network
            if worker_self:
                dm.connect_container_to_network(per_job_network, worker_self)
        elif cfg.worker_docker_network:
            try:
                dm.ensure_isolated_network(cfg.worker_docker_network)
                network_name = cfg.worker_docker_network
            except DockerError as net_exc:
                logger.warning("isolated_network_fallback", extra={"error": str(net_exc)})

        container_id = dm.start_isolated_container(
            pull_ref,
            container_port=spec.container_port,
            name=container_name,
            cpus=cfg.worker_container_cpus,
            memory=cfg.worker_container_memory,
            pids_limit=cfg.worker_container_pids_limit,
            read_only_rootfs=cfg.worker_read_only_rootfs,
            network=network_name,
            user=cfg.worker_container_user or None,
            extra_env=spec.extra_env or None,
            labels={
                "mrds.managed": "true",
                "mrds.evaluation_id": spec.evaluation_id,
                "mrds.tenant_id": spec.customer_id,
                "mrds.project_id": spec.project_id,
            },
        )
        if use_per_job_net:
            base_url = f"http://{container_name}:{spec.container_port}"
        else:
            host_port = dm.get_host_port(container_id, spec.container_port)
            base_url = f"http://127.0.0.1:{host_port}"

        check_cancel()
        emit("WAITING_FOR_HEALTH", {"health_endpoint": spec.health_endpoint})
        health_wait(
            base_url,
            timeout=spec.health_timeout_seconds,
            is_alive=lambda: dm.is_running(container_id),
            health_path=spec.health_endpoint,
        )
        startup_seconds = round(time.perf_counter() - start_ts, 3)
        record_container_startup(startup_seconds)

        check_cancel()
        emit("RUNNING_TESTS", {"total_cases": len(cases)})
        client = client_factory(
            base_url,
            timeout=spec.request_timeout_seconds,
            predict_path=spec.predict_endpoint,
            model_info_path=spec.model_info_endpoint,
            max_response_chars=cfg.max_predict_response_chars,
        )
        try:
            info = client.get_model_info()
            if info:
                model_name = info.model
                prompt_version = info.prompt_version

            for case in cases:
                check_cancel()
                result = _run_single_case(
                    client,
                    case,
                    require_test_id_echo=spec.require_test_id_echo,
                )
                case_results.append(result)
                if not model_name and result.response_metadata:
                    model_name = result.response_metadata.get("model")
                if not prompt_version and result.response_metadata:
                    prompt_version = result.response_metadata.get("prompt_version")
        finally:
            client.close()

        return ExecutionOutcome(
            status="ok",
            image_reference=pull_ref,
            resolved_digest=resolved_digest,
            model_name=model_name,
            prompt_version=prompt_version,
            case_results=case_results,
            startup_duration_seconds=startup_seconds,
        )

    except CancelledExecutionError:
        logs = dm.get_logs(container_id, cfg.worker_log_tail_lines, cfg.worker_max_log_chars) if container_id else None
        return ExecutionOutcome(
            status="cancelled",
            image_reference=pull_ref,
            resolved_digest=resolved_digest,
            container_logs_tail=logs,
            startup_duration_seconds=startup_seconds,
        )
    except (DockerError, HealthCheckError, RegistryError) as exc:
        logs = dm.get_logs(container_id, cfg.worker_log_tail_lines, cfg.worker_max_log_chars) if container_id else None
        return ExecutionOutcome(
            status="infra_error",
            image_reference=pull_ref,
            resolved_digest=resolved_digest,
            infra_error=str(exc),
            container_logs_tail=logs,
            startup_duration_seconds=startup_seconds,
        )
    finally:
        if container_id:
            dm.cleanup(container_id)
        if per_job_network:
            if worker_self:
                dm.disconnect_container_from_network(per_job_network, worker_self)
            dm.remove_network(per_job_network)


def _run_single_case(
    client: CandidateClient,
    case: GoldenCase,
    *,
    require_test_id_echo: bool = False,
) -> CaseResult:
    base = dict(test_id=case.test_id, question=case.question, expected_answer=case.expected_answer)
    try:
        resp, latency = client.predict(
            case.question,
            {"test_id": case.test_id},
            request_id=case.test_id,
            require_test_id_echo=require_test_id_echo,
        )
        merged_meta = dict(resp.metadata or {})
        if resp.model and "model" not in merged_meta:
            merged_meta["model"] = resp.model
        if resp.prompt_version and "prompt_version" not in merged_meta:
            merged_meta["prompt_version"] = resp.prompt_version
        return CaseResult(
            **base,
            status="ok",
            answer=resp.answer,
            response_metadata=merged_meta,
            token_usage=resp.token_usage,
            latency_ms=round(latency, 2),
        )
    except ContractError as exc:
        return CaseResult(**base, status="contract_violation", error=str(exc))
    except CandidateApiError as exc:
        return CaseResult(**base, status="error", error=str(exc))
