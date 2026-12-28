"""Authentication, tenant isolation, and correlation ID dependencies.

Separates human dashboard authentication (Authorization: Bearer <JWT>) from
machine-to-machine CI/CD authentication (X-API-Key: mrds_live_...).
"""
from __future__ import annotations

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.core.logging import customer_id_ctx
from app.core.security import AuthenticationError, decode_access_token
from app.db.models import Customer
from app.db.session import get_db
from app.services.auth_service import resolve_customer_by_api_key


def get_current_customer(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> Customer:
    """Authenticate caller via Bearer JWT (human) or X-API-Key (machine-to-machine)."""
    customer: Customer | None = None

    if x_api_key:
        if not x_api_key.strip().startswith("mrds_"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid API key format; expected mrds_live_... key in X-API-Key header",
            )
        customer = resolve_customer_by_api_key(db, x_api_key)
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or revoked API key",
            )
    elif authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if token.startswith("mrds_"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Pass MRDS API keys in the X-API-Key header, not Authorization: Bearer",
            )
        try:
            payload = decode_access_token(token)
        except AuthenticationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc
        customer = db.query(Customer).filter_by(id=payload["sub"], is_active=True).first()
        if not customer:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authenticated customer account not found or inactive",
            )
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication credentials (provide Bearer JWT or X-API-Key)",
        )

    customer_id_ctx.set(customer.id)
    return customer
