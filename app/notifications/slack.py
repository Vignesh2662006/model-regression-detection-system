"""Slack Block Kit notification client. Never sends secrets, PII, or full prompts."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.core.logging import get_logger
from app.core.security import redact_text

logger = get_logger(__name__)


@dataclass
class SlackEventPayload:
    event_type: str  # evaluation_started | evaluation_completed | regression_detected | release_blocked | evaluation_failed
    project_name: str
    application_name: str
    evaluation_id: str
    status: str
    candidate_version: str | None = None
    baseline_version: str | None = None
    release_decision: str | None = None
    metrics: dict[str, Any] | None = None
    metric_deltas: dict[str, Any] | None = None
    dashboard_url: str | None = None
    error_summary: str | None = None


_EVENT_TITLES = {
    "evaluation_started": "Evaluation Started",
    "evaluation_completed": "Evaluation Completed",
    "regression_detected": "Regression Detected",
    "release_blocked": "Release BLOCKED",
    "evaluation_failed": "Evaluation Failed",
}

_EVENT_EMOJI = {
    "evaluation_started": ":hourglass_flowing_sand:",
    "evaluation_completed": ":white_check_mark:",
    "regression_detected": ":warning:",
    "release_blocked": ":no_entry:",
    "evaluation_failed": ":x:",
}


def build_slack_message(payload: SlackEventPayload) -> dict[str, Any]:
    title = _EVENT_TITLES.get(payload.event_type, payload.event_type)
    emoji = _EVENT_EMOJI.get(payload.event_type, ":bell:")

    fields: list[dict[str, str]] = [
        {"type": "mrkdwn", "text": f"*Project:*\n{payload.project_name}"},
        {"type": "mrkdwn", "text": f"*Application:*\n{payload.application_name}"},
        {"type": "mrkdwn", "text": f"*Candidate:*\n`{payload.candidate_version or 'n/a'}`"},
        {"type": "mrkdwn", "text": f"*Baseline:*\n`{payload.baseline_version or 'none'}`"},
        {"type": "mrkdwn", "text": f"*Status:*\n`{payload.status}`"},
        {"type": "mrkdwn", "text": f"*Decision:*\n`{payload.release_decision or 'PENDING'}`"},
    ]

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{title} — {payload.application_name}"[:150]},
        },
        {"type": "section", "fields": fields},
    ]

    if payload.metrics:
        metric_lines = []
        for k in ("correctness", "faithfulness", "relevance", "safety"):
            if k in payload.metrics and payload.metrics[k] is not None:
                val = float(payload.metrics[k])
                delta_str = ""
                if payload.metric_deltas and payload.metric_deltas.get(k) is not None:
                    d = float(payload.metric_deltas[k])
                    delta_str = f" ({d:+.2%})"
                metric_lines.append(f"• *{k.title()}*: {val:.2%}{delta_str}")
        if metric_lines:
            blocks.append({
                "type": "section",
                "text": {"type": "mrkdwn", "text": "\n".join(metric_lines)},
            })

    if payload.error_summary:
        safe_err = redact_text(payload.error_summary, max_length=300)
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Error:* `{safe_err}`"},
        })

    if payload.dashboard_url:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"<{payload.dashboard_url}|View Evaluation Report>"},
        })

    return {
        "text": f"{emoji} {title} | {payload.project_name}/{payload.application_name} | {payload.evaluation_id}",
        "blocks": blocks,
    }


def send_slack_notification(
    webhook_url: str,
    payload: SlackEventPayload,
    *,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> tuple[bool, str | None]:
    """Send a Slack notification. Returns (success, error_message)."""
    if not webhook_url or not webhook_url.startswith("https://"):
        return False, "Invalid or missing Slack webhook URL"

    message = build_slack_message(payload)
    own_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        resp = http.post(webhook_url, json=message)
        if 300 <= resp.status_code < 400:
            return False, f"Slack webhook refused unexpected redirect (HTTP {resp.status_code})"
        if 200 <= resp.status_code < 300:
            return True, None
        return False, f"Slack returned HTTP {resp.status_code}: {resp.text[:200]}"
    except httpx.HTTPError as exc:
        logger.warning("slack_delivery_failed", extra={"error": str(exc), "event_type": payload.event_type})
        return False, str(exc)
    finally:
        if own_client:
            http.close()
