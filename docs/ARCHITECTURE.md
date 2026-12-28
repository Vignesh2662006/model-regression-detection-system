# MRDS Architecture

Model Regression Detection System (MRDS) is a multi-tenant AI evaluation and release-gating platform structured with a strict **control plane / execution plane** separation.

```text
Customer App (GitHub Repo + Dockerfile)
        │
        ▼
GitHub Actions
  ├── Build Docker image
  ├── Push to GHCR / Docker Hub
  ├── Capture immutable @sha256 digest
  └── POST /api/v1/evaluations (X-API-Key: mrds_live_...)
        │
        ▼
MRDS Control Plane API (FastAPI — NO Docker socket)
  ├── Authenticate API key / JWT
  ├── Validate tenant ownership & image reference
  ├── Store evaluation record in PostgreSQL
  └── Enqueue Celery job in Redis
        │
        ▼
MRDS Execution Worker (Celery — Dedicated VM or Container)
  ├── Decrypt approved private registry creds (if configured)
  ├── Pull customer image using ephemeral DOCKER_CONFIG
  ├── Verify immutable sha256 digest
  ├── Create isolated container & network (per-job or ICC-disabled)
  ├── Probe /health, /model-info, POST /predict
  ├── Evaluate deterministic + optional LLM-as-judge criteria
  ├── Compare against approved baseline & release policy
  ├── Persist results to PostgreSQL
  ├── Clean up container & per-job network unconditionally
  └── Send Slack alert + HMAC-signed callback webhook
        │
        ▼
MRDS Dashboard (Web SPA) + Slack + Customer CI/CD Gate
```

## Component Responsibilities

| Component | Path | Responsibility |
|---|---|---|
| Control Plane API | `app/api_main.py`, `app/api/v1/` | Auth, tenants, projects, apps, datasets, encrypted creds, policies, baselines, async evaluation APIs, rate limits, security headers |
| Database & Migrations | `app/db/`, `alembic/` | SQLAlchemy 2.0 ORM (14 tables) + Alembic migrations (`create_all()` skipped in production) |
| Registry Integration | `app/registry/` | GHCR, Docker Hub, extensible ECR adapter, digest validation |
| Execution Plane | `app/candidate_runner/docker_runner.py`, `docker_manager.py` | Ephemeral registry auth, digest check, hardened containers, dual network modes (`host_loopback` / `per_job_network`), log redaction, guaranteed cleanup |
| Task Queue | `app/worker/` | Celery + Redis (`REDIS_URL` supported), exponential backoff with jitter, stuck-job reaper, orphan container cleanup |
| Evaluation Engine | `app/evaluation/` | Deterministic assertions (exact/F1/polarity/substring/JSON/required fields/regex), safety checks, optional LLM judge, honest token reporting, regression gating |
| Notifications | `app/notifications/` | Redacted Slack Block Kit notifications (deduplicated per event) + HMAC-SHA256 signed webhooks |
| Dashboard | `frontend/` | Live API-driven SPA showing `PASSED` / `FAILED` / `REGRESSION DETECTED` / `RUNNING` / `QUEUED` / `CANCELLED`, key rotation, baseline deltas |

## Key Design Decisions

1. **Zero bundled customer apps**: External workloads are always registered dynamically and pulled from registries.
2. **Strict auth separation**: Human users authenticate via `Authorization: Bearer <JWT>`; CI/CD callers authenticate via `X-API-Key: mrds_live_...`.
3. **Two worker networking modes**:
   - `host_loopback` (recommended for dedicated worker VMs): candidate binds ephemeral `127.0.0.1::<port>`.
   - `per_job_network` (for containerized workers like Docker Compose): creates `mrds-job-<id>`, connects `WORKER_SELF_CONTAINER_NAME`, calls `http://mrds-<id>:<port>`, disconnects and removes network in `finally`.
4. **Honest metrics**: Token usage is aggregated strictly when returned by the customer app; cost is not fabricated without verified pricing.
5. **Reproducibility**: Every evaluation stores `dataset_id`, `image_digest`, `evaluator_version`, `evaluator_mode`, `judge_name`, `judge_prompt_version`, `config_hash`, and `policy_snapshot`.
