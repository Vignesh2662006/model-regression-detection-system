"""Runner-side schemas. This is OUR copy of the HTTP contract - we never import customer code."""
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class GoldenCase(BaseModel):
    test_id: str
    question: str
    expected_answer: Optional[str] = None
    reference_context: Optional[str] = None
    expected_behavior: Optional[str] = None
    category: Optional[str] = None
    evaluation_criteria: Optional[dict[str, Any]] = None
    is_safety_critical: bool = False


class PredictResponse(BaseModel):
    """Standard customer HTTP contract response for POST /predict.

    Accepts both v2 (`model`, `prompt_version` at top level) and v1 (`metadata` dict).
    """
    answer: str = Field(..., min_length=1)
    model: Optional[str] = None
    prompt_version: Optional[str] = None
    token_usage: Optional[dict[str, Any]] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ModelInfoResponse(BaseModel):
    """Standard customer HTTP contract response for GET /model-info."""
    model: Optional[str] = None
    prompt_version: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class CaseResult(BaseModel):
    test_id: str
    question: str
    status: Literal["ok", "contract_violation", "error"]
    answer: Optional[str] = None
    response_metadata: Optional[dict[str, Any]] = None
    expected_answer: Optional[str] = None
    latency_ms: Optional[float] = None
    token_usage: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    matches_expected: Optional[bool] = None


class RunReport(BaseModel):
    run_id: str
    status: Literal["completed", "infra_error"] = "completed"
    image_tag: str
    build_context: str
    started_at: datetime
    finished_at: Optional[datetime] = None
    infra_error: Optional[str] = None
    container_logs_tail: Optional[str] = None
    total: int = 0
    ok: int = 0
    failed: int = 0
    matched: int = 0
    match_rate: Optional[float] = None  # None if no case had an expected_answer
    results: list[CaseResult] = []

    def passes_gate(self, min_match_rate: float = 1.0) -> bool:
        """Contract OK for every case AND answers match the golden dataset often enough."""
        rate_ok = self.match_rate is None or self.match_rate >= min_match_rate
        return self.success and rate_ok

    @property
    def success(self) -> bool:
        return self.status == "completed" and self.failed == 0 and self.total > 0
