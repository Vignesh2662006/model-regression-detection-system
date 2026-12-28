"""Control plane API integration tests, multi-tenant isolation, async lifecycle, and baseline promotion."""
import pytest
from fastapi.testclient import TestClient

from app.api_main import app
from app.candidate_runner.docker_runner import ExecutionOutcome
from app.candidate_runner.schemas import CaseResult
from app.core.config import get_settings
from app.db.session import configure_database, init_db
from app.worker import dispatcher

VALID_DIGEST_1 = "sha256:" + "1" * 64
VALID_DIGEST_2 = "sha256:" + "2" * 64


@pytest.fixture()
def api_client(tmp_path, monkeypatch):
    db_path = tmp_path / "test_platform.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("QUEUE_BACKEND", "eager")
    monkeypatch.setenv("ENVIRONMENT", "test")
    get_settings.cache_clear()
    configure_database(f"sqlite:///{db_path}")
    init_db()

    # Fake execution plane worker so API tests never require Docker or external LLMs
    state = {"answer_mode": "good"}

    def fake_executor(spec, cases, docker=None, on_state=None, is_cancelled=None):
        if on_state:
            on_state("PULLING_IMAGE", {"image": spec.image_repository})
            on_state("STARTING_CONTAINER", None)
            on_state("WAITING_FOR_HEALTH", None)
            on_state("RUNNING_TESTS", {"total": len(cases)})
        if state["answer_mode"] == "fail":
            return ExecutionOutcome(
                status="infra_error",
                image_reference=f"{spec.image_repository}@{spec.image_digest}",
                infra_error="Container crashed on startup",
                container_logs_tail="API_KEY=secretvalue\nTraceback...",
            )
        results = []
        for c in cases:
            ans = c.expected_answer if state["answer_mode"] == "good" else "Completely wrong answer sk-1234567890abcdefghijklmnop"
            results.append(CaseResult(
                test_id=c.test_id,
                question=c.question,
                status="ok",
                answer=ans,
                response_metadata={"test_id": c.test_id, "model": "cust-model", "prompt_version": "v1"},
                expected_answer=c.expected_answer,
                latency_ms=42.5,
            ))
        return ExecutionOutcome(
            status="ok",
            image_reference=f"{spec.image_repository}@{spec.image_digest}",
            resolved_digest=spec.image_digest,
            model_name="cust-model",
            prompt_version="v1",
            case_results=results,
            startup_duration_seconds=1.2,
        )

    def fake_dispatch(eval_id: str) -> str:
        from app.worker.tasks import run_evaluation_job
        run_evaluation_job(eval_id, executor=fake_executor)
        return "mock-task-id"

    monkeypatch.setattr(dispatcher, "dispatch_evaluation", fake_dispatch)
    # Also patch reference imported by evaluations router
    from app.api.v1 import evaluations as eval_router
    monkeypatch.setattr(eval_router, "dispatch_evaluation", fake_dispatch)

    with TestClient(app) as client:
        yield client, state

    get_settings.cache_clear()


def _register(client: TestClient, email: str, name: str = "User"):
    r = client.post("/api/v1/auth/register", json={"name": name, "email": email, "password": "StrongPassword123!"})
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_observability_endpoints(api_client):
    client, _ = api_client
    h = client.get("/health")
    assert h.status_code == 200 and h.json()["status"] == "healthy"
    assert "x-correlation-id" in h.headers
    rd = client.get("/ready")
    assert rd.status_code == 200 and rd.json()["status"] == "ready"
    m = client.get("/metrics")
    assert m.status_code == 200


def test_end_to_end_control_plane_and_baseline_regression(api_client):
    client, state = api_client
    headers = _register(client, "alice@acme.ai", "Alice")

    # API key works for CI/CD callers
    key_resp = client.post("/api/v1/auth/api-keys", json={"name": "gh-actions"}, headers=headers)
    assert key_resp.status_code == 201
    api_key = key_resp.json()["api_key"]
    assert api_key.startswith("mrds_")
    ci_headers = {"X-API-Key": api_key}

    # Encrypted registry credential (secret never returned)
    cred = client.post(
        "/api/v1/registry-credentials",
        json={"name": "ghcr-ro", "registry_type": "ghcr", "registry_host": "ghcr.io", "username": "bot", "secret": "ghp_secret123"},
        headers=headers,
    )
    assert cred.status_code == 201
    assert "ghp_secret123" not in cred.text
    cred_id = cred.json()["id"]

    # Create project
    proj = client.post("/api/v1/projects", json={"name": "Support App"}, headers=headers)
    assert proj.status_code == 201
    pid = proj.json()["id"]

    # Upload golden dataset
    ds = client.post(
        f"/api/v1/projects/{pid}/datasets",
        json={
            "name": "golden-support",
            "version": "v1",
            "cases": [
                {"test_id": "TC1", "question": "Reset password?", "expected_answer": "Use the Forgot Password option."},
                {"test_id": "TC2", "question": "Track order?", "expected_answer": "Use the tracking link in your email."},
                {"test_id": "TC3", "question": "Refund window?", "expected_answer": "Refunds are available within 30 days."},
            ],
        },
        headers=headers,
    )
    assert ds.status_code == 201
    ds_id = ds.json()["id"]

    # Register external app (metadata only, no execution)
    app_r = client.post(
        f"/api/v1/projects/{pid}/applications",
        json={
            "name": "support-api",
            "registry_type": "ghcr",
            "image_repository": "ghcr.io/acme/support-api",
            "image_digest": VALID_DIGEST_1,
            "dataset_id": ds_id,
            "credential_id": cred_id,
        },
        headers=headers,
    )
    assert app_r.status_code == 201
    aid = app_r.json()["id"]

    # Configure Slack (encrypted, write-only)
    sl = client.put(
        f"/api/v1/projects/{pid}/slack",
        json={"slack_enabled": False, "slack_channel_label": "#releases", "slack_webhook_url": "https://hooks.slack.com/services/T/B/X"},
        headers=headers,
    )
    assert sl.status_code == 200 and sl.json()["slack_configured"] is True

    # Trigger evaluation v1 via CI API key + idempotency
    ev1 = client.post(
        "/api/v1/evaluations",
        json={"project_id": pid, "application_id": aid, "image_digest": VALID_DIGEST_1, "candidate_version": "v1", "idempotency_key": "run-v1"},
        headers=ci_headers,
    )
    assert ev1.status_code == 202
    ev1_id = ev1.json()["evaluation_id"]

    replay = client.post(
        "/api/v1/evaluations",
        json={"project_id": pid, "application_id": aid, "image_digest": VALID_DIGEST_1, "idempotency_key": "run-v1"},
        headers=ci_headers,
    )
    assert replay.json()["evaluation_id"] == ev1_id and replay.json()["idempotent_replay"] is True

    res1 = client.get(f"/api/v1/evaluations/{ev1_id}/results", headers=ci_headers).json()
    assert res1["status"] == "COMPLETED"
    assert res1["release_decision"] == "APPROVED"
    assert res1["correctness"] == 1.0
    assert len(res1["case_results"]) == 3

    # Explicitly promote APPROVED run to active baseline
    prom = client.post(f"/api/v1/evaluations/{ev1_id}/promote-baseline", json={"version_label": "v1"}, headers=headers)
    assert prom.status_code == 201

    # Trigger regressed candidate v2 -> BLOCKED
    state["answer_mode"] = "bad"
    ev2 = client.post(
        "/api/v1/evaluations",
        json={"project_id": pid, "application_id": aid, "image_digest": VALID_DIGEST_2, "candidate_version": "v2"},
        headers=ci_headers,
    )
    ev2_id = ev2.json()["evaluation_id"]
    res2 = client.get(f"/api/v1/evaluations/{ev2_id}/results", headers=ci_headers).json()
    assert res2["status"] == "COMPLETED"
    assert res2["release_decision"] == "BLOCKED"
    assert res2["critical_safety_failures"] == 3
    assert res2["metric_deltas"]["correctness"] < 0

    # Cannot promote BLOCKED evaluation to baseline
    bad_prom = client.post(f"/api/v1/evaluations/{ev2_id}/promote-baseline", json={"version_label": "v2"}, headers=headers)
    assert bad_prom.status_code == 409

    # Infra failure stores redacted logs
    state["answer_mode"] = "fail"
    ev3 = client.post(
        "/api/v1/evaluations",
        json={"project_id": pid, "application_id": aid, "image_digest": VALID_DIGEST_2, "candidate_version": "v3"},
        headers=ci_headers,
    )
    res3 = client.get(f"/api/v1/evaluations/{ev3.json()['evaluation_id']}", headers=ci_headers).json()
    assert res3["status"] == "FAILED"
    assert "secretvalue" not in (res3["container_logs_tail"] or "")

    # Slack notification history recorded (skipped because slack_enabled=False)
    notes = client.get(f"/api/v1/projects/{pid}/notifications", headers=headers).json()
    assert len(notes) >= 4


def test_strict_multi_tenant_isolation(api_client):
    client, _ = api_client
    alice = _register(client, "alice@tenant-a.io", "Alice")
    bob = _register(client, "bob@tenant-b.io", "Bob")

    proj = client.post("/api/v1/projects", json={"name": "Alice Secret"}, headers=alice).json()
    pid = proj["id"]
    cred = client.post(
        "/api/v1/registry-credentials",
        json={"name": "a-cred", "registry_type": "ghcr", "registry_host": "ghcr.io", "username": "a", "secret": "s"},
        headers=alice,
    ).json()
    ds = client.post(
        f"/api/v1/projects/{pid}/datasets",
        json={"name": "ds", "version": "v1", "cases": [{"test_id": "T1", "question": "q", "expected_answer": "a"}]},
        headers=alice,
    ).json()
    app_r = client.post(
        f"/api/v1/projects/{pid}/applications",
        json={"name": "a-app", "registry_type": "ghcr", "image_repository": "ghcr.io/a/app", "dataset_id": ds["id"]},
        headers=alice,
    ).json()
    ev = client.post(
        "/api/v1/evaluations",
        json={"project_id": pid, "application_id": app_r["id"], "image_digest": VALID_DIGEST_1},
        headers=alice,
    ).json()

    # Bob cannot access ANY of Alice's resources
    assert client.get("/api/v1/projects", headers=bob).json() == []
    assert client.get(f"/api/v1/projects/{pid}", headers=bob).status_code == 404
    assert client.delete(f"/api/v1/projects/{pid}", headers=bob).status_code == 404
    assert client.get(f"/api/v1/projects/{pid}/applications", headers=bob).status_code == 404
    assert client.get(f"/api/v1/datasets/{ds['id']}", headers=bob).status_code == 404
    assert client.get(f"/api/v1/evaluations/{ev['evaluation_id']}", headers=bob).status_code == 404
    assert client.get(f"/api/v1/evaluations/{ev['evaluation_id']}/results", headers=bob).status_code == 404
    assert client.delete(f"/api/v1/registry-credentials/{cred['id']}", headers=bob).status_code == 404
