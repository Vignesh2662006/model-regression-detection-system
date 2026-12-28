"""Tests for external registry adapters and the isolated Docker execution runner."""
import json
from types import SimpleNamespace

import httpx
import pytest

from app.candidate_runner.api_client import CandidateClient
from app.candidate_runner.docker_manager import DockerError, DockerManager
from app.candidate_runner.docker_runner import ExecutionSpec, execute_customer_image
from app.candidate_runner.schemas import GoldenCase
from app.core.config import Settings
from app.registry.base import RegistryCredentials, RegistryError
from app.registry.factory import get_registry_adapter

VALID_DIGEST = "sha256:" + "b" * 64


def test_registry_adapters():
    ghcr = get_registry_adapter("ghcr")
    ref = ghcr.normalize_reference("Org/MyApp", digest=VALID_DIGEST)
    assert ref.pull_reference == f"ghcr.io/org/myapp@{VALID_DIGEST}"
    assert ref.is_digest_pinned

    dh = get_registry_adapter("dockerhub")
    dh_ref = dh.normalize_reference("acme/bot", tag="1.2")
    assert dh_ref.pull_reference == "docker.io/acme/bot:1.2"

    ecr = get_registry_adapter("ecr")
    with pytest.raises(RegistryError):
        ecr.normalize_reference("my-repo", digest=VALID_DIGEST)
    ecr_ref = ecr.normalize_reference("123456.dkr.ecr.us-east-1.amazonaws.com/my-app", digest=VALID_DIGEST)
    assert ecr_ref.is_digest_pinned

    with pytest.raises(RegistryError):
        get_registry_adapter("unknown-reg")


def test_docker_manager_isolated_container_flags():
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return SimpleNamespace(returncode=0, stdout="cid-123\n", stderr="")

    dm = DockerManager(runner=fake_run)
    cid = dm.start_isolated_container(
        f"ghcr.io/org/app@{VALID_DIGEST}",
        container_port=9000,
        cpus="0.5",
        memory="256m",
        pids_limit=128,
        read_only_rootfs=True,
        network="mrds-eval-isolated",
        user="10001:10001",
    )
    assert cid == "cid-123"
    cmd = calls[0][0]
    assert "--cap-drop" in cmd and "ALL" in cmd
    assert "--security-opt" in cmd and "no-new-privileges" in cmd
    assert "--read-only" in cmd and "--tmpfs" in cmd
    assert "--cpus" in cmd and "0.5" in cmd
    assert "--memory" in cmd and "256m" in cmd
    assert "--pids-limit" in cmd and "128" in cmd
    assert "--network" in cmd and "mrds-eval-isolated" in cmd
    assert "--user" in cmd and "10001:10001" in cmd
    assert "127.0.0.1::9000" in cmd
    assert "--privileged" not in cmd
    assert not any("docker.sock" in a for a in cmd)


def test_temporary_registry_session_uses_stdin_and_cleans_up():
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    dm = DockerManager(runner=fake_run)
    with dm.temporary_registry_session("ghcr.io", "bot", "super-secret") as env:
        assert env and "DOCKER_CONFIG" in env
    assert calls[0][0][:4] == ["docker", "login", "ghcr.io", "-u"]
    assert "--password-stdin" in calls[0][0]
    assert calls[0][1]["input"] == "super-secret"
    assert "super-secret" not in " ".join(calls[0][0])
    assert calls[1][0][:3] == ["docker", "logout", "ghcr.io"]


class FakeExecDocker:
    def __init__(self, fail_pull=False, fail_digest=False):
        self.fail_pull = fail_pull
        self.fail_digest = fail_digest
        self.events = []

    from contextlib import contextmanager

    @contextmanager
    def temporary_registry_session(self, host, user, secret):
        self.events.append(("auth", host, user))
        yield {"DOCKER_CONFIG": "/tmp/mock"}

    def pull_image(self, ref, timeout=300, env=None):
        self.events.append(("pull", ref))
        if self.fail_pull:
            raise DockerError("pull unauthorized")

    def verify_digest(self, ref, expected, env=None):
        self.events.append(("verify", expected))
        if self.fail_digest:
            raise DockerError("Image digest mismatch")
        return True

    def resolve_digest(self, ref, env=None):
        return VALID_DIGEST

    def ensure_isolated_network(self, name):
        self.events.append(("network", name))

    def start_isolated_container(self, image, **kw):
        self.events.append(("start", image))
        return "container-xyz"

    def get_host_port(self, cid, port):
        return 49999

    def is_running(self, cid):
        return True

    def get_logs(self, cid, tail=50, max_chars=4000):
        return "stderr tail"

    def cleanup(self, cid):
        self.events.append(("cleanup", cid))


def _mock_client_factory(base_url, timeout=10.0, **kw):
    def handler(req: httpx.Request):
        if req.url.path == "/model-info":
            return httpx.Response(200, json={"model": "demo-llm", "prompt_version": "v2"})
        body = json.loads(req.content)
        return httpx.Response(200, json={
            "answer": "Use the Forgot Password option.",
            "model": "demo-llm",
            "prompt_version": "v2",
            "metadata": {"test_id": body["metadata"]["test_id"]},
        })

    return CandidateClient(
        base_url,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        predict_path=kw.get("predict_path", "/predict"),
        model_info_path=kw.get("model_info_path", "/model-info"),
    )


def test_execute_customer_image_full_lifecycle():
    states = []
    dm = FakeExecDocker()
    spec = ExecutionSpec(
        evaluation_id="eval-1",
        customer_id="cust-1",
        project_id="proj-1",
        application_id="app-1",
        registry_type="ghcr",
        image_repository="acme/support-bot",
        image_digest=VALID_DIGEST,
        credentials=RegistryCredentials(username="u", secret="tok", registry_host="ghcr.io"),
    )
    cases = [GoldenCase(test_id="TC1", question="reset password", expected_answer="Use the Forgot Password option.")]
    outcome = execute_customer_image(
        spec,
        cases,
        docker=dm,
        settings=Settings(worker_require_digest=True),
        on_state=lambda s, _m: states.append(s),
        client_factory=_mock_client_factory,
        health_wait=lambda *a, **k: None,
    )
    assert outcome.status == "ok"
    assert outcome.model_name == "demo-llm"
    assert outcome.prompt_version == "v2"
    assert outcome.resolved_digest == VALID_DIGEST
    assert len(outcome.case_results) == 1
    assert states == ["PULLING_IMAGE", "STARTING_CONTAINER", "WAITING_FOR_HEALTH", "RUNNING_TESTS"]
    assert ("cleanup", "container-xyz") in dm.events


def test_execute_customer_image_rejects_mutable_tag_when_digest_required():
    spec = ExecutionSpec(
        evaluation_id="eval-2",
        customer_id="cust-1",
        project_id="proj-1",
        application_id="app-1",
        registry_type="ghcr",
        image_repository="acme/support-bot",
        image_tag="latest",
    )
    outcome = execute_customer_image(
        spec,
        [],
        docker=FakeExecDocker(),
        settings=Settings(worker_require_digest=True),
    )
    assert outcome.status == "infra_error"
    assert "digest" in outcome.infra_error.lower()


def test_execute_customer_image_cleans_up_when_cancelled():
    dm = FakeExecDocker()
    spec = ExecutionSpec(
        evaluation_id="eval-3",
        customer_id="cust-1",
        project_id="proj-1",
        application_id="app-1",
        registry_type="ghcr",
        image_repository="acme/support-bot",
        image_digest=VALID_DIGEST,
    )
    flag = {"cancel": False}

    def on_state(st, _m):
        if st == "STARTING_CONTAINER":
            flag["cancel"] = True

    outcome = execute_customer_image(
        spec,
        [GoldenCase(test_id="TC1", question="q")],
        docker=dm,
        settings=Settings(worker_require_digest=True),
        on_state=on_state,
        is_cancelled=lambda: flag["cancel"],
        health_wait=lambda *a, **k: None,
    )
    assert outcome.status == "cancelled"
    assert ("cleanup", "container-xyz") in dm.events
