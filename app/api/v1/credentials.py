"""Encrypted external Docker registry credential management (secrets are write-only)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer
from app.api.schemas import RegistryCredentialCreate, RegistryCredentialResponse
from app.core.security import encrypt_secret
from app.db.models import Customer, RegistryCredential
from app.db.session import get_db

router = APIRouter(prefix="/registry-credentials", tags=["registry-credentials"])


@router.post("", response_model=RegistryCredentialResponse, status_code=status.HTTP_201_CREATED)
def create_credential(
    payload: RegistryCredentialCreate,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> RegistryCredentialResponse:
    cred = RegistryCredential(
        customer_id=customer.id,
        name=payload.name.strip(),
        registry_type=payload.registry_type,
        registry_host=payload.registry_host.strip().lower(),
        username=payload.username.strip(),
        secret_encrypted=encrypt_secret(payload.secret),
    )
    db.add(cred)
    db.commit()
    db.refresh(cred)
    return RegistryCredentialResponse.model_validate(cred)


@router.get("", response_model=list[RegistryCredentialResponse])
def list_credentials(
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[RegistryCredentialResponse]:
    rows = (
        db.query(RegistryCredential)
        .filter_by(customer_id=customer.id)
        .order_by(RegistryCredential.created_at.desc())
        .all()
    )
    return [RegistryCredentialResponse.model_validate(r) for r in rows]


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_credential(
    credential_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    cred = db.query(RegistryCredential).filter_by(id=credential_id, customer_id=customer.id).first()
    if not cred:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Credential not found")
    db.delete(cred)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
