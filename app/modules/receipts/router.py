"""Receipts HTTP router."""

from typing import Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.orm import Session

from app.core.middleware import ai_rate_limit
from app.db.session import get_db
from app.modules.receipts.schemas import ReceiptAnalysis
from app.modules.receipts.service import ReceiptService
from app.modules.users.models import User
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/receipts", tags=["receipts"])


@router.post(
    "/analyze",
    response_model=ReceiptAnalysis,
    dependencies=[Depends(ai_rate_limit)],
)
async def analyze_receipt_endpoint(
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
    room_id: Optional[int] = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ReceiptAnalysis:
    """Extract expense fields from receipt text, an image, or a PDF."""
    return await ReceiptService.analyze_upload(
        file=file,
        supplied_text=text,
        room_id=room_id,
        db=db,
        user_id=current_user.id,
    )
