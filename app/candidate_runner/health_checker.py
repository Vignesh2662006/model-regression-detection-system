import time
from typing import Callable, Optional

import httpx


class HealthCheckError(RuntimeError):
    pass


def wait_until_healthy(
    base_url: str,
    timeout: float = 30.0,
    interval: float = 0.5,
    client: Optional[httpx.Client] = None,
    is_alive: Optional[Callable[[], bool]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    health_path: str = "/health",
) -> None:
    """Poll GET <health_path> until {"status": "healthy"}. Fails fast if the container died."""
    own_client = client is None
    client = client or httpx.Client(timeout=2.0)
    path = "/" + health_path.lstrip("/")
    deadline = clock() + timeout
    last_error = "no attempt made"
    try:
        while clock() < deadline:
            if is_alive is not None and not is_alive():
                raise HealthCheckError("Container exited before becoming healthy")
            try:
                resp = client.get(f"{base_url.rstrip('/')}{path}")
                if resp.status_code == 200 and resp.json().get("status") == "healthy":
                    return
                last_error = f"unexpected response {resp.status_code}: {resp.text[:100]}"
            except (httpx.HTTPError, ValueError) as exc:
                last_error = repr(exc)
            sleep(interval)
        raise HealthCheckError(f"Not healthy after {timeout}s (last error: {last_error})")
    finally:
        if own_client:
            client.close()
