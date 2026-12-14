"""Analytics and reports HTTP router."""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.analytics.schemas import RoomAnalyticsSummary
from app.modules.analytics.service import AnalyticsService
from app.modules.users.models import User
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/rooms/{room_id}/summary", response_model=RoomAnalyticsSummary)
def get_room_analytics_summary(
    room_id: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return AnalyticsService(db).get_room_analytics(
        room_id, current_user.id, date_from=date_from, date_to=date_to
    )


@router.get("/rooms/{room_id}/weekly", response_model=RoomAnalyticsSummary)
def get_room_weekly_report(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return AnalyticsService(db).get_weekly_report(room_id, current_user.id)


@router.get("/rooms/{room_id}/export/csv")
def export_room_csv(
    room_id: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    csv_data = AnalyticsService(db).export_csv(
        room_id, current_user.id, date_from=date_from, date_to=date_to
    )
    return Response(
        content=csv_data,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="room_{room_id}_expenses.csv"'
        },
    )


@router.get("/rooms/{room_id}/export/pdf")
def export_room_pdf(
    room_id: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    pdf_bytes = AnalyticsService(db).export_pdf(
        room_id, current_user.id, date_from=date_from, date_to=date_to
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="room_{room_id}_report.pdf"'
        },
    )
