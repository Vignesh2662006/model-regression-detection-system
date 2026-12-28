# MRDS Deployment Guide

## 1. Local Development (Zero External Infra)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
uvicorn app.api_main:app --reload --port 8000
```

- Dashboard: `http://localhost:8000`
- OpenAPI docs: `http://localhost:8000/docs`
- SQLite is used locally (`regression_platform.db`, git-ignored). `create_all()` runs only when `ENVIRONMENT != production`.

## 2. Docker Compose Stack (Local / Staging)

```powershell
Copy-Item .env.example .env
# Fill in local POSTGRES_PASSWORD, JWT_SECRET_KEY, ENCRYPTION_KEY (remove [MANUAL_REQUIRED:...] placeholders)
docker compose up --build -d
docker compose ps
```

In Compose, the worker runs inside a container (`mrds-worker`) and uses `WORKER_NETWORK_MODE=per_job_network` + `WORKER_SELF_CONTAINER_NAME=mrds-worker` so it can reach each candidate container on a dedicated `mrds-job-<id>` bridge network.

## 3. Production Deployment (Recommended Topology)

1. **Managed PostgreSQL** (`[MANUAL_REQUIRED: POSTGRES_PRODUCTION_DATABASE_URL]`) with automated backups (`[MANUAL_REQUIRED: BACKUP_STORAGE_CONFIGURATION]`).
2. **Managed Redis** (`[MANUAL_REQUIRED: REDIS_PRODUCTION_URL]`) with authentication enabled (`requirepass` / TLS).
3. **Control Plane API (`Dockerfile`)**:
   - Deploy with `ENVIRONMENT=production`, `QUEUE_BACKEND=celery`, `DISABLE_DOCS_IN_PROD=true`, strong `JWT_SECRET_KEY`, `ENCRYPTION_KEY`, `METRICS_TOKEN`, exact `CORS_ORIGINS`, and `DASHBOARD_BASE_URL`.
   - Run Alembic migrations before traffic cutover: `alembic upgrade head` (production startup never runs `create_all()`).
   - Place behind HTTPS reverse proxy / ALB (`[MANUAL_REQUIRED: DOMAIN_NAME]`, `[MANUAL_REQUIRED: TLS_CERTIFICATE]`).
   - Do **not** mount `/var/run/docker.sock` on the API service.
4. **Dedicated Execution Worker VM (`[MANUAL_REQUIRED: WORKER_VM_PUBLIC_OR_PRIVATE_ADDRESS]`)**:
   - Run `celery -A app.worker.celery_app worker --loglevel=info --concurrency=2 -Q evaluations` in an isolated subnet/VM.
   - Set `WORKER_NETWORK_MODE=host_loopback`, `WORKER_REQUIRE_DIGEST=true`, `WORKER_ALLOW_LOCAL_IMAGES=false`.
   - Configure host/cloud egress firewall blocking `169.254.169.254/32`, PostgreSQL, Redis, and internal management networks.
   - Schedule periodic maintenance calls (`mrds.reap_stuck_evaluations` and `mrds.cleanup_orphan_containers`) via Celery Beat or cron.
   - For hostile multi-tenant workloads, install gVisor (`runsc`), Kata Containers, or Firecracker as the container runtime.
5. **Observability**:
   - Scrape `/metrics` internally using `X-Metrics-Token: [MANUAL_REQUIRED: METRICS_SCRAPE_TOKEN]`.
   - Ship structured JSON stdout logs to your log aggregator.
