"""Tests for MRDS production-readiness upgrades (Phases 2-5)."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.api_main import app
from app.candidate_runner.docker_manager import DockerManager
from app.candidate_runner.docker_runner import ExecutionSpec, execute_customer_image
from app.candidate_runner.schemas import CaseResult, GoldenCase
from app.core.config import ConfigError, Settings, get_settings
from app.core.security import generate_api_key
from app.core.validators import ValidationFailure, validate_webhook_url
from app.db import session as db_session
from app.db.models import Application, Dataset, Evaluation, EvaluationStatus, Project
from app.db.session import configure_database, init_db
from app.evaluation.engine import evaluate_results
from app.evaluation.evaluators import score_correctness
from app.notifications.slack import SlackEventPayload, send_slack_notification
from app.notifications.webhooks import deliver_signed_webhook
from app.worker.tasks import cleanup_orphan_containers, reap_stuck_evaluations


def test_production_config_fails_fast_on_unsafe_defaults():
    bad = Settings(environment="production")
    with pytest.raises(ConfigError) as exc_info:
        bad.validate_production_config()
    msg = str(exc_info.value)
    assert "JWT_SECRET_KEY" in msg
    assert "ENCRYPTION_KEY" in msg
    assert "PostgreSQL" in msg
    assert "celery" in msg

    good = Settings(
        environment="production",
        database_url="postgresql+psycopg2://u:p@db:5432/mrds",
        queue_backend="celery",
        jwt_secret_key="s" * 48,
        encryption_key=Fernet.generate_key().decode(),
        cors_origins="https://eval.example.com",
        worker_require_digest=True,
        worker_allow_local_images=False,
    )
    good.validate_production_config()


def test_api_key_prefix_uses_mrds_live():
    raw, prefix, _digest = generate_api_key()
    assert raw.startswith("mrds_live_")
    assert prefix.startswith("mrds_live_")


def test_api_key_separation_rotation_metrics_and_headers(tmp_path, monkeypatch):
    db_path = tmp_path / "prod_ready.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("METRICS_TOKEN", "secret-metrics-tok")
    monkeypatch.setenv("MAX_REQUEST_BODY_BYTES", "500")
    get_settings.cache_clear()
    configure_database(f"sqlite:///{db_path}")
    init_db()

    with TestClient(app) as client:
        # Security headers present
        h = client.get("/health")
        assert h.headers["x-content-type-options"] == "nosniff"
        assert h.headers["x-frame-options"] == "DENY"
        assert h.headers["referrer-policy"] == "no-referrer"

        # Metrics protected by METRICS_TOKEN
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers={"X-Metrics-Token": "wrong"}).status_code == 401
        assert client.get("/metrics", headers={"X-Metrics-Token": "secret-metrics-tok"}).status_code == 200

        # Request size limit enforced
        big = client.post("/api/v1/auth/login", content="x" * 1000, headers={"Content-Type": "application/json"})
        assert big.status_code == 413

        # Register human user
        reg = client.post(
            "/api/v1/auth/register",
            json={"name": "Owner", "email": "owner@mrds.io", "password": "StrongPassword123!"},
        )
        assert reg.status_code == 201
        jwt_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # Create API key
        k = client.post("/api/v1/auth/api-keys", json={"name": "ci-key"}, headers=jwt_headers).json()
        old_key = k["api_key"]
        assert old_key.startswith("mrds_live_")

        # API key rejected in Bearer header (strict human vs machine separation)
        bad_sep = client.get("/api/v1/projects", headers={"Authorization": f"Bearer {old_key}"})
        assert bad_sep.status_code == 401

        # Works in X-API-Key header and updates last_used_at
        assert client.get("/api/v1/projects", headers={"X-API-Key": old_key}).status_code == 200
        listed = client.get("/api/v1/auth/api-keys", headers=jwt_headers).json()
        assert listed[0]["last_used_at"] is not None

        # Rotate key: old revoked immediately, new works
        rot = client.post(f"/api/v1/auth/api-keys/{k['id']}/rotate", headers=jwt_headers)
        assert rot.status_code == 201
        new_key = rot.json()["api_key"]
        assert new_key != old_key
        assert client.get("/api/v1/projects", headers={"X-API-Key": old_key}).status_code == 401
        assert client.get("/api/v1/projects", headers={"X-API-Key": new_key}).status_code == 200

    get_settings.cache_clear()


def test_ssrf_blocks_localhost_internal_embedded_creds_and_redirects():
    for bad_url in [
        "https://localhost/hook",
        "https://service.internal/hook",
        "https://user:pass@example.com/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest/meta-data",
    ]:
        with pytest.raises(ValidationFailure):
            validate_webhook_url(bad_url, allow_http_local=False)

    redir_client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(302, headers={"Location": "http://169.254.169.254"})))
    ok, code, _att, err = deliver_signed_webhook("https://example.com/hook", "ev", {}, client=redir_client)
    assert not ok and code == 302 and "redirect" in err.lower()

    slack_redir = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(302)))
    s_ok, s_err = send_slack_notification(
        "https://hooks.slack.com/services/T/B/X",
        SlackEventPayload(event_type="evaluation_started", project_name="P", application_name="A", evaluation_id="e", status="QUEUED"),
        client=slack_redir,
    )
    assert not s_ok and "redirect" in s_err.lower()


def test_per_job_docker_network_lifecycle():
    events = []

    class FakePerJobDocker:
        @contextmanager
        def temporary_registry_session(self, host, user, secret):
            yield None

        def pull_image(self, ref, timeout=300, env=None):
            events.append(("pull", ref))

        def verify_digest(self, ref, expected, env=None):
            return True

        def resolve_digest(self, ref, env=None):
            return "sha256:" + "c" * 64

        def create_per_job_network(self, name, evaluation_id):
            events.append(("net_create", name))

        def connect_container_to_network(self, name, cref):
            events.append(("net_connect", name, cref))

        def start_isolated_container(self, image, **kw):
            events.append(("start", kw["network"], kw["name"]))
            return "cid-pj"

        def is_running(self, cid):
            return True

        def get_logs(self, cid, tail=50, max_chars=4000):
            return ""

        def cleanup(self, cid):
            events.append(("cleanup", cid))

        def disconnect_container_from_network(self, name, cref):
            events.append(("net_disconnect", name, cref))

        def remove_network(self, name):
            events.append(("net_remove", name))

    seen_urls = []

    def fake_health(url, **kw):
        seen_urls.append(url)

    spec = ExecutionSpec(
        evaluation_id="eval-net-12345678",
        customer_id="cust-1",
        project_id="proj-1",
        application_id="app-1",
        registry_type="ghcr",
        image_repository="acme/app",
        image_digest="sha256:" + "c" * 64,
    )
    settings = Settings(
        worker_network_mode="per_job_network",
        worker_self_container_name="mrds-worker",
        worker_require_digest=True,
    )
    outcome = execute_customer_image(spec, [], docker=FakePerJobDocker(), settings=settings, health_wait=fake_health)
    assert outcome.status == "ok"
    assert seen_urls == ["http://mrds-eval-net-1234567:8000"]
    assert ("net_create", "mrds-job-eval-net-1234567") in events
    assert ("net_connect", "mrds-job-eval-net-1234567", "mrds-worker") in events
    assert ("net_disconnect", "mrds-job-eval-net-1234567", "mrds-worker") in events
    assert ("net_remove", "mrds-job-eval-net-1234567") in events


def test_deterministic_json_substring_regex_and_honest_tokens():
    json_case = GoldenCase(
        test_id="J1",
        question="return json",
        evaluation_criteria={
            "require_json": True,
            "required_json_fields": ["status", "refund_days"],
            "expected_substring": "eligible",
            "regex": r'"refund_days"\s*:\s*30',
        },
    )
    ok_score, ok_notes = score_correctness('{"status":"eligible","refund_days":30}', json_case)
    bad_score, bad_notes = score_correctness("not json at all", json_case)
    assert ok_score == 1.0 and ok_notes["json_valid"] is True
    assert bad_score <= 0.25 and bad_notes["json_valid"] is False

    # Honest token reporting: None when app returns no token_usage
    res_no_tok = [CaseResult(test_id="J1", question="q", status="ok", answer='{"status":"eligible","refund_days":30}', latency_ms=10.0)]
    s_none = evaluate_results([json_case], res_no_tok)
    assert s_none.evaluator_config["token_usage_reported"] is None
    assert s_none.evaluator_config["pass_rate"] == 1.0

    # Aggregated only when actually returned
    res_with_tok = [
        CaseResult(
            test_id="J1",
            question="q",
            status="ok",
            answer='{"status":"eligible","refund_days":30}',
            latency_ms=10.0,
            token_usage={"prompt_tokens": 50, "completion_tokens": 20},
        )
    ]
    s_tok = evaluate_results([json_case], res_with_tok)
    assert s_tok.evaluator_config["token_usage_reported"]["total_tokens"] == 70


def test_orphan_cleanup_preserves_active_and_reaps_stuck(tmp_path, monkeypatch):
    db_path = tmp_path / "reaper.db"
    configure_database(f"sqlite:///{db_path}")
    init_db()

    db = db_session.SessionLocal()
    try:
        from app.db.models import Customer
        cust = Customer(name="C", email="c@x.io", password_hash="h")
        db.add(cust)
        db.flush()
        proj = Project(customer_id=cust.id, name="P", slug="p")
        db.add(proj)
        db.flush()
        app_row = Application(customer_id=cust.id, project_id=proj.id, name="A", image_repository="ghcr.io/a/b")
        db.add(app_row)
        db.flush()
        ds = Dataset(customer_id=cust.id, project_id=proj.id, name="d", version="v1")
        db.add(ds)
        db.flush()

        stuck = Evaluation(
            customer_id=cust.id,
            project_id=proj.id,
            application_id=app_row.id,
            dataset_id=ds.id,
            status=EvaluationStatus.RUNNING_TESTS.value,
            image_reference="ghcr.io/a/b@sha256:" + "d" * 64,
            started_at=datetime.now(timezone.utc) - timedelta(hours=2),
        )
        fresh = Evaluation(
            customer_id=cust.id,
            project_id=proj.id,
            application_id=app_row.id,
            dataset_id=ds.id,
            status=EvaluationStatus.RUNNING_TESTS.value,
            image_reference="ghcr.io/a/b@sha256:" + "e" * 64,
            started_at=datetime.now(timezone.utc),
        )
        db.add_all([stuck, fresh])
        db.commit()
        stuck_id, fresh_id = stuck.id, fresh.id
    finally:
        db.close()

    reaped = reap_stuck_evaluations(timeout_seconds=600)
    assert stuck_id in reaped and fresh_id not in reaped

    # Orphan container cleanup preserves `fresh_id` and removes `stuck_id`
    cleaned = []

    def fake_run(cmd, **kw):
        if cmd[:2] == ["docker", "ps"]:
            return SimpleNamespace(
                returncode=0,
                stdout=f"c-active\t{fresh_id}\trunning\nc-orphan\t{stuck_id}\texited\n",
                stderr="",
            )
        if cmd[1] in ("stop", "rm"):
            cleaned.append(cmd[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    removed = cleanup_orphan_containers(docker=DockerManager(runner=fake_run))
    assert removed == ["c-orphan"]
    assert "c-active" not in cleaned
