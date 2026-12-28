import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from app.candidate_runner.api_client import (
    CandidateApiError,
    CandidateClient,
    ContractError,
)
from app.candidate_runner.docker_manager import DockerError, DockerManager
from app.candidate_runner.health_checker import HealthCheckError, wait_until_healthy
from app.candidate_runner.schemas import CaseResult, GoldenCase, RunReport

CONTAINER_PORT = 8000


def load_golden_dataset(path: str | Path) -> list[GoldenCase]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [GoldenCase.model_validate(item) for item in data]


def run_candidate(
    build_context: str | Path,
    dataset_path: str | Path,
    image_tag: str = "customer-app:candidate",
    docker: Optional[DockerManager] = None,
    health_timeout: float = 30.0,
    request_timeout: float = 10.0,
    client_factory: Callable[..., CandidateClient] = CandidateClient,
    health_wait: Callable = wait_until_healthy,
) -> RunReport:
    docker = docker or DockerManager()
    report = RunReport(
        run_id=uuid.uuid4().hex[:8], image_tag=image_tag, build_context=str(build_context),
        started_at=datetime.now(timezone.utc),
    )
    cases = load_golden_dataset(dataset_path)  # bad dataset = caller error, fail loudly
    container_id: Optional[str] = None
    try:
        docker.build_image(build_context, image_tag)
        container_id = docker.start_container(image_tag, CONTAINER_PORT)
        base_url = f"http://127.0.0.1:{docker.get_host_port(container_id, CONTAINER_PORT)}"
        health_wait(base_url, timeout=health_timeout, is_alive=lambda: docker.is_running(container_id))

        client = client_factory(base_url, timeout=request_timeout)
        try:
            for case in cases:
                report.results.append(_run_case(client, case))
        finally:
            client.close()
    except (DockerError, HealthCheckError) as exc:
        report.status = "infra_error"
        report.infra_error = str(exc)
        if container_id:
            report.container_logs_tail = docker.get_logs(container_id)
    finally:
        if container_id:
            docker.cleanup(container_id)  # always runs, even on failure

    report.total = len(report.results)
    report.ok = sum(r.status == "ok" for r in report.results)
    report.failed = report.total - report.ok
    scored = [r for r in report.results if r.matches_expected is not None]
    report.matched = sum(r.matches_expected for r in scored)
    report.match_rate = round(report.matched / len(scored), 4) if scored else None
    report.finished_at = datetime.now(timezone.utc)
    return report


def _run_case(client: CandidateClient, case: GoldenCase) -> CaseResult:
    base = dict(test_id=case.test_id, question=case.question, expected_answer=case.expected_answer)
    try:
        resp, latency = client.predict(case.question, {"test_id": case.test_id})
        matches = None if case.expected_answer is None else _norm(resp.answer) == _norm(case.expected_answer)
        return CaseResult(**base, status="ok", answer=resp.answer, matches_expected=matches,
                          response_metadata=resp.metadata, latency_ms=round(latency, 2))
    except ContractError as exc:
        return CaseResult(**base, status="contract_violation", error=str(exc))
    except CandidateApiError as exc:
        return CaseResult(**base, status="error", error=str(exc))


def save_report(report: RunReport, reports_dir: str | Path = "reports") -> Path:
    out_dir = Path(reports_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = report.started_at.strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"run_{stamp}_{report.run_id}.json"
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return path


def _norm(text: str) -> str:
    """Whitespace/case-insensitive comparison. A deliberately simple stand-in for the
    future evaluation engine (semantic scoring, LLM-as-judge, ...)."""
    return " ".join(text.lower().split())


def to_markdown(report: RunReport, min_match_rate: float = 1.0) -> str:
    """Short human-readable summary for PR comments / GitHub step summary."""
    passed = report.passes_gate(min_match_rate)
    lines = [f"## {'PASS' if passed else 'FAIL'} - Candidate regression check", ""]
    if report.status == "infra_error":
        lines += [f"**Infrastructure error:** {report.infra_error}", ""]
        if report.container_logs_tail:
            lines += ["```", report.container_logs_tail, "```"]
        return "\n".join(lines)
    rate = "n/a" if report.match_rate is None else f"{report.match_rate:.0%}"
    lines += [f"- Image: `{report.image_tag}`",
              f"- Contract OK: {report.ok}/{report.total}",
              f"- Matches golden answers: {report.matched} ({rate}, required {min_match_rate:.0%})", ""]
    bad = [r for r in report.results if r.status != "ok" or r.matches_expected is False]
    if bad:
        lines += ["| Test | Problem | Expected | Got |", "|---|---|---|---|"]
        for r in bad:
            problem = r.status if r.status != "ok" else "mismatch"
            lines.append(f"| {r.test_id} | {problem} | {r.expected_answer or ''} | {r.answer or r.error or ''} |")
    return "\n".join(lines)
