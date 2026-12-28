# System Architecture — Model Regression Detection Platform

The platform is an independent, multi-tenant LLM evaluation and release-gating system. It hosts **no built-in customer applications** — every customer application is developed, containerized, and pushed independently to an external Docker registry (GHCR, Docker Hub, or AWS ECR).

## Separation of Control Plane and Execution Plane

```mermaid
flowchart LR
    CI["Customer CI/CD\n(GitHub Actions)"] -->|"1. Push image@sha256"| REG["External Registry\n(GHCR / Docker Hub / ECR)"]
    CI -->|"2. POST /api/v1/evaluations"| API["Control Plane API\n(FastAPI - NO Docker socket)"]
    UI["Customer Dashboard\n(Web SPA)"] --> API
    API --> DB[("PostgreSQL /\nSQLite")]
    API -->|"3. Enqueue job"| Q["Redis / Celery Queue"]
    Q --> W["Execution Worker\n(Isolated Plane)"]
    W -->|"4. Pull + verify digest"| REG
    W -->|"5. Isolated container"| C["Customer App Container\n(ephemeral localhost port)"]
    W -->|"6. GET /health, /model-info\nPOST /predict"| C
    W -->|"7. Evaluate & compare baseline"| DB
    W -->|"8. Notify"| SLACK["Slack Webhook"]
    W -->|"9. HMAC-signed callback"| CI
```

## Components

### Control Plane (`app/api_main.py`, `app/api/`, `app/services/`, `app/db/`)
- **Zero container-runtime privileges**: No Docker binary and no Docker socket mount.
- **Multi-tenant authentication**: Bcrypt password hashing, HS256 JWT tokens for dashboard users, and SHA-256 hashed `mrds_*` API keys for customer CI/CD pipelines.
- **Tenant isolation**: Every project, application, credential, dataset, policy, baseline, evaluation, and notification query is scoped strictly by `customer_id`.
- **Encrypted secret storage**: Registry credentials, Slack webhooks, and callback HMAC secrets are encrypted at rest with Fernet (`cryptography.fernet`).
- **Observability**: Structured JSON logs with `correlation_id`, `evaluation_id`, and `customer_id`; `/health`, `/ready`, and Prometheus `/metrics`.

### Execution Plane (`app/worker/`, `app/registry/`, `app/candidate_runner/`)
- Consumes evaluation jobs asynchronously from Redis via Celery (with `thread` and `eager` fallbacks for zero-dependency local dev and testing).
- Authenticates to private registries via an **ephemeral per-job `DOCKER_CONFIG`** directory cleaned up immediately after pulling.
- Enforces immutable digest pinning (`registry/repository@sha256:<64 hex chars>`).
- Runs untrusted customer containers with strict hardening (`--cap-drop ALL`, `--security-opt no-new-privileges`, `--cpus`, `--memory`, `--memory-swap`, `--pids-limit`, `--read-only`, `--tmpfs /tmp`, isolated Docker bridge network with ICC disabled, no host mounts, no Docker socket).
- Unconditionally stops and removes containers in `finally`.

### Evaluation & Regression Engine (`app/evaluation/`)
- Scores every golden dataset case on **correctness**, **faithfulness**, **answer relevance**, **safety**, and **response latency**.
- Distinguishes clearly between **deterministic** evaluators (zero API keys, reproducible) and optional pluggable **LLM-as-a-judge** evaluators (hybrid mode, never overrides critical deterministic safety checks).
- Compares candidate metrics against the approved active baseline, enforces sample size, missing-output, absolute threshold, drop-tolerance, and critical-safety blocking rules, producing `APPROVED`, `BLOCKED`, or `REVIEW_REQUIRED`.
- Only explicitly promoted `APPROVED` runs become the new active baseline.

### Async Evaluation Lifecycle

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> PULLING_IMAGE
    QUEUED --> CANCELLED
    QUEUED --> FAILED
    PULLING_IMAGE --> STARTING_CONTAINER
    PULLING_IMAGE --> FAILED
    PULLING_IMAGE --> CANCELLED
    STARTING_CONTAINER --> WAITING_FOR_HEALTH
    STARTING_CONTAINER --> FAILED
    STARTING_CONTAINER --> CANCELLED
    WAITING_FOR_HEALTH --> RUNNING_TESTS
    WAITING_FOR_HEALTH --> FAILED
    WAITING_FOR_HEALTH --> CANCELLED
    RUNNING_TESTS --> EVALUATING
    RUNNING_TESTS --> FAILED
    RUNNING_TESTS --> CANCELLED
    EVALUATING --> COMPLETED
    EVALUATING --> FAILED
    EVALUATING --> CANCELLED
    FAILED --> QUEUED
    COMPLETED --> [*]
    CANCELLED --> [*]
```
