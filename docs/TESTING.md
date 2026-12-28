# MRDS Testing Guide

## Test Categories

### 1. Fast Automated Suite (Mocked Docker, Zero External Keys)
```powershell
python -m pytest -m "not e2e" -v
```
Covers:
- Unit tests: security/bcrypt/JWT/Fernet/HMAC/redaction, validators & SSRF, registry adapters, deterministic & hybrid evaluation engine, JSON/substring/regex assertions, honest token aggregation, baseline regression detection.
- API integration tests: auth, `mrds_live_` API key creation, strict JWT vs API key separation, rotation, instant revocation, `last_used_at`, projects, apps, encrypted creds, golden datasets, async evaluation lifecycle, idempotency replay, baseline promotion, `display_status`, `/health`, `/ready`, `/metrics` token guard, payload size limit, security headers.
- Multi-tenant isolation tests (Tenant B receives `404` on all Tenant A resources).
- Docker runner lifecycle tests (`host_loopback` and `per_job_network`), digest rejection, cancellation cleanup, orphan container cleanup preserving active jobs, stuck-job reaper.
- Notification tests: Slack Block Kit redaction, redirect refusal, HMAC-signed webhook delivery.

### 2. Real Docker E2E Test (Requires Docker Daemon)
```powershell
python -m pytest -m e2e -v
```
Builds a temporary HTTP stub strictly inside `tmp_path`, runs it in a hardened container, probes `/health`, `/model-info`, `/predict`, and cleans up the container and image.

### 3. Tests Requiring External Infrastructure (Unverified Until Configured)
- Private GHCR / Docker Hub image pull with real `[MANUAL_REQUIRED: PRIVATE_REGISTRY_CREDENTIALS]`.
- Live PostgreSQL + Redis + Celery worker execution via `docker compose up --build`.
- Live Slack Incoming Webhook delivery with `[MANUAL_REQUIRED: SLACK_WEBHOOK_URL]`.
- Optional live LLM-as-a-judge call with `[MANUAL_REQUIRED: OPTIONAL_LLM_JUDGE_API_KEY]`.
- Full external GitHub Actions run using `examples/customer-integration/.github/workflows/mrds-evaluation.yml`.
- Production worker egress firewall verification (confirming candidate container cannot reach `169.254.169.254`, PostgreSQL, or Redis).
