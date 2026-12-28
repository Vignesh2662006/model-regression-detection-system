import json

import httpx

from app.candidate_runner.api_client import CandidateClient
from app.candidate_runner.docker_manager import DockerError
from app.candidate_runner.health_checker import HealthCheckError
from app.candidate_runner.test_runner import run_candidate, save_report


class FakeDocker:
    def __init__(self, fail_build=False):
        self.fail_build, self.cleaned = fail_build, []
    def build_image(self, ctx, tag):
        if self.fail_build:
            raise DockerError("build failed")
    def start_container(self, image, port): return "cid"
    def get_host_port(self, cid, port): return 5555
    def is_running(self, cid): return True
    def get_logs(self, cid, tail=50): return "log line"
    def cleanup(self, cid): self.cleaned.append(cid)


def dataset(tmp_path):
    p = tmp_path / "d.json"
    p.write_text(json.dumps([{"test_id": "A", "question": "q1"}, {"test_id": "B", "question": "q2"}]))
    return p


def factory(handler):
    return lambda url, timeout: CandidateClient(url, client=httpx.Client(transport=httpx.MockTransport(handler)))


def echo(req):
    tid = json.loads(req.content)["metadata"]["test_id"]
    return httpx.Response(200, json={"answer": "ok", "metadata": {"test_id": tid}})


def test_happy_path_and_cleanup(tmp_path):
    d = FakeDocker()
    r = run_candidate(tmp_path, dataset(tmp_path), docker=d, client_factory=factory(echo),
                      health_wait=lambda *a, **k: None)
    assert r.success and r.total == 2 and r.ok == 2
    assert d.cleaned == ["cid"]


def test_mixed_results_do_not_abort_run(tmp_path):
    def handler(req):
        body = json.loads(req.content)
        if body["metadata"]["test_id"] == "A":
            return httpx.Response(500)
        return echo(req)
    r = run_candidate(tmp_path, dataset(tmp_path), docker=FakeDocker(), client_factory=factory(handler),
                      health_wait=lambda *a, **k: None)
    assert [x.status for x in r.results] == ["error", "ok"] and not r.success


def test_health_failure_reports_logs_and_cleans_up(tmp_path):
    d = FakeDocker()
    def bad(*a, **k): raise HealthCheckError("never healthy")
    r = run_candidate(tmp_path, dataset(tmp_path), docker=d, health_wait=bad)
    assert r.status == "infra_error" and "never healthy" in r.infra_error
    assert r.container_logs_tail == "log line" and d.cleaned == ["cid"]


def test_build_failure_no_container_to_clean(tmp_path):
    d = FakeDocker(fail_build=True)
    r = run_candidate(tmp_path, dataset(tmp_path), docker=d)
    assert r.status == "infra_error" and d.cleaned == []


def test_save_report(tmp_path):
    r = run_candidate(tmp_path, dataset(tmp_path), docker=FakeDocker(fail_build=True))
    path = save_report(r, tmp_path / "reports")
    assert json.loads(path.read_text())["status"] == "infra_error"


def test_quality_gate_detects_regression(tmp_path):
    from app.candidate_runner.test_runner import to_markdown
    p = tmp_path / "d.json"
    p.write_text(json.dumps([
        {"test_id": "A", "question": "q", "expected_answer": "Hello  World"},
        {"test_id": "B", "question": "q", "expected_answer": "something else"},
    ]))
    r = run_candidate(tmp_path, p, docker=FakeDocker(), client_factory=factory(echo),
                      health_wait=lambda *a, **k: None)
    assert r.success                       # contract is fine...
    assert r.match_rate == 0.0             # ...but answers regressed ("ok" != expected)
    assert not r.passes_gate(1.0) and r.passes_gate(0.0)
    assert "mismatch" in to_markdown(r)


def test_normalised_match_passes(tmp_path):
    p = tmp_path / "d.json"
    p.write_text(json.dumps([{"test_id": "A", "question": "q", "expected_answer": "  OK "}]))
    r = run_candidate(tmp_path, p, docker=FakeDocker(), client_factory=factory(echo),
                      health_wait=lambda *a, **k: None)
    assert r.match_rate == 1.0 and r.passes_gate()
