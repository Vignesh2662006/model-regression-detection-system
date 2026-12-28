# Architecture Audit: Model Regression Detection System

**Audit Date:** 2026-12-25  
**Repository:** `model-regression-system` (Milestone 1 → Production Multi-Tenant Platform Upgrade)

> **Update:** Per architectural direction, the Milestone 1 dummy app (`supportflow-ai/`), `.github/workflows/docker-publish.yml`, and `golden_dataset/supportflow_tests.json` were **deleted** from the repository so the host platform stays 100% independent of any built-in customer application.

---

## 1. Existing Architecture

The repository currently implements **Milestone 1: Candidate Runner**, consisting of two independent Python components communicating exclusively over HTTP:

- **Platform CLI Runner (`app/` + `run_candidate.py`)**
  - `app/main.py`: `argparse` CLI entry point (`--build-context`, `--dataset`, `--image-tag`, `--reports-dir`, `--health-timeout`, `--min-match-rate`, `--summary-file`).
  - `app/candidate_runner/docker_manager.py`: Wrapper around the `docker` CLI using list-form `subprocess.run` (never `shell=True`). Builds local images, starts containers with ephemeral localhost port bindings (`127.0.0.1::8000`), polls status, reads logs, and cleans up.
  - `app/candidate_runner/health_checker.py`: Polls `GET /health` expecting HTTP 200 and `{"status": "healthy"}`. Fails fast if the container exits.
  - `app/candidate_runner/api_client.py`: `httpx`-based client sending `POST /predict` with `{"question": ..., "metadata": {"test_id": ...}}` and validating echoed `test_id`.
  - `app/candidate_runner/schemas.py`: Pydantic v2 schemas (`GoldenCase`, `PredictResponse`, `CaseResult`, `RunReport`).
  - `app/candidate_runner/test_runner.py`: Orchestrates build → start → health → dataset execution → cleanup, saves JSON reports to `reports/`, computes exact normalized string match rate, and renders Markdown CI summaries.
- **Sample External Customer App (`supportflow-ai/`)**
  - Independent FastAPI service with deterministic rule-based answers (refund, password, order tracking, cancellation, fallback).
  - Own `Dockerfile` (non-root user `appuser` UID 10001, `HEALTHCHECK`), `requirements.txt`, and `tests/test_api.py`.
  - Exposes `GET /health` and `POST /predict`.
- **Golden Dataset (`golden_dataset/supportflow_tests.json`)**
  - 11 test cases (`TC001`–`TC011`) with `test_id`, `question`, `category`, and `expected_answer`.
- **CI/CD (`.github/workflows/`)**
  - `ci.yml`: Runs `ruff`, runner unit tests, SupportFlow unit tests, and a real Docker build + golden-dataset gate via `run_candidate.py`. Posts PR comment and uploads report artifacts.
  - `docker-publish.yml`: Builds and pushes `supportflow-ai` image to GHCR on `main` / `v*` tags.

---

## 2. Current Working Features (To Preserve)

1. **Zero-coupling HTTP boundary**: Runner never imports `supportflow-ai` code.
2. **Safe subprocess Docker execution**: List-form arguments without `shell=True`, clean timeout and missing-binary error wrapping, best-effort `cleanup()` safe inside `finally`.
3. **Baseline container hardening**: `--cap-drop ALL`, `--security-opt no-new-privileges`, `--memory 512m`, `--pids-limit 256`, ephemeral `127.0.0.1` port binding, no privileged mode, no Docker socket mount.
4. **Fail-fast health checker**: Exits immediately if container dies before readiness.
5. **Failure separation**: Infrastructure errors (`infra_error` with container log tail) are cleanly separated from per-case contract violations and HTTP errors.
6. **Existing unit tests**: All 4 runner test suites (`test_api_client.py`, `test_docker_manager.py`, `test_health_checker.py`, `test_test_runner.py`) and `supportflow-ai/tests/test_api.py` mock external boundaries cleanly.
7. **Deterministic sample app**: `supportflow-ai` requires no API keys or external services to run.
8. **Backward-compatible CLI**: `run_candidate.py` remains functional for local builds and CI checks.

---

## 3. Missing Functionality

| Area | Current State | Required State |
|---|---|---|
| **Control Plane API** | CLI only (`run_candidate.py`) | Multi-tenant FastAPI control plane (`/api/v1/*`) |
| **Authentication & Multi-Tenancy** | None | Customer registration/login (JWT + hashed API keys for CI/CD), strict `customer_id` scoping on all queries |
| **Database & Migrations** | JSON files in `reports/` | SQLAlchemy 2.0 (PostgreSQL in prod, SQLite for tests/local) + Alembic migrations |
| **Customer & App Registration** | Hardcoded `--build-context` | Dynamic CRUD for projects, applications, registry refs, endpoints, timeouts, policies |
| **External Docker Registries** | Only local `docker build` | GHCR & Docker Hub auth, private image pull, digest pinning (`@sha256:...`), extensible adapter for AWS ECR |
| **Credential Security** | None | Fernet-encrypted registry secrets & webhook secrets; never plaintext in DB or logs |
| **Isolated Execution Worker** | Inline in CLI process | Dedicated Celery + Redis execution worker with strict isolation, CPU/memory/PID/RO-FS/network limits |
| **Standard Contract** | `GET /health`, `POST /predict` (with `metadata`) | Add `GET /model-info`, configurable paths, support `request_id` (plus `metadata` compatibility) |
| **Async Job Lifecycle** | Synchronous CLI run | 9-state machine (`QUEUED` → `PULLING_IMAGE` → `STARTING_CONTAINER` → `WAITING_FOR_HEALTH` → `RUNNING_TESTS` → `EVALUATING` → `COMPLETED` / `FAILED` / `CANCELLED`), idempotency, retries, cancellation |
| **Evaluation Engine** | Whitespace/case-insensitive exact match | Multi-metric evaluators: Correctness, Faithfulness, Answer Relevance, Safety, Latency; deterministic + pluggable LLM-as-a-judge; reproducible evaluator versions |
| **Baseline & Regression Detection** | Single run vs `--min-match-rate` | Baseline history, metric deltas, release policies, `APPROVED` / `BLOCKED` / `REVIEW_REQUIRED` verdicts, explicit baseline promotion |
| **CI/CD Integration** | Self-repo CI only | External customer GitHub Actions workflow (`docs/customer-github-actions.yml`), polling + HMAC-signed webhook callbacks |
| **Slack Notifications** | None | Block Kit webhook notifications for started, completed, regression, blocked, failed (no secrets/PII/full prompts) |
| **Frontend Dashboard** | None | Single-page React/Vite-free modern dashboard served cleanly (or standalone static SPA) connected to live `/api/v1/*` endpoints |
| **Observability** | `print()` statements | Structured JSON logging, correlation IDs, evaluation IDs, Prometheus `/metrics`, health/readiness endpoints |
| **Production Deployment** | Only `supportflow-ai/Dockerfile` | Control plane Dockerfile, worker Dockerfile, `docker-compose.yml` (API, worker, Redis, Postgres, frontend/proxy) |

---

## 4. Security Weaknesses Identified

1. **No authentication or tenant isolation**: Any caller can trigger runs and read reports.
2. **Missing immutable image digest verification**: Existing CI and runner rely on mutable tags (`supportflow-ai:candidate`). Pulling mutable tags risks TOCTOU supply-chain drift.
3. **Missing container CPU, root-FS, and network isolation**: `docker_manager.py` sets `--memory 512m` and `--pids-limit 256`, but lacks `--cpus`, `--read-only`, `--tmpfs`, `--network` isolation (restricting host management network, cloud metadata `169.254.169.254`, and cross-tenant traffic), and `--user` enforcement fallback.
4. **No secret encryption**: No encrypted credential store for private registry tokens or webhook signing keys.
5. **Control plane / execution plane coupling**: If the CLI were wrapped directly in FastAPI, the API server would hold Docker socket privileges. Must be decoupled via queue + dedicated worker.
6. **Input validation gaps on registry references & endpoints**: Untrusted image references, custom endpoint paths, or container env vars could allow flag injection or SSRF against internal metadata services if not strictly validated.
7. **Container log & Slack data hygiene**: Container logs and evaluation outputs could inadvertently leak secrets or sensitive prompts if not scrubbed/truncated.

---

## 5. Required Architectural Changes

1. **Separation of Control Plane & Execution Plane**
   - **Control Plane (`app/api/`, `app/services/`, `app/db/`, `app/core/`)**: FastAPI server with zero Docker socket access. Manages auth, tenants, projects, apps, encrypted credentials, datasets, policies, evaluation state, baseline comparisons, webhooks, Slack, metrics, and dashboard UI.
   - **Execution Plane (`app/worker/`, `app/candidate_runner/`, `app/registry/`)**: Separate worker process (Celery consuming Redis queue) executing untrusted customer images with strict container hardening, digest pinning, resource limits, and guaranteed cleanup.
2. **Preserve `app/candidate_runner/` Core**
   - Keep `DockerManager`, `HealthChecker`, `CandidateClient`, `schemas.py`, and `test_runner.py` working and backward compatible while extending them with:
     - `pull_image`, `resolve_digest`, `verify_digest`, `inspect_image`
     - `docker_runner.py` execution pipeline with strict hardening (`--cpus`, `--read-only`, `--tmpfs`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--memory`, `--pids-limit`, isolated Docker network, non-root user, log truncation, timeout)
     - Configurable `health_path`, `predict_path`, `model_info_path`, `container_port`, `request_timeout`, `health_timeout`
     - Support for both `request_id` (v2 standard contract) and `metadata.test_id` (v1 backward compatibility).
3. **Database Schema (SQLAlchemy 2.0 + Alembic)**
   - Tables: `customers`, `api_keys`, `projects`, `applications`, `registry_credentials`, `datasets`, `dataset_cases`, `release_policies`, `baseline_versions`, `evaluations`, `evaluation_results`, `evaluation_case_results`, `notifications`, `webhook_deliveries`.
4. **Reproducible Multi-Metric Evaluation Engine (`app/evaluation/`)**
   - Pluggable evaluator registry distinguishing `deterministic` vs `llm_judge` evaluators.
   - Records `evaluator_version` and configuration hash for reproducibility.
   - Produces per-case and aggregate scores for Correctness, Faithfulness, Answer Relevance, Safety, and Response Latency.
5. **Regression & Release Policy Engine (`app/evaluation/regression.py`)**
   - Compares candidate metrics against the approved baseline, computes deltas, checks absolute thresholds, max allowed drops, sample size minimums, missing outputs, and critical safety failures.
   - Emits `APPROVED`, `BLOCKED`, or `REVIEW_REQUIRED`.
   - Enforces explicit human/API promotion before updating the active baseline.

---

## 6. Proposed Implementation Sequence

1. **Core Configuration, Security, Logging & Database (`app/core/`, `app/db/`, `alembic/`)**
   - Settings, Fernet encryption, password hashing (scrypt/PBKDF2 via stdlib or bcrypt), JWT & API key auth, structured JSON logging with correlation/evaluation IDs, Prometheus metrics collector, SQLAlchemy models, Alembic migrations, seed helper.
2. **Docker Registry Integration & Hardened Execution Worker (`app/registry/`, `app/candidate_runner/`, `app/worker/`)**
   - Registry adapter interface + GHCR, Docker Hub, and ECR stub/extensible factory.
   - Secure digest validation & pinning (`registry/repo@sha256:digest`), input validation against flag injection and SSRF.
   - Extended `DockerManager` + `docker_runner.py` worker runner + Celery app & async task state machine with retries, idempotency, cancellation, and cleanup.
3. **Evaluation & Regression Detection Engines (`app/evaluation/`)**
   - Deterministic evaluators (correctness, faithfulness, relevance, safety, latency) + optional pluggable LLM-as-a-judge interface.
   - Baseline comparison, policy gate, uncertainty/sample-size checks, critical safety blockers.
4. **Control Plane Services & FastAPI API (`app/services/`, `app/api/`)**
   - Auth, Projects, Applications, Registry Credentials, Datasets & Cases, Evaluations (create/status/results/cancel/promote-baseline/webhooks), Release Policies, Baselines, Notifications/Slack, Dashboard stats, Health/Readiness/Metrics.
   - Full tenant isolation at API & query layers.
5. **Slack Integration & Signed Webhooks (`app/notifications/`)**
   - Slack Block Kit sender for lifecycle events (secret/PII-safe).
   - HMAC-SHA256 signed webhook delivery with retries and delivery log.
6. **Frontend Dashboard (`frontend/` served cleanly by API or standalone nginx)**
   - Live API-driven multi-page SPA covering projects, app registration, Docker image config, integration contract instructions, golden datasets, evaluation lifecycle visualizer, candidate vs baseline comparison, per-case results, regression reports, release decision status, and Slack status.
7. **Upgrade `supportflow-ai` Sample App**
   - Add `GET /model-info` and accept `request_id` in `POST /predict` while preserving full backward compatibility with `metadata.test_id`.
8. **Production Packaging, CI/CD & Documentation**
   - `Dockerfile` (control plane), `Dockerfile.worker` (execution worker), `docker-compose.yml`, updated `.env.example`, updated CI workflows, `docs/customer-github-actions.yml`, `docs/customer-integration.md`, `docs/docker-execution-security.md`, `ARCHITECTURE.md`, `README.md`.
9. **Comprehensive Automated Test Suite & Verification**
   - Unit, integration, tenant isolation, Docker runner, registry, evaluation, regression, state transition, Slack, webhook, timeout/failure tests + optional real-Docker E2E test (`-m e2e`).
