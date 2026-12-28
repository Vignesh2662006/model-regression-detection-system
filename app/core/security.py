"""Security primitives: bcrypt password hashing, HS256 JWT, API keys, Fernet encryption, HMAC webhooks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

import bcrypt
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings


class AuthenticationError(ValueError):
    """Raised when credentials, JWT tokens, or API keys are invalid or expired."""


class EncryptionError(RuntimeError):
    """Raised when secret encryption or decryption fails."""


# --- Password hashing (bcrypt with SHA-256 pre-hash to safely handle >72-byte passwords) ---

def _prehash(password: str) -> bytes:
    return hashlib.sha256(password.encode("utf-8")).digest()


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(base64.b64encode(_prehash(password)), salt).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(
            base64.b64encode(_prehash(password)),
            password_hash.encode("ascii"),
        )
    except (ValueError, TypeError):
        return False


# --- RFC 7519 HS256 JWT (stdlib only, timing-safe comparison) ---

def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def create_access_token(
    subject: str,
    *,
    email: str | None = None,
    extra_claims: dict[str, Any] | None = None,
    expires_minutes: int | None = None,
    secret_key: str | None = None,
) -> str:
    settings = get_settings()
    secret = (secret_key or settings.jwt_secret_key).encode("utf-8")
    now = int(time.time())
    exp = now + int((expires_minutes if expires_minutes is not None else settings.jwt_expire_minutes) * 60)

    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict[str, Any] = {
        "sub": subject,
        "iat": now,
        "exp": exp,
        "typ": "access",
    }
    if email:
        payload["email"] = email
    if extra_claims:
        payload.update(extra_claims)

    segments = [
        _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")),
        _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")),
    ]
    signing_input = ".".join(segments).encode("ascii")
    sig = hmac.new(secret, signing_input, hashlib.sha256).digest()
    segments.append(_b64url_encode(sig))
    return ".".join(segments)


def decode_access_token(token: str, *, secret_key: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    secret = (secret_key or settings.jwt_secret_key).encode("utf-8")
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthenticationError("Malformed token")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        if header.get("alg") != "HS256":
            raise AuthenticationError("Unsupported token algorithm")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(secret, signing_input, hashlib.sha256).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise AuthenticationError("Invalid token signature")
        payload = json.loads(_b64url_decode(payload_b64))
    except AuthenticationError:
        raise
    except (ValueError, TypeError, UnicodeDecodeError) as exc:
        raise AuthenticationError("Invalid token payload") from exc

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or time.time() >= exp:
        raise AuthenticationError("Token has expired")
    if not payload.get("sub"):
        raise AuthenticationError("Token missing subject")
    return payload


# --- Customer CI/CD API Keys ---

API_KEY_PREFIX = "mrds_live_"
LEGACY_API_KEY_PREFIX = "mrds_"


def generate_api_key() -> tuple[str, str, str]:
    """Return (plaintext_key, key_prefix, sha256_hex_hash). Plaintext is shown once."""
    token = secrets.token_urlsafe(32)
    full_key = f"{API_KEY_PREFIX}{token}"
    prefix = full_key[:16]
    return full_key, prefix, hash_api_key(full_key)


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def verify_api_key_hash(api_key: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(api_key), expected_hash)


# --- Fernet symmetric encryption for registry & webhook secrets ---

def _get_fernet(encryption_key: str | None = None) -> Fernet:
    settings = get_settings()
    raw_key = encryption_key if encryption_key is not None else settings.encryption_key
    if raw_key:
        try:
            return Fernet(raw_key.encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise EncryptionError("Invalid Fernet ENCRYPTION_KEY configured") from exc

    if settings.is_production():
        raise EncryptionError("ENCRYPTION_KEY must be set in production")

    # Deterministic dev-only key derived from jwt_secret_key so restarts preserve dev data
    derived = base64.urlsafe_b64encode(hashlib.sha256(settings.jwt_secret_key.encode("utf-8")).digest())
    return Fernet(derived)


def encrypt_secret(plaintext: str, *, encryption_key: str | None = None) -> str:
    if not plaintext:
        raise EncryptionError("Refusing to encrypt empty secret")
    return _get_fernet(encryption_key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str, *, encryption_key: str | None = None) -> str:
    try:
        return _get_fernet(encryption_key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise EncryptionError("Failed to decrypt secret") from exc


# --- Webhook HMAC-SHA256 signing ---

def sign_webhook_payload(secret: str, timestamp: str, body: bytes) -> str:
    signed = timestamp.encode("ascii") + b"." + body
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(secret: str, timestamp: str, body: bytes, signature: str) -> bool:
    expected = sign_webhook_payload(secret, timestamp, body)
    return hmac.compare_digest(expected, signature)


# --- Secret scrubbing for logs and notifications ---

_SENSITIVE_MARKERS = ("token", "secret", "password", "api_key", "apikey", "authorization", "bearer")


def redact_text(text: str, max_length: int = 4000) -> str:
    """Truncate and scrub obvious credential patterns from container logs / error strings."""
    if not text:
        return ""
    cleaned_lines: list[str] = []
    for line in text.splitlines():
        lower = line.lower()
        if any(f"{m}=" in lower or f"{m}:" in lower for m in _SENSITIVE_MARKERS):
            # Keep the key label if recognizable, mask the remainder
            cleaned_lines.append("[REDACTED LINE CONTAINING POTENTIAL SECRET]")
        else:
            cleaned_lines.append(line)
    out = "\n".join(cleaned_lines)
    if len(out) > max_length:
        out = out[-max_length:]
    return out
