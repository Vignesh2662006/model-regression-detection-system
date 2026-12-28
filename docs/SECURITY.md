# MRDS Security Architecture & Hardening

## Implemented Controls

1. **Control Plane / Execution Plane Separation**: `Dockerfile` (API) installs no Docker CLI and mounts no Docker socket.
2. **Human vs Machine Auth Separation**:
   - Dashboard users: `Authorization: Bearer <HS256 JWT>` (12h default expiry).
   - CI/CD pipelines: `X-API-Key: mrds_live_...` (SHA-256 hashed at rest, constant-time `hmac.compare_digest`, instant revocation, rotation endpoint, `last_used_at` tracking).
   - Cross-usage is explicitly rejected (`401`).
3. **Multi-Tenant Authorization**: Every DB query scopes by `customer_id`; cross-tenant access returns `404`.
4. **Encrypted Secrets at Rest**: Private registry tokens, Slack webhook URLs, and callback HMAC secrets use Fernet authenticated encryption (`ENCRYPTION_KEY`). Secrets are write-only in the API.
5. **Production Fail-Fast Config**: `ENVIRONMENT=production` refuses to boot with default `JWT_SECRET_KEY`, missing `ENCRYPTION_KEY`, SQLite DB, non-Celery queue, wildcard CORS, `WORKER_ALLOW_LOCAL_IMAGES=true`, or `WORKER_REQUIRE_DIGEST=false`.
6. **API Hardening**:
   - Security headers: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cache-Control: no-store` on `/api/v1/*`.
   - Request payload limit (`MAX_REQUEST_BODY_BYTES`, default 2 MiB → `413`).
   - Sliding-window rate limiting (`RATE_LIMIT_REQUESTS_PER_MINUTE`, stricter `RATE_LIMIT_AUTH_PER_MINUTE` on login/register → `429`).
   - `/docs`, `/redoc`, `/openapi.json` disabled when `ENVIRONMENT=production`.
   - `/metrics` and `/api/v1/system/metrics-summary` protected by `METRICS_TOKEN`.
7. **SSRF & Redirect Protection**:
   - Webhook validation blocks non-HTTPS (in prod), embedded URL credentials, `localhost`, `.internal`, cloud metadata hosts (`169.254.169.254`, `metadata.google.internal`), and private/loopback/link-local/reserved/multicast/unspecified IPs (with optional DNS resolution check `resolve_dns=True`).
   - Slack and callback HTTP clients run with `follow_redirects=False` and reject `3xx` redirects.
8. **Docker Execution Hardening**:
   - List-form `subprocess.run(..., shell=False)` with strict regex input validation (no flag injection).
   - Immutable `@sha256:` digest enforcement & post-pull `RepoDigests` check.
   - Ephemeral per-job `DOCKER_CONFIG` directory using `--password-stdin`; registry credentials are **never** passed as customer container env vars.
   - Container flags: `--cap-drop ALL`, `--security-opt no-new-privileges`, `--cpus`, `--memory`, `--memory-swap`, `--pids-limit`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`, no `--privileged`, no host mounts, no Docker socket.
   - Secret redaction on container log tails and Slack alerts.
9. **CI Vulnerability Scanning**: `.github/workflows/ci.yml` includes `pip-audit -r requirements.txt` (currently non-blocking while baseline advisories are reviewed).

## Important Honest Limitations

- **Docker alone is NOT a complete security sandbox.** For hostile or public multi-tenant workloads, deploy the execution worker on **dedicated ephemeral VMs** and run candidate containers under **gVisor (`runsc`)**, **Kata Containers**, or **Firecracker**.
- **Network-level egress restrictions are required on worker hosts** to block `169.254.169.254/32`, PostgreSQL, Redis, and host management CIDRs (`iptables` / VPC security groups).
- **In-memory rate limiter & metrics**: Current middleware rate limiter and Prometheus registry are process-local. For multi-replica deployments, enforce rate limiting at your edge/reverse proxy (or Redis) and use shared metrics collection (`[IMPLEMENTATION_REQUIRED: DISTRIBUTED_METRICS_AND_RATE_LIMITING]`).
- **Docker image vulnerability scanning** (e.g. Trivy on MRDS images) is recommended in your release pipeline (`[IMPLEMENTATION_REQUIRED: TRIVY_IMAGE_SCAN_WORKFLOW]`).
- **JWT revocation**: JWTs are stateless until expiry (12h default). API keys support instant revocation (`[IMPLEMENTATION_REQUIRED: JWT_REVOCATION_LIST]`).
