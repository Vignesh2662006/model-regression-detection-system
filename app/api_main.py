"""FastAPI Control Plane application entry point.

Security guarantees:
- NEVER executes customer Docker images and requires NO Docker socket access.
- Fails fast in production if required secrets or PostgreSQL/Celery config are missing.
- Never calls Base.metadata.create_all() in production (use Alembic migrations).
- Enforces security headers, payload size limits, rate limiting, and optional metrics auth.
"""
from __future__ import annotations

import hmac
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.logging import configure_logging, correlation_id_ctx, get_logger
from app.core.metrics import metrics
from app.db import session as db_session
from app.db.session import init_db

logger = get_logger(__name__)
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


class _SlidingWindowLimiter:
    """In-memory per-IP sliding-window limiter (use Redis/edge limiter for multi-replica prod)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int, window_seconds: float = 60.0) -> bool:
        if limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True


_limiter = _SlidingWindowLimiter()


def _verify_metrics_access(authorization: str | None, x_metrics_token: str | None) -> None:
    settings = get_settings()
    if not settings.metrics_token:
        return
    provided = x_metrics_token or ""
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not provided or not hmac.compare_digest(provided, settings.metrics_token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing metrics token")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    configure_logging("DEBUG" if settings.debug else "INFO")
    settings.validate_production_config()
    if not settings.is_production():
        init_db()
    logger.info(
        "control_plane_started",
        extra={"environment": settings.environment, "queue": settings.queue_backend},
    )
    yield
    logger.info("control_plane_stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    hide_docs = settings.is_production() and settings.disable_docs_in_prod
    application = FastAPI(
        title=settings.app_name,
        version="2.1.0",
        lifespan=lifespan,
        docs_url=None if hide_docs else "/docs",
        redoc_url=None if hide_docs else "/redoc",
        openapi_url=None if hide_docs else "/openapi.json",
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "Idempotency-Key", "X-Correlation-ID"],
    )

    @application.middleware("http")
    async def security_and_observability_middleware(request: Request, call_next):
        cfg = get_settings()
        cid = request.headers.get("X-Correlation-ID") or uuid.uuid4().hex
        tok = correlation_id_ctx.set(cid)
        try:
            # Request payload size guard
            content_length = request.headers.get("content-length")
            if content_length and content_length.isdigit() and int(content_length) > cfg.max_request_body_bytes:
                return JSONResponse(status_code=413, content={"detail": "Request payload too large"})

            # Basic rate limiting (skip health/readiness/static assets and test environment)
            path = request.url.path
            if cfg.environment.lower() != "test" and path.startswith(cfg.api_v1_prefix):
                client_ip = request.client.host if request.client else "unknown"
                is_auth = path.startswith(f"{cfg.api_v1_prefix}/auth/login") or path.startswith(
                    f"{cfg.api_v1_prefix}/auth/register"
                )
                limit = cfg.rate_limit_auth_per_minute if is_auth else cfg.rate_limit_requests_per_minute
                bucket_key = f"{'auth' if is_auth else 'api'}:{client_ip}"
                if not _limiter.allow(bucket_key, limit):
                    return JSONResponse(
                        status_code=429,
                        content={"detail": "Rate limit exceeded. Please retry shortly."},
                    )

            response = await call_next(request)
            response.headers["X-Correlation-ID"] = cid
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
            if path.startswith(cfg.api_v1_prefix):
                response.headers["Cache-Control"] = "no-store"
            return response
        finally:
            correlation_id_ctx.reset(tok)

    @application.get("/health", tags=["observability"])
    def health() -> dict[str, str]:
        return {"status": "healthy", "service": "control-plane"}

    @application.get("/ready", tags=["observability"])
    def ready():
        db = db_session.SessionLocal()
        try:
            db.execute(text("SELECT 1"))
            return {"status": "ready", "database": "ok", "queue_backend": settings.queue_backend}
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(status_code=503, content={"status": "not_ready", "error": str(exc)})
        finally:
            db.close()

    @application.get("/metrics", response_class=PlainTextResponse, tags=["observability"])
    def prometheus_metrics(
        authorization: str | None = Header(default=None),
        x_metrics_token: str | None = Header(default=None, alias="X-Metrics-Token"),
    ) -> str:
        _verify_metrics_access(authorization, x_metrics_token)
        return metrics.render_prometheus()

    @application.get("/api/v1/system/metrics-summary", tags=["observability"])
    def metrics_summary(
        authorization: str | None = Header(default=None),
        x_metrics_token: str | None = Header(default=None, alias="X-Metrics-Token"),
    ) -> dict:
        _verify_metrics_access(authorization, x_metrics_token)
        return metrics.snapshot()

    application.include_router(api_router, prefix=settings.api_v1_prefix)

    if FRONTEND_DIR.is_dir():
        application.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @application.get("/", include_in_schema=False)
        def serve_dashboard():
            return FileResponse(str(FRONTEND_DIR / "index.html"))

    return application


app = create_app()
