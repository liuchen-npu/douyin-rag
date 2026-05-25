from __future__ import annotations

"""Runtime metrics endpoint for frontend dashboards."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas import MetricsOverviewResponse
from app.services.knowledge_service import knowledge_service
from app.services.metrics_service import metrics_service
from app.services.worker import worker_manager

router = APIRouter()


@router.get("/overview", response_model=MetricsOverviewResponse)
def get_metrics_overview(db: Session = Depends(get_db)) -> MetricsOverviewResponse:
    knowledge_snapshot = knowledge_service.stats(db)
    queue_snapshot = worker_manager.get_runtime_snapshot()
    payload = metrics_service.build_overview(
        queue_snapshot=queue_snapshot,
        knowledge_snapshot=knowledge_snapshot,
    )
    return MetricsOverviewResponse(**payload)

