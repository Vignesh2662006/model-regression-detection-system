"""Tests for security primitives, encryption, JWT, API keys, redaction, and input validators."""
import pytest
from cryptography.fernet import Fernet

from app.core.security import (
    AuthenticationError,
    EncryptionError,
    create_access_token,
    decode_access_token,
    decrypt_secret,
    encrypt_secret,
    generate_api_key,
    hash_password,
    redact_text,
    sign_webhook_payload,
    verify_api_key_hash,
    verify_password,
    verify_webhook_signature,
)
from app.core.validators import (
    ValidationFailure,
    validate_container_env,
    validate_digest,
    validate_endpoint_path,
    validate_image_repository,
    validate_image_tag,
    validate_webhook_url,
)


def test_password_hashing_handles_long_passwords():
    pw = "x" * 200
    hashed = hash_password(pw)
    assert hashed != pw
    assert verify_password(pw, hashed)
    assert not verify_password("wrong", hashed)


def test_jwt_roundtrip_and_tamper_detection():
    secret = "test-secret-key-at-least-32-characters-long"
    tok = create_access_token("cust-123", email="a@b.com", secret_key=secret, expires_minutes=5)
    claims = decode_access_token(tok, secret_key=secret)
    assert claims["sub"] == "cust-123" and claims["email"] == "a@b.com"

    with pytest.raises(AuthenticationError):
        decode_access_token(tok + "tampered", secret_key=secret)
    with pytest.raises(AuthenticationError):
        decode_access_token(tok, secret_key="different-secret")
    expired = create_access_token("cust-123", secret_key=secret, expires_minutes=-1)
    with pytest.raises(AuthenticationError, match="expired"):
        decode_access_token(expired, secret_key=secret)


def test_api_key_generation_and_verification():
    raw, prefix, digest = generate_api_key()
    assert raw.startswith("mrds_") and raw.startswith(prefix)
    assert verify_api_key_hash(raw, digest)
    assert not verify_api_key_hash(raw + "x", digest)


def test_fernet_secret_encryption():
    key = Fernet.generate_key().decode()
    ct = encrypt_secret("ghp_supersecret", encryption_key=key)
    assert "ghp_supersecret" not in ct
    assert decrypt_secret(ct, encryption_key=key) == "ghp_supersecret"
    with pytest.raises(EncryptionError):
        decrypt_secret(ct, encryption_key=Fernet.generate_key().decode())


def test_webhook_hmac_signing():
    body = b'{"ok":true}'
    sig = sign_webhook_payload("whsec", "1700000000", body)
    assert sig.startswith("sha256=")
    assert verify_webhook_signature("whsec", "1700000000", body, sig)
    assert not verify_webhook_signature("wrong", "1700000000", body, sig)


def test_redact_text_scrubs_secrets():
    raw = "booting\nAPI_KEY=secret123\nAuthorization: Bearer abc\nready"
    out = redact_text(raw)
    assert "secret123" not in out and "Bearer abc" not in out
    assert "booting" in out and "ready" in out


def test_validators():
    d = "sha256:" + "a" * 64
    assert validate_digest(d) == d
    with pytest.raises(ValidationFailure):
        validate_digest("sha256:short")

    assert validate_image_repository("ghcr.io/org/my-app") == "ghcr.io/org/my-app"
    with pytest.raises(ValidationFailure):
        validate_image_repository("--privileged")
    with pytest.raises(ValidationFailure):
        validate_image_repository("repo; rm -rf /")

    assert validate_image_tag("v1.2.3-rc1") == "v1.2.3-rc1"
    with pytest.raises(ValidationFailure):
        validate_image_tag("-bad")

    assert validate_endpoint_path("/api/v2/predict") == "/api/v2/predict"
    with pytest.raises(ValidationFailure):
        validate_endpoint_path("/../etc/passwd")

    with pytest.raises(ValidationFailure):
        validate_webhook_url("http://169.254.169.254/latest/meta-data", allow_http_local=True)
    with pytest.raises(ValidationFailure):
        validate_webhook_url("http://example.com/hook", allow_http_local=False)
    with pytest.raises(ValidationFailure):
        validate_webhook_url("https://10.0.0.5/hook", allow_http_local=False)

    assert validate_container_env({"MODEL_NAME": "x"}) == {"MODEL_NAME": "x"}
    with pytest.raises(ValidationFailure):
        validate_container_env({"LD_PRELOAD": "/evil.so"})
