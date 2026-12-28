"""HMAC-SHA256 signed webhook delivery for customer CI/CD callbacks."""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.core.logging import get_logger
from app.core.security import sign_webhook_payload

logger = get_logger(__name__)


def deliver_signed_webhook(
    url: str,
    event_type: str,
    data: dict[str, Any],
    *,
    secret: str | None = None,
    timeout: float = 10.0,
    max_retries: int = 3,
    client: httpx.Client | None = None,
) -> tuple[bool, int | None, int, str | None]:
    """Deliver a JSON callback with HMAC-SHA256 signature headers.

    Returns: (delivered, status_code, attempts, error_message)
    """
    body_bytes = json.dumps(
        {"event_type": event_type, "data": data},
        separators=(",", ":"),
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    ts = str(int(time.time()))
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "X-MRDS-Event": event_type,
        "X-MRDS-Timestamp": ts,
    }
    if secret:
        headers["X-MRDS-Signature"] = sign_webhook_payload(secret, ts, body_bytes)

    own_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=False)
    last_code: int | None = None
    last_error: str | None = None
    try:
        for attempt in range(1, max(1, max_retries) + 1):
            try:
                resp = http.post(url, content=body_bytes, headers=headers)
                last_code = resp.status_code
                if 300 <= resp.status_code < 400:
                    return False, resp.status_code, attempt, "Refused redirect from webhook target"
                if 200 <= resp.status_code < 300:
                    return True, resp.status_code, attempt, None
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    return False, resp.status_code, attempt, last_error
            except httpx.HTTPError as exc:
                last_error = str(exc)
            if attempt < max_retries:
                time.sleep(min(2.0 * attempt, 5.0))
        return False, last_code, max(1, max_retries), last_error
    finally:
        if own_client:
            http.close()
