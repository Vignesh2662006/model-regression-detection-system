"""Slack integration configuration, status, and notification history endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_customer
from app.api.schemas import NotificationResponse, SlackConfigUpdate
from app.core.security import encrypt_secret
from app.core.validators import ValidationFailure, validate_webhook_url
from app.db.models import Customer, Notification, Project
from app.db.session import get_db

router = APIRouter(tags=["notifications"])


@router.put("/projects/{project_id}/slack", status_code=status.HTTP_200_OK)
def update_slack_config(
    project_id: str,
    payload: SlackConfigUpdate,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> dict:
    proj = db.query(Project).filter_by(id=project_id, customer_id=customer.id).first()
    if not proj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    if payload.slack_webhook_url is not None:
        if payload.slack_webhook_url:
            try:
                clean_url = validate_webhook_url(payload.slack_webhook_url, allow_http_local=False)
            except ValidationFailure as exc:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
            proj.slack_webhook_url_encrypted = encrypt_secret(clean_url)
        else:
            proj.slack_webhook_url_encrypted = None

    proj.slack_enabled = payload.slack_enabled
    if payload.slack_channel_label is not None:
        proj.slack_channel_label = payload.slack_channel_label.strip() or None
    db.commit()
    return {
        "project_id": proj.id,
        "slack_enabled": proj.slack_enabled,
        "slack_configured": bool(proj.slack_webhook_url_encrypted),
        "slack_channel_label": proj.slack_channel_label,
    }


@router.get("/projects/{project_id}/notifications", response_model=list[NotificationResponse])
def list_notifications(
    project_id: str,
    customer: Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
) -> list[NotificationResponse]:
    proj = db.query(Project).filter_by(id=project_id, customer_id=customer.id).first()
    if not proj:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    rows = (
        db.query(Notification)
        .filter_by(project_id=proj.id, customer_id=customer.id)
        .order_by(Notification.created_at.desc())
        .limit(100)
        .all()
    )
    return [NotificationResponse.model_validate(r) for r in rows]
