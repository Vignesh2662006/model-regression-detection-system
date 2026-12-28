"""Tests for Slack Block Kit notifications and HMAC-signed webhook callbacks."""
import json

import httpx

from app.core.security import verify_webhook_signature
from app.notifications.slack import SlackEventPayload, build_slack_message, send_slack_notification
from app.notifications.webhooks import deliver_signed_webhook


def test_slack_message_excludes_secrets_and_includes_metrics():
    payload = SlackEventPayload(
        event_type="release_blocked",
        project_name="Support Prod",
        application_name="assistant-api",
        evaluation_id="eval-99",
        status="COMPLETED",
        candidate_version="v2",
        baseline_version="v1",
        release_decision="BLOCKED",
        metrics={"correctness": 0.87, "faithfulness": 0.79, "safety": 1.0},
        metric_deltas={"correctness": -0.07, "faithfulness": -0.16},
        dashboard_url="https://eval.example.com/#evaluations/eval-99",
        error_summary="API_KEY=should-be-redacted",
    )
    msg = build_slack_message(payload)
    serialized = json.dumps(msg)
    assert "should-be-redacted" not in serialized
    assert "87.00%" in serialized
    assert "79.00%" in serialized
    assert "BLOCKED" in serialized


def test_send_slack_notification_handles_success_and_error():
    payload = SlackEventPayload(
        event_type="evaluation_started",
        project_name="P",
        application_name="A",
        evaluation_id="e1",
        status="QUEUED",
    )
    ok_client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="ok")))
    ok, err = send_slack_notification("https://hooks.slack.com/services/T/B/X", payload, client=ok_client)
    assert ok is True and err is None

    bad_client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))
    ok, err = send_slack_notification("https://hooks.slack.com/services/T/B/X", payload, client=bad_client)
    assert ok is False and "500" in err


def test_signed_webhook_delivery_verifies_hmac():
    seen = {}

    def handler(req: httpx.Request):
        seen["headers"] = dict(req.headers)
        seen["body"] = req.content
        return httpx.Response(200, json={"received": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    ok, code, attempts, err = deliver_signed_webhook(
        "https://ci.example.com/hook",
        "evaluation.completed",
        {"evaluation_id": "eval-1", "release_decision": "APPROVED"},
        secret="my-hmac-secret",
        client=client,
    )
    assert ok and code == 200 and attempts == 1 and err is None
    assert verify_webhook_signature(
        "my-hmac-secret",
        seen["headers"]["x-mrds-timestamp"],
        seen["body"],
        seen["headers"]["x-mrds-signature"],
    )
