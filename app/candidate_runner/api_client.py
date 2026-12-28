import time
from typing import Any, Optional

import httpx
from pydantic import ValidationError

from app.candidate_runner.schemas import ModelInfoResponse, PredictResponse


class CandidateApiError(RuntimeError):
    """Transport problem or non-200 status."""


class ContractError(RuntimeError):
    """200 response whose body violates the agreed contract."""


class CandidateClient:
    def __init__(
        self,
        base_url: str,
        timeout: float = 10.0,
        client: Optional[httpx.Client] = None,
        predict_path: str = "/predict",
        model_info_path: str = "/model-info",
        max_response_chars: int = 20_000,
    ):
        self.base_url = base_url.rstrip("/")
        self.predict_path = "/" + predict_path.lstrip("/")
        self.model_info_path = "/" + model_info_path.lstrip("/")
        self.max_response_chars = max_response_chars
        self._client = client or httpx.Client(timeout=timeout)

    def predict(
        self,
        question: str,
        metadata: dict[str, Any],
        *,
        request_id: str | None = None,
        require_test_id_echo: bool = True,
    ) -> tuple[PredictResponse, float]:
        payload: dict[str, Any] = {"question": question, "metadata": metadata}
        if request_id is not None:
            payload["request_id"] = request_id
        elif metadata.get("test_id") is not None:
            payload["request_id"] = str(metadata["test_id"])

        start = time.perf_counter()
        try:
            resp = self._client.post(f"{self.base_url}{self.predict_path}", json=payload)
        except httpx.HTTPError as exc:
            raise CandidateApiError(f"Request failed: {exc!r}") from exc
        latency_ms = (time.perf_counter() - start) * 1000

        if resp.status_code != 200:
            raise CandidateApiError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            body = resp.json()
            if not isinstance(body, dict):
                raise ContractError("Response JSON must be an object")
            if "metadata" not in body:
                # Backward compatible error if neither top-level model nor metadata object exists
                raise ContractError("Response missing required 'metadata' object")
            parsed = PredictResponse.model_validate(body)
        except ContractError:
            raise
        except (ValueError, ValidationError) as exc:
            raise ContractError(f"Response does not match contract: {exc}") from exc

        if len(parsed.answer) > self.max_response_chars:
            parsed.answer = parsed.answer[: self.max_response_chars]

        sent_id = metadata.get("test_id")
        if require_test_id_echo and sent_id is not None and parsed.metadata.get("test_id") != sent_id:
            raise ContractError("Response metadata did not echo test_id")
        return parsed, latency_ms

    def get_model_info(self) -> ModelInfoResponse | None:
        """Query GET /model-info (best-effort; returns None if endpoint returns 404)."""
        try:
            resp = self._client.get(f"{self.base_url}{self.model_info_path}")
        except httpx.HTTPError:
            return None
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            return None
        try:
            return ModelInfoResponse.model_validate(resp.json())
        except (ValueError, ValidationError):
            return None

    def close(self) -> None:
        self._client.close()
