"""Customer authentication and CI/CD API key management services."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.security import (
    create_access_token,
    generate_api_key,
    hash_api_key,
    hash_password,
    verify_password,
)
from app.db.models import ApiKey, Customer


class AuthConflictError(ValueError):
    pass


class InvalidCredentialsError(ValueError):
    pass


def register_customer(
    db: Session,
    *,
    name: str,
    email: str,
    password: str,
    organization: str | None = None,
) -> tuple[Customer, str]:
    normalized_email = email.strip().lower()
    if db.query(Customer).filter_by(email=normalized_email).first():
        raise AuthConflictError("An account with this email already exists")
    customer = Customer(
        name=name.strip(),
        email=normalized_email,
        organization=organization.strip() if organization else None,
        password_hash=hash_password(password),
    )
    db.add(customer)
    db.commit()
    db.refresh(customer)
    token = create_access_token(customer.id, email=customer.email)
    return customer, token


def authenticate_customer(db: Session, *, email: str, password: str) -> tuple[Customer, str]:
    normalized_email = email.strip().lower()
    customer = db.query(Customer).filter_by(email=normalized_email, is_active=True).first()
    if not customer or not verify_password(password, customer.password_hash):
        raise InvalidCredentialsError("Invalid email or password")
    token = create_access_token(customer.id, email=customer.email)
    return customer, token


def create_customer_api_key(db: Session, *, customer_id: str, name: str) -> tuple[ApiKey, str]:
    plaintext, prefix, key_hash = generate_api_key()
    key = ApiKey(
        customer_id=customer_id,
        name=name.strip(),
        key_prefix=prefix,
        key_hash=key_hash,
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    return key, plaintext


def rotate_customer_api_key(db: Session, *, customer_id: str, key_id: str) -> tuple[ApiKey, str] | None:
    """Revoke an existing API key and issue a replacement with the same label."""
    old_key = db.query(ApiKey).filter_by(id=key_id, customer_id=customer_id).first()
    if not old_key:
        return None
    old_key.is_active = False
    plaintext, prefix, key_hash = generate_api_key()
    new_key = ApiKey(
        customer_id=customer_id,
        name=old_key.name,
        key_prefix=prefix,
        key_hash=key_hash,
    )
    db.add(new_key)
    db.commit()
    db.refresh(new_key)
    return new_key, plaintext


def resolve_customer_by_api_key(db: Session, api_key: str) -> Customer | None:
    raw = api_key.strip()
    if not raw.startswith("mrds_"):
        return None
    key_hash = hash_api_key(raw)
    record = db.query(ApiKey).filter_by(key_hash=key_hash, is_active=True).first()
    if not record:
        return None
    # Constant-time confirmation of stored SHA-256 hash
    import hmac
    if not hmac.compare_digest(record.key_hash, key_hash):
        return None
    customer = db.query(Customer).filter_by(id=record.customer_id, is_active=True).first()
    if not customer:
        return None
    record.last_used_at = datetime.now(timezone.utc)
    db.commit()
    return customer
