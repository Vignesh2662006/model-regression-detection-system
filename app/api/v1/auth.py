"""Authentication and CI/CD API key endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer
from app.api.schemas import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyResponse,
    AuthTokenResponse,
    CustomerResponse,
    LoginRequest,
    RegisterRequest,
)
from app.db.models import ApiKey, Customer
from app.db.session import get_db
from app.services.auth_service import (
    AuthConflictError,
    InvalidCredentialsError,
    authenticate_customer,
    create_customer_api_key,
    register_customer,
    rotate_customer_api_key,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=AuthTokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> AuthTokenResponse:
    try:
        customer, token = register_customer(
            db,
            name=payload.name,
            email=payload.email,
            password=payload.password,
            organization=payload.organization,
        )
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return AuthTokenResponse(access_token=token, customer=CustomerResponse.model_validate(customer))


@router.post("/login", response_model=AuthTokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> AuthTokenResponse:
    try:
        customer, token = authenticate_customer(db, email=payload.email, password=payload.password)
    except InvalidCredentialsError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    return AuthTokenResponse(access_token=token, customer=CustomerResponse.model_validate(customer))


@router.get("/me", response_model=CustomerResponse)
def me(customer: Customer = Depends(get_current_customer)) -> CustomerResponse:
    return CustomerResponse.model_validate(customer)


@router.post("/api-keys", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
def create_key(
    payload: ApiKeyCreateRequest,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ApiKeyCreatedResponse:
    record, plaintext = create_customer_api_key(db, customer_id=customer.id, name=payload.name)
    data = ApiKeyResponse.model_validate(record).model_dump()
    return ApiKeyCreatedResponse(**data, api_key=plaintext)


@router.get("/api-keys", response_model=list[ApiKeyResponse])
def list_keys(
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[ApiKeyResponse]:
    rows = db.query(ApiKey).filter_by(customer_id=customer.id).order_by(ApiKey.created_at.desc()).all()
    return [ApiKeyResponse.model_validate(r) for r in rows]


@router.post("/api-keys/{key_id}/rotate", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
def rotate_key(
    key_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ApiKeyCreatedResponse:
    rotated = rotate_customer_api_key(db, customer_id=customer.id, key_id=key_id)
    if rotated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    record, plaintext = rotated
    data = ApiKeyResponse.model_validate(record).model_dump()
    return ApiKeyCreatedResponse(**data, api_key=plaintext)


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def revoke_key(
    key_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    record = db.query(ApiKey).filter_by(id=key_id, customer_id=customer.id).first()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    record.is_active = False
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
