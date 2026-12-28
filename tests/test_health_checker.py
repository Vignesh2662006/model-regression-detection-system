import httpx
import pytest

from app.candidate_runner.health_checker import HealthCheckError, wait_until_healthy


class Clock:
    def __init__(self): self.t = 0.0
    def now(self): return self.t
    def sleep(self, s): self.t += s


def run(handler, **kw):
    c = Clock()
    client = httpx.Client(transport=httpx.MockTransport(handler))
    wait_until_healthy("http://x", client=client, sleep=c.sleep, clock=c.now, **kw)


def test_becomes_healthy_after_retries():
    n = {"i": 0}
    def handler(req):
        n["i"] += 1
        if n["i"] < 3:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"status": "healthy"})
    run(handler)
    assert n["i"] == 3


def test_times_out():
    with pytest.raises(HealthCheckError, match="Not healthy"):
        run(lambda r: httpx.Response(503), timeout=2)


def test_fails_fast_when_container_dead():
    with pytest.raises(HealthCheckError, match="exited"):
        run(lambda r: httpx.Response(200, json={"status": "healthy"}), is_alive=lambda: False)
