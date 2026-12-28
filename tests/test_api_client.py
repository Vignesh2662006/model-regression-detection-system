import httpx
import pytest

from app.candidate_runner.api_client import (
    CandidateApiError,
    CandidateClient,
    ContractError,
)


def client_for(handler):
    return CandidateClient("http://x", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_valid_response():
    c = client_for(lambda r: httpx.Response(200, json={"answer": "hi", "metadata": {"test_id": "T1"}}))
    resp, latency = c.predict("q", {"test_id": "T1"})
    assert resp.answer == "hi" and latency >= 0


@pytest.mark.parametrize("body", [{"metadata": {}}, {"answer": "", "metadata": {}}, {"answer": "a"}, [1]])
def test_contract_violations(body):
    with pytest.raises(ContractError):
        client_for(lambda r: httpx.Response(200, json=body)).predict("q", {})


def test_missing_test_id_echo_is_violation():
    c = client_for(lambda r: httpx.Response(200, json={"answer": "a", "metadata": {}}))
    with pytest.raises(ContractError, match="test_id"):
        c.predict("q", {"test_id": "T1"})


def test_non_json_body():
    with pytest.raises(ContractError):
        client_for(lambda r: httpx.Response(200, text="<html>")).predict("q", {})


def test_http_error_and_network_error():
    with pytest.raises(CandidateApiError, match="500"):
        client_for(lambda r: httpx.Response(500)).predict("q", {})
    def boom(r): raise httpx.ConnectError("x")
    with pytest.raises(CandidateApiError):
        client_for(boom).predict("q", {})
