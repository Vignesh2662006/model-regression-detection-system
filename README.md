# Model Regression Detection System (MRDS)

A production-oriented, multi-tenant LLM evaluation and release-gating platform built with **FastAPI + PostgreSQL + Redis + Celery + Docker**.

External customers build and containerize their own AI applications independently, push immutable images to GHCR / Docker Hub (extensible to AWS ECR), and submit `@sha256:` digests from GitHub Actions. MRDS pulls each candidate image into an isolated execution container, runs the golden dataset over HTTP, evaluates quality and safety, compares against the approved baseline, emits `PASSED` / `REGRESSION DETECTED` / `FAILED`, updates the dashboard, and notifies Slack.

> No customer application is embedded in this repository.

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full diagram and component responsibilities.

- **Control Plane (`app/api_main.py`)**: Multi-tenant FastAPI API (JWT for humans, `mrds_live_*` API keys for CI/CD), PostgreSQL/SQLite + Alembic, Fernet-encrypted registry & webhook secrets, rate limiting, security headers, protected `/metrics`, and live SPA dashboard (`frontend/`). **No Docker socket access.**
- **Execution Plane (`app/worker/`, `app/registry/`, `app/candidate_runner/`)**: Dedicated Celery + Redis worker supporting both `host_loopback` (dedicated VM worker) and `per_job_network` (containerized worker), ephemeral `DOCKER_CONFIG` auth, immutable digest pinning, hardened containers (`--cap-drop ALL`, `no-new-privileges`, `--read-only`, `--cpus`, `--memory`, `--pids-limit`), stuck-job reaper, and orphan cleanup.
- **Evaluation Engine (`app/evaluation/`)**: Deterministic evaluators (exact/F1/polarity, substring, JSON/required-field validation, regex, faithfulness, relevance, safety, latency), optional pluggable LLM-as-a-judge (hybrid mode), honest token reporting, and baseline regression detection.
- **Slack & Webhooks (`app/notifications/`)**: Redacted, deduplicated Slack Block Kit alerts and HMAC-SHA256 signed CI/CD callbacks (`follow_redirects=False`).

## Quick Start

### Local Development (SQLite + Thread Queue)
```powershell
pip install -r requirements-dev.txt
uvicorn app.api_main:app --reload --port 8000
```
Open `http://localhost:8000` (Dashboard) or `http://localhost:8000/docs` (OpenAPI).

### Docker Compose Stack (PostgreSQL + Redis + API + Celery Worker)
```powershell
Copy-Item .env.example .env
# Replace [MANUAL_REQUIRED: ...] placeholders with real local values
docker compose up --build -d
```

### Testing
```powershell
# Automated suite (mocked Docker, no paid LLM APIs)
python -m pytest -m "not e2e" -v

# Real Docker E2E test (ephemeral stub built in tmp_path)
python -m pytest -m e2e -v
```

## Documentation Index
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — System architecture & design decisions
- [docs/SECURITY.md](docs/SECURITY.md) — Security controls & honest sandbox limitations
- [docs/CUSTOMER_ONBOARDING.md](docs/CUSTOMER_ONBOARDING.md) — HTTP contract, onboarding, API key rotation
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Local, Compose & production deployment guide
- [docs/MANUAL_CONFIGURATION.md](docs/MANUAL_CONFIGURATION.md) — Required `[MANUAL_REQUIRED]` identifiers & `[IMPLEMENTATION_REQUIRED]` items
- [docs/TESTING.md](docs/TESTING.md) — Executed suites vs infra-dependent tests
- [examples/customer-integration/.github/workflows/mrds-evaluation.yml](examples/customer-integration/.github/workflows/mrds-evaluation.yml) — Complete customer GitHub Actions workflow
