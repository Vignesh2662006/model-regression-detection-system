"""Optional real-Docker E2E test (builds a tiny ephemeral stub outside the platform repo)."""
import pytest

from app.candidate_runner.docker_manager import DockerError, DockerManager
from app.candidate_runner.docker_runner import ExecutionSpec, execute_customer_image
from app.candidate_runner.schemas import GoldenCase
from app.core.config import Settings

STUB_SERVER = r'''
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

class H(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "healthy"})
        if self.path == "/model-info":
            return self._send(200, {"model": "ephemeral-stub", "prompt_version": "e2e-v1"})
        return self._send(404, {"error": "not_found"})

    def do_POST(self):
        if self.path == "/predict":
            n = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(n))
            tid = data.get("request_id") or data.get("metadata", {}).get("test_id")
            return self._send(200, {
                "answer": "You can reset your password using the Forgot Password option.",
                "model": "ephemeral-stub",
                "prompt_version": "e2e-v1",
                "metadata": {"test_id": tid},
            })
        return self._send(404, {"error": "not_found"})

    def log_message(self, *args):
        pass

HTTPServer(("0.0.0.0", 8000), H).serve_forever()
'''

STUB_DOCKERFILE = """FROM python:3.12-slim
WORKDIR /srv
COPY server.py .
RUN useradd --no-create-home --uid 10001 stubuser
USER stubuser
EXPOSE 8000
CMD ["python", "server.py"]
"""


@pytest.mark.e2e
def test_real_docker_execution_e2e(tmp_path):
    (tmp_path / "server.py").write_text(STUB_SERVER, encoding="utf-8")
    (tmp_path / "Dockerfile").write_text(STUB_DOCKERFILE, encoding="utf-8")

    tag = "mrds-e2e-stub:local"
    dm = DockerManager()
    try:
        dm.build_image(tmp_path, tag)
    except DockerError as exc:
        pytest.skip(f"Docker daemon unavailable: {exc}")

    try:
        spec = ExecutionSpec(
            evaluation_id="e2e-run-1",
            customer_id="e2e-cust",
            project_id="e2e-proj",
            application_id="e2e-app",
            registry_type="local",
            image_repository="mrds-e2e-stub",
            image_tag="local",
            skip_pull=True,
            health_timeout_seconds=30.0,
        )
        cases = [
            GoldenCase(
                test_id="E2E-1",
                question="How do I reset my password?",
                expected_answer="You can reset your password using the Forgot Password option.",
            )
        ]
        outcome = execute_customer_image(
            spec,
            cases,
            docker=dm,
            settings=Settings(
                worker_allow_local_images=True,
                worker_require_digest=False,
                worker_read_only_rootfs=True,
            ),
        )
        assert outcome.status == "ok", outcome.infra_error
        assert outcome.model_name == "ephemeral-stub"
        assert len(outcome.case_results) == 1
        assert outcome.case_results[0].status == "ok"
    finally:
        try:
            dm.remove_image(tag)
        except DockerError:
            pass
