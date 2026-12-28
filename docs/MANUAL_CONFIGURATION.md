# Manual Configuration Identifiers

These values **must be created and configured by the project owner**. MRDS never fabricates them and never commits real secrets to source code.

| Identifier | Why Required | Used By | Where to Obtain | Where to Configure | Secret? | How to Validate |
|---|---|---|---|---|---|---|
| `[MANUAL_REQUIRED: MRDS_PUBLIC_API_BASE_URL]` | Public HTTPS URL for dashboard links in Slack & customer CI/CD calls | `app/core/config.py`, `examples/.../mrds-evaluation.yml` | Cloud LB / DNS domain | Env `DASHBOARD_BASE_URL` & GitHub repo var `MRDS_API_URL` | No | `curl https://<url>/health` returns `{"status":"healthy"}` |
| `[MANUAL_REQUIRED: POSTGRES_PRODUCTION_DATABASE_URL]` | Durable multi-tenant DB (`postgresql+psycopg2://...`) | `app/db/session.py`, `alembic/env.py` | Managed RDS / Cloud SQL / self-hosted Postgres | Env `DATABASE_URL` (secrets manager) | **Yes** | `alembic upgrade head` & `GET /ready` returns `database: ok` |
| `[MANUAL_REQUIRED: POSTGRES_PASSWORD]` | Database authentication in Compose/Postgres | `docker-compose.yml` | Password generator | `.env` / secrets manager | **Yes** | Postgres healthcheck passes |
| `[MANUAL_REQUIRED: REDIS_PRODUCTION_URL]` | Celery broker & result backend (`rediss://...` with auth) | `app/worker/celery_app.py` | Managed Redis / ElastiCache / Upstash | Env `REDIS_URL` | **Yes** | Worker logs show `Connected to redis` |
| `[MANUAL_REQUIRED: JWT_SECRET_KEY]` | Signs dashboard HS256 JWT tokens (min 32 chars) | `app/core/security.py` | `python -c "import secrets; print(secrets.token_urlsafe(48))"` | Env `JWT_SECRET_KEY` (secrets manager) | **Yes** | App boots with `ENVIRONMENT=production`; login returns JWT |
| `[MANUAL_REQUIRED: FERNET_ENCRYPTION_KEY]` | Encrypts registry tokens, Slack & webhook secrets at rest | `app/core/security.py` | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` | Env `ENCRYPTION_KEY` (secrets manager) | **Yes** | Saving & decrypting a credential succeeds; prod startup passes |
| `[MANUAL_REQUIRED: METRICS_SCRAPE_TOKEN]` | Protects `/metrics` & metrics summary from public access | `app/api_main.py` | `python -c "import secrets; print(secrets.token_urlsafe(32))"` | Env `METRICS_TOKEN` + Prometheus scraper header | **Yes** | `/metrics` returns `401` without token, `200` with token |
| `[MANUAL_REQUIRED: DOMAIN_NAME]` | DNS name for MRDS API & Dashboard | Reverse proxy / TLS | DNS registrar / Route53 / Cloudflare | DNS A/CNAME + `CORS_ORIGINS` | No | `nslookup <domain>` resolves |
| `[MANUAL_REQUIRED: TLS_CERTIFICATE]` | HTTPS termination for API, dashboard & webhooks | Nginx / Caddy / ALB | Let's Encrypt / AWS ACM | Reverse proxy / Load Balancer | **Yes** (private key) | `https://<domain>/health` validates cleanly |
| `[MANUAL_REQUIRED: CLOUD_PROVIDER_ACCOUNT]` | Hosting control plane, DB, Redis, isolated worker VM | Infra provisioning | AWS / GCP / Azure / DigitalOcean | Cloud console / Terraform | No | IAM/console access active |
| `[MANUAL_REQUIRED: WORKER_VM_PUBLIC_OR_PRIVATE_ADDRESS]` | Dedicated VM running isolated Celery Docker worker | Deployment topology | Cloud VM provisioning | Worker deploy / firewall rules | No | Worker consumes queue jobs & blocks `169.254.169.254` |
| `[MANUAL_REQUIRED: GITHUB_ORGANIZATION]` | Customer GitHub org/repo running release gate workflow | `examples/.../mrds-evaluation.yml` | GitHub | Customer repo URL & GHCR image path | No | Push triggers `mrds-evaluation.yml` |
| `[MANUAL_REQUIRED: GHCR_REGISTRY_OWNER]` | Container registry namespace | Customer app registration | GitHub / Docker Hub | MRDS Application `image_repository` | No | `docker pull ghcr.io/<owner>/<app>@sha256:...` |
| `[MANUAL_REQUIRED: PRIVATE_REGISTRY_CREDENTIALS]` | Read-only token to pull private customer images | `app/registry/`, `docker_manager.py` | GitHub PAT (`read:packages`) / Docker Hub token | MRDS Dashboard → **Registry Credentials** (encrypted) | **Yes** | Private image eval passes `PULLING_IMAGE` |
| `[MANUAL_REQUIRED: SLACK_WEBHOOK_URL]` | Alert channel for completed/blocked/failed evaluations | `app/notifications/slack.py` | Slack App Incoming Webhooks | Per-project in Dashboard (encrypted) or env `SLACK_WEBHOOK_URL` | **Yes** | Evaluation triggers notification row `status=sent` |
| `[MANUAL_REQUIRED: OPTIONAL_LLM_JUDGE_API_KEY]` | Enables optional `EVALUATOR_MODE=hybrid` LLM judge | `app/evaluation/evaluators.py` | OpenAI / Groq | Env `LLM_JUDGE_API_KEY` (only if hybrid enabled) | **Yes** | Hybrid evaluation records `evaluator_type=hybrid` |
| `[MANUAL_REQUIRED: BACKUP_STORAGE_CONFIGURATION]` | Automated PostgreSQL backups & retention policy | Managed DB / cron | Cloud object storage / RDS snapshots | Cloud DB console | No | Test restore succeeds in staging |

## Separate Unimplemented Features (`[IMPLEMENTATION_REQUIRED]`)

- `[IMPLEMENTATION_REQUIRED: DISTRIBUTED_METRICS_AND_RATE_LIMITING]` — Replace in-memory rate limiter/metrics with Redis-backed rate limiting and shared Prometheus multiprocess/OTel export when scaling beyond 1 API/worker replica.
- `[IMPLEMENTATION_REQUIRED: JWT_REVOCATION_LIST]` — Add Redis-backed JWT revocation list or refresh tokens for instant human session logout enforcement.
- `[IMPLEMENTATION_REQUIRED: ECR_IAM_TOKEN_MINTING]` — Add `boto3` STS/ECR `get_authorization_token` support if pulling private AWS ECR images.
- `[IMPLEMENTATION_REQUIRED: CELERY_BEAT_SCHEDULE]` — Wire `mrds.reap_stuck_evaluations` and `mrds.cleanup_orphan_containers` into a Celery Beat schedule container or host cron.
- `[IMPLEMENTATION_REQUIRED: TRIVY_IMAGE_SCAN_WORKFLOW]` — Add Trivy container image scanning to CI when publishing platform images.
