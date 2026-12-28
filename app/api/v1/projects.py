"""Multi-tenant Projects, Applications, Release Policies, and Baseline management."""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer
from app.api.schemas import (
    ApplicationCreate,
    ApplicationResponse,
    ApplicationUpdate,
    BaselineResponse,
    ProjectCreate,
    ProjectResponse,
    ProjectUpdate,
    ReleasePolicyResponse,
    ReleasePolicyUpsert,
)
from app.core.config import get_settings
from app.core.security import encrypt_secret
from app.core.validators import (
    ValidationFailure,
    validate_digest,
    validate_endpoint_path,
    validate_image_repository,
    validate_image_tag,
    validate_webhook_url,
)
from app.db.models import (
    Application,
    BaselineVersion,
    Customer,
    Dataset,
    Evaluation,
    Project,
    RegistryCredential,
    ReleasePolicy,
)
from app.db.session import get_db

router = APIRouter(prefix="/projects", tags=["projects"])


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "project"


def _project_response(db: Session, proj: Project) -> ProjectResponse:
    return ProjectResponse(
        id=proj.id,
        customer_id=proj.customer_id,
        name=proj.name,
        slug=proj.slug,
        description=proj.description,
        slack_enabled=proj.slack_enabled,
        slack_channel_label=proj.slack_channel_label,
        slack_configured=bool(proj.slack_webhook_url_encrypted),
        callback_webhook_url=proj.callback_webhook_url,
        webhook_secret_configured=bool(proj.callback_webhook_secret_encrypted),
        application_count=db.query(Application).filter_by(project_id=proj.id).count(),
        dataset_count=db.query(Dataset).filter_by(project_id=proj.id).count(),
        evaluation_count=db.query(Evaluation).filter_by(project_id=proj.id).count(),
        created_at=proj.created_at,
        updated_at=proj.updated_at,
    )


def _require_project(db: Session, project_id: str, customer: Customer) -> Project:
    proj = db.query(Project).filter_by(id=project_id, customer_id=customer.id).first()
    if not proj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return proj


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreate,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ProjectResponse:
    slug = _slugify(payload.slug or payload.name)
    if db.query(Project).filter_by(customer_id=customer.id, slug=slug).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Project slug {slug!r} already exists")

    webhook_url = None
    if payload.callback_webhook_url:
        try:
            webhook_url = validate_webhook_url(
                payload.callback_webhook_url,
                allow_http_local=not get_settings().is_production(),
            )
        except ValidationFailure as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    proj = Project(
        customer_id=customer.id,
        name=payload.name.strip(),
        slug=slug,
        description=payload.description,
        callback_webhook_url=webhook_url,
        callback_webhook_secret_encrypted=(
            encrypt_secret(payload.callback_webhook_secret) if payload.callback_webhook_secret else None
        ),
    )
    db.add(proj)
    db.flush()

    # Provision sensible default release policy for every new project
    db.add(ReleasePolicy(customer_id=customer.id, project_id=proj.id, name="default", is_default=True))
    db.commit()
    db.refresh(proj)
    return _project_response(db, proj)


@router.get("", response_model=list[ProjectResponse])
def list_projects(
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[ProjectResponse]:
    rows = db.query(Project).filter_by(customer_id=customer.id).order_by(Project.created_at.desc()).all()
    return [_project_response(db, p) for p in rows]


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ProjectResponse:
    return _project_response(db, _require_project(db, project_id, customer))


@router.patch("/{project_id}", response_model=ProjectResponse)
def update_project(
    project_id: str,
    payload: ProjectUpdate,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ProjectResponse:
    proj = _require_project(db, project_id, customer)
    if payload.name is not None:
        proj.name = payload.name.strip()
    if payload.description is not None:
        proj.description = payload.description
    if payload.callback_webhook_url is not None:
        try:
            proj.callback_webhook_url = (
                validate_webhook_url(
                    payload.callback_webhook_url,
                    allow_http_local=not get_settings().is_production(),
                )
                if payload.callback_webhook_url
                else None
            )
        except ValidationFailure as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    if payload.callback_webhook_secret is not None:
        proj.callback_webhook_secret_encrypted = (
            encrypt_secret(payload.callback_webhook_secret) if payload.callback_webhook_secret else None
        )
    db.commit()
    db.refresh(proj)
    return _project_response(db, proj)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_project(
    project_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    proj = _require_project(db, project_id, customer)
    db.delete(proj)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Applications ---

def _validate_app_fields(
    *,
    db: Session,
    customer: Customer,
    project_id: str,
    image_repository: str | None = None,
    image_tag: str | None = None,
    image_digest: str | None = None,
    health_endpoint: str | None = None,
    predict_endpoint: str | None = None,
    model_info_endpoint: str | None = None,
    dataset_id: str | None = None,
    credential_id: str | None = None,
) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    try:
        if image_repository is not None:
            out["image_repository"] = validate_image_repository(image_repository)
        if image_tag is not None:
            out["image_tag"] = validate_image_tag(image_tag) if image_tag else None
        if image_digest is not None:
            out["image_digest"] = validate_digest(image_digest) if image_digest else None
        if health_endpoint is not None:
            out["health_endpoint"] = validate_endpoint_path(health_endpoint)
        if predict_endpoint is not None:
            out["predict_endpoint"] = validate_endpoint_path(predict_endpoint)
        if model_info_endpoint is not None:
            out["model_info_endpoint"] = validate_endpoint_path(model_info_endpoint)
    except ValidationFailure as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    if dataset_id:
        ds = db.query(Dataset).filter_by(id=dataset_id, customer_id=customer.id, project_id=project_id).first()
        if not ds:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found in this project")
    if credential_id:
        cred = db.query(RegistryCredential).filter_by(id=credential_id, customer_id=customer.id).first()
        if not cred:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Registry credential not found")
    return out


@router.post("/{project_id}/applications", response_model=ApplicationResponse, status_code=status.HTTP_201_CREATED)
def register_application(
    project_id: str,
    payload: ApplicationCreate,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ApplicationResponse:
    proj = _require_project(db, project_id, customer)
    if db.query(Application).filter_by(project_id=proj.id, name=payload.name.strip()).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Application name already exists in project")

    validated = _validate_app_fields(
        db=db,
        customer=customer,
        project_id=proj.id,
        image_repository=payload.image_repository,
        image_tag=payload.image_tag,
        image_digest=payload.image_digest,
        health_endpoint=payload.health_endpoint,
        predict_endpoint=payload.predict_endpoint,
        model_info_endpoint=payload.model_info_endpoint,
        dataset_id=payload.dataset_id,
        credential_id=payload.credential_id,
    )

    # Registration stores metadata only; it NEVER pulls or executes the image.
    app = Application(
        customer_id=customer.id,
        project_id=proj.id,
        name=payload.name.strip(),
        description=payload.description,
        registry_type=payload.registry_type,
        image_repository=validated["image_repository"] or payload.image_repository,
        image_tag=validated.get("image_tag"),
        image_digest=validated.get("image_digest"),
        health_endpoint=validated["health_endpoint"] or "/health",
        predict_endpoint=validated["predict_endpoint"] or "/predict",
        model_info_endpoint=validated["model_info_endpoint"] or "/model-info",
        container_port=payload.container_port,
        request_timeout_seconds=payload.request_timeout_seconds,
        health_timeout_seconds=payload.health_timeout_seconds,
        dataset_id=payload.dataset_id,
        credential_id=payload.credential_id,
        baseline_version=payload.baseline_version,
        registration_status="REGISTERED",
    )
    db.add(app)
    db.commit()
    db.refresh(app)
    return ApplicationResponse.model_validate(app)


@router.get("/{project_id}/applications", response_model=list[ApplicationResponse])
def list_applications(
    project_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[ApplicationResponse]:
    proj = _require_project(db, project_id, customer)
    rows = db.query(Application).filter_by(project_id=proj.id, customer_id=customer.id).order_by(Application.created_at.desc()).all()
    return [ApplicationResponse.model_validate(a) for a in rows]


@router.get("/{project_id}/applications/{application_id}", response_model=ApplicationResponse)
def get_application(
    project_id: str,
    application_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ApplicationResponse:
    _require_project(db, project_id, customer)
    app = db.query(Application).filter_by(id=application_id, project_id=project_id, customer_id=customer.id).first()
    if not app:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")
    return ApplicationResponse.model_validate(app)


@router.patch("/{project_id}/applications/{application_id}", response_model=ApplicationResponse)
def update_application(
    project_id: str,
    application_id: str,
    payload: ApplicationUpdate,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ApplicationResponse:
    _require_project(db, project_id, customer)
    app = db.query(Application).filter_by(id=application_id, project_id=project_id, customer_id=customer.id).first()
    if not app:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")

    validated = _validate_app_fields(
        db=db,
        customer=customer,
        project_id=project_id,
        image_repository=payload.image_repository,
        image_tag=payload.image_tag,
        image_digest=payload.image_digest,
        health_endpoint=payload.health_endpoint,
        predict_endpoint=payload.predict_endpoint,
        model_info_endpoint=payload.model_info_endpoint,
        dataset_id=payload.dataset_id,
        credential_id=payload.credential_id,
    )
    for field, val in validated.items():
        setattr(app, field, val)

    for attr in (
        "name", "description", "registry_type", "container_port",
        "request_timeout_seconds", "health_timeout_seconds", "dataset_id",
        "credential_id", "baseline_version", "registration_status",
    ):
        val = getattr(payload, attr)
        if val is not None:
            setattr(app, attr, val.strip() if isinstance(val, str) and attr == "name" else val)

    db.commit()
    db.refresh(app)
    return ApplicationResponse.model_validate(app)


@router.delete("/{project_id}/applications/{application_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_application(
    project_id: str,
    application_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    _require_project(db, project_id, customer)
    app = db.query(Application).filter_by(id=application_id, project_id=project_id, customer_id=customer.id).first()
    if not app:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")
    db.delete(app)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Release Policy ---

@router.get("/{project_id}/policy", response_model=ReleasePolicyResponse)
def get_project_policy(
    project_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ReleasePolicyResponse:
    _require_project(db, project_id, customer)
    policy = db.query(ReleasePolicy).filter_by(project_id=project_id, customer_id=customer.id, is_default=True).first()
    if not policy:
        policy = ReleasePolicy(customer_id=customer.id, project_id=project_id, name="default", is_default=True)
        db.add(policy)
        db.commit()
        db.refresh(policy)
    return ReleasePolicyResponse.model_validate(policy)


@router.put("/{project_id}/policy", response_model=ReleasePolicyResponse)
def upsert_project_policy(
    project_id: str,
    payload: ReleasePolicyUpsert,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> ReleasePolicyResponse:
    _require_project(db, project_id, customer)
    policy = db.query(ReleasePolicy).filter_by(project_id=project_id, customer_id=customer.id, is_default=True).first()
    if not policy:
        policy = ReleasePolicy(customer_id=customer.id, project_id=project_id, is_default=True)
        db.add(policy)
    for k, v in payload.model_dump().items():
        setattr(policy, k, v)
    db.commit()
    db.refresh(policy)
    return ReleasePolicyResponse.model_validate(policy)


# --- Baselines ---

@router.get("/{project_id}/applications/{application_id}/baselines", response_model=list[BaselineResponse])
def list_baselines(
    project_id: str,
    application_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[BaselineResponse]:
    _require_project(db, project_id, customer)
    app = db.query(Application).filter_by(id=application_id, project_id=project_id, customer_id=customer.id).first()
    if not app:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found")
    rows = (
        db.query(BaselineVersion)
        .filter_by(application_id=app.id, customer_id=customer.id)
        .order_by(BaselineVersion.approved_at.desc())
        .all()
    )
    return [BaselineResponse.model_validate(b) for b in rows]
