"""Aggregate API v1 router."""
from fastapi import APIRouter

from app.api.v1 import auth, credentials, datasets, evaluations, notifications, projects

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(credentials.router)
api_router.include_router(projects.router)
api_router.include_router(datasets.router)
api_router.include_router(evaluations.router)
api_router.include_router(notifications.router)
