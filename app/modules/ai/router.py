"""AI HTTP router (thin controller delegating to AiService and ReceiptService)."""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.orm import Session

from app.core.middleware import ai_rate_limit
from app.db.session import get_db
from app.modules.ai.schemas import AiChatRequest, AiChatResponse, AiDailySummary
from app.modules.ai.service import AiService
from app.modules.receipts.schemas import ReceiptAnalysis
from app.modules.receipts.service import ReceiptService
from app.modules.users.models import User
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post(
    "/receipt/analyze",
    response_model=ReceiptAnalysis,
    dependencies=[Depends(ai_rate_limit)],
)
async def analyze_receipt(
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
    room_id: Optional[int] = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ReceiptAnalysis:
    """Extract expense fields from receipt text, a photo, or a PDF."""
    return await ReceiptService.analyze_upload(
        file=file,
        supplied_text=text,
        room_id=room_id,
        db=db,
        user_id=current_user.id,
    )


@router.post(
    "/chat",
    response_model=AiChatResponse,
    dependencies=[Depends(ai_rate_limit)],
)
def ai_chat(
    request: AiChatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AiChatResponse:
    """Chat about a room's expenses and optionally prepare/confirm actions."""
    return AiService(db).chat(request, current_user)


@router.get(
    "/rooms/{room_id}/daily-summary",
    response_model=AiDailySummary,
    dependencies=[Depends(ai_rate_limit)],
)
def daily_summary(
    room_id: int,
    summary_date: date | None = None,
    language: str = "en",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AiDailySummary:
    """Generate a short, multilingual AI summary for today's room spending."""
    return AiService(db).daily_summary(
        room_id=room_id,
        summary_date=summary_date,
        language=language,
        current_user=current_user,
    )
