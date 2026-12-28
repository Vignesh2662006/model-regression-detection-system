"""Input validation helpers guarding against CLI flag injection, digest tampering, and SSRF."""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
IMAGE_REPO_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*$")
IMAGE_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
ENDPOINT_PATH_RE = re.compile(r"^/[A-Za-z0-9/_\-\.]*$")
ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")

BLOCKED_ENV_NAMES = frozenset({
    "LD_PRELOAD", "LD_LIBRARY_PATH", "DOCKER_HOST", "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH", "PATH", "HOME", "PYTHONPATH", "PYTHONSTARTUP",
})

METADATA_HOSTS = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.goog",
    "100.100.100.200",
})


class ValidationFailure(ValueError):
    pass


def validate_digest(digest: str) -> str:
    value = digest.strip().lower()
    if not DIGEST_RE.match(value):
        raise ValidationFailure("Invalid image digest; expected format 'sha256:<64 hex chars>'")
    return value


def validate_image_repository(repo: str) -> str:
    value = repo.strip()
    if not value or value.startswith("-") or ".." in value or "@" in value:
        raise ValidationFailure("Invalid image repository name")
    # Allow uppercase in rare cases? Docker repos are lowercase; reject whitespace & shell chars.
    if not IMAGE_REPO_RE.match(value.lower()) or any(c.isspace() for c in value):
        raise ValidationFailure(f"Invalid Docker image repository: {value!r}")
    return value


def validate_image_tag(tag: str) -> str:
    value = tag.strip()
    if not IMAGE_TAG_RE.match(value):
        raise ValidationFailure(f"Invalid Docker image tag: {value!r}")
    return value


def validate_endpoint_path(path: str) -> str:
    value = path.strip()
    if not ENDPOINT_PATH_RE.match(value) or ".." in value or "//" in value:
        raise ValidationFailure(f"Invalid HTTP endpoint path: {value!r}")
    return value


def _check_ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_http_local: bool) -> None:
    if allow_http_local:
        return
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        raise ValidationFailure("Webhook URL cannot target private, loopback, link-local, or reserved IP addresses")


def validate_webhook_url(url: str, *, allow_http_local: bool = False, resolve_dns: bool = False) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("https", "http"):
        raise ValidationFailure("Webhook URL must use https (or http in local dev)")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValidationFailure("Webhook URL must include a hostname")
    if host in METADATA_HOSTS:
        raise ValidationFailure("Webhook URL cannot target cloud metadata services")
    if parsed.username or parsed.password:
        raise ValidationFailure("Webhook URL must not embed credentials")
    if parsed.scheme == "http" and not allow_http_local:
        raise ValidationFailure("Webhook URL must use https")
    if not allow_http_local:
        if host in ("localhost", "localhost.localdomain") or host.endswith(".internal"):
            raise ValidationFailure("Webhook URL cannot target localhost or internal hostnames")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None:
            _check_ip_blocked(ip, allow_http_local=allow_http_local)
        elif resolve_dns:
            import socket
            try:
                infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
            except socket.gaierror as exc:
                raise ValidationFailure(f"Webhook hostname could not be resolved: {host}") from exc
            for _fam, _type, _proto, _canon, sockaddr in infos:
                resolved_ip = ipaddress.ip_address(sockaddr[0])
                _check_ip_blocked(resolved_ip, allow_http_local=False)
    return url.strip()


def validate_container_env(env: dict[str, str] | None) -> dict[str, str]:
    if not env:
        return {}
    clean: dict[str, str] = {}
    for key, val in env.items():
        if not ENV_NAME_RE.match(key):
            raise ValidationFailure(f"Invalid environment variable name: {key!r}")
        if key in BLOCKED_ENV_NAMES:
            raise ValidationFailure(f"Environment variable {key!r} is restricted")
        clean[key] = str(val)
    return clean
