"""Golden dataset and test-case management endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer
from app.api.schemas import (
    DatasetCaseIn,
    DatasetCaseResponse,
    DatasetCreate,
    DatasetDetailResponse,
    DatasetResponse,
)
from app.core.config import get_settings
from app.db.models import Customer, Dataset, DatasetCase, Project
from app.db.session import get_db

router = APIRouter(tags=["datasets"])


def _ds_response(db: Session, ds: Dataset) -> DatasetResponse:
    return DatasetResponse(
        id=ds.id,
        project_id=ds.project_id,
        name=ds.name,
        version=ds.version,
        description=ds.description,
        case_count=db.query(DatasetCase).filter_by(dataset_id=ds.id).count(),
        created_at=ds.created_at,
        updated_at=ds.updated_at,
    )


@router.post("/projects/{project_id}/datasets", response_model=DatasetDetailResponse, status_code=status.HTTP_201_CREATED)
def create_dataset(
    project_id: str,
    payload: DatasetCreate,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> DatasetDetailResponse:
    proj = db.query(Project).filter_by(id=project_id, customer_id=customer.id).first()
    if not proj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if len(payload.cases) > get_settings().max_dataset_cases_per_upload:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Maximum {get_settings().max_dataset_cases_per_upload} cases per upload",
        )
    if db.query(Dataset).filter_by(project_id=proj.id, name=payload.name.strip(), version=payload.version.strip()).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Dataset name+version already exists")

    seen_ids: set[str] = set()
    for c in payload.cases:
        if c.test_id in seen_ids:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Duplicate test_id: {c.test_id}")
        seen_ids.add(c.test_id)

    ds = Dataset(
        customer_id=customer.id,
        project_id=proj.id,
        name=payload.name.strip(),
        version=payload.version.strip(),
        description=payload.description,
    )
    db.add(ds)
    db.flush()
    for c in payload.cases:
        db.add(DatasetCase(dataset_id=ds.id, **c.model_dump()))
    db.commit()
    db.refresh(ds)
    return DatasetDetailResponse(
        **_ds_response(db, ds).model_dump(),
        cases=[DatasetCaseResponse.model_validate(c) for c in ds.cases],
    )


@router.get("/projects/{project_id}/datasets", response_model=list[DatasetResponse])
def list_datasets(
    project_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[DatasetResponse]:
    proj = db.query(Project).filter_by(id=project_id, customer_id=customer.id).first()
    if not proj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    rows = db.query(Dataset).filter_by(project_id=proj.id, customer_id=customer.id).order_by(Dataset.created_at.desc()).all()
    return [_ds_response(db, d) for d in rows]


@router.get("/datasets/{dataset_id}", response_model=DatasetDetailResponse)
def get_dataset(
    dataset_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> DatasetDetailResponse:
    ds = db.query(Dataset).filter_by(id=dataset_id, customer_id=customer.id).first()
    if not ds:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")
    cases = db.query(DatasetCase).filter_by(dataset_id=ds.id).order_by(DatasetCase.test_id.asc()).all()
    return DatasetDetailResponse(
        **_ds_response(db, ds).model_dump(),
        cases=[DatasetCaseResponse.model_validate(c) for c in cases],
    )


@router.post("/datasets/{dataset_id}/cases", response_model=DatasetCaseResponse, status_code=status.HTTP_201_CREATED)
def add_case(
    dataset_id: str,
    payload: DatasetCaseIn,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> DatasetCaseResponse:
    ds = db.query(Dataset).filter_by(id=dataset_id, customer_id=customer.id).first()
    if not ds:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")
    if db.query(DatasetCase).filter_by(dataset_id=ds.id, test_id=payload.test_id).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"test_id {payload.test_id!r} already exists")
    case = DatasetCase(dataset_id=ds.id, **payload.model_dump())
    db.add(case)
    db.commit()
    db.refresh(case)
    return DatasetCaseResponse.model_validate(case)


@router.delete("/datasets/{dataset_id}/cases/{case_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_case(
    dataset_id: str,
    case_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    ds = db.query(Dataset).filter_by(id=dataset_id, customer_id=customer.id).first()
    if not ds:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")
    case = db.query(DatasetCase).filter_by(id=case_id, dataset_id=ds.id).first()
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset case not found")
    db.delete(case)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/datasets/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_dataset(
    dataset_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    ds = db.query(Dataset).filter_by(id=dataset_id, customer_id=customer.id).first()
    if not ds:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dataset not found")
    db.delete(ds)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
