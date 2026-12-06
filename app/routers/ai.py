from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.expense import Expense
from app.models.membership import MembershipStatus, RoomMembership
from app.models.user import User
from app.routers.deps import get_current_user
from app.schemas.ai import AiDailySummary, ReceiptAnalysis
from app.services.gemini_ai import gemini_json
from app.services.receipt_ai import analyze_receipt_content

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/receipt/analyze", response_model=ReceiptAnalysis)
async def analyze_receipt(
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
    current_user: User = Depends(get_current_user),
) -> ReceiptAnalysis:
    """Extract expense fields from receipt text, a photo, or a PDF.

    The endpoint is authenticated so uploaded receipts are not publicly
    accessible. Local extraction works without an AI key; Ollama is used when
    configured and reachable.
    """

    del current_user  # Authentication is intentionally required, not user-specific.
    if file is None and not (text or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Send a receipt file or receipt text.",
        )

    file_bytes = b""
    filename = file.filename if file else None
    content_type = file.content_type if file else None
    if file is not None:
        file_bytes = await file.read()
        max_bytes = max(1, settings.AI_MAX_UPLOAD_MB) * 1024 * 1024
        if len(file_bytes) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Receipt files must be smaller than {settings.AI_MAX_UPLOAD_MB} MB.",
            )

    return await run_in_threadpool(
        analyze_receipt_content,
        file_bytes=file_bytes,
        filename=filename,
        content_type=content_type,
        supplied_text=text,
    )


@router.get("/rooms/{room_id}/daily-summary", response_model=AiDailySummary)
def daily_summary(
    room_id: int,
    summary_date: date | None = None,
    language: str = "en",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AiDailySummary:
    """Generate a short, multilingual AI summary for today's room spending."""

    membership = (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == current_user.id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not an active member of this room",
        )

    target_date = summary_date or datetime.now(timezone.utc).date()
    expenses = (
        db.query(Expense)
        .filter(Expense.room_id == room_id, Expense.expense_date == target_date)
        .order_by(Expense.amount.desc())
        .all()
    )
    by_category: dict[str, float] = {}
    total = 0.0
    for expense in expenses:
        total += float(expense.amount)
        by_category[expense.category] = by_category.get(expense.category, 0.0) + float(expense.amount)

    language = (language or "en").strip().lower()[:12]
    local_summary = _local_daily_summary(expenses, total, language)
    ai_result = None
    if expenses and settings.GEMINI_API_KEY and settings.AI_PROVIDER.strip().lower() not in {"rules", "off", "disabled", "ollama"}:
        data = "\n".join(
            f"- {expense.title}: {expense.amount:.2f} ({expense.category})"
            for expense in expenses
        )
        ai_result = gemini_json(
            "Create a concise daily shared-expense summary. Return ONLY JSON with "
            "keys summary, highlights, suggestions. Write all text in the requested "
            f"language code '{language}'. Be practical, non-judgmental, and do not "
            "invent facts.\n\n"
            f"Date: {target_date.isoformat()}\nTotal: {total:.2f}\nExpenses:\n{data}"
        )

    summary = (ai_result or {}).get("summary") if ai_result else None
    highlights = (ai_result or {}).get("highlights") if ai_result else None
    suggestions = (ai_result or {}).get("suggestions") if ai_result else None
    return AiDailySummary(
        room_id=room_id,
        summary_date=target_date,
        language=language,
        total_amount=round(total, 2),
        expense_count=len(expenses),
        by_category={key: round(value, 2) for key, value in by_category.items()},
        summary=str(summary).strip() if summary else local_summary,
        highlights=_clean_list(highlights),
        suggestions=_clean_list(suggestions),
        provider="gemini" if summary else "rules",
        warning=None if summary else "Gemini is not configured; showing a local summary.",
    )


def _clean_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip()[:240] for item in value if str(item).strip()][:6]


def _local_daily_summary(expenses: list[Expense], total: float, language: str) -> str:
    if not expenses:
        return "आज कोई खर्च दर्ज नहीं हुआ।" if language.startswith("hi") else "No expenses were recorded today."
    biggest = max(expenses, key=lambda expense: expense.amount)
    if language.startswith("hi"):
        return f"आज {len(expenses)} खर्च दर्ज हुए, कुल ₹{total:.0f}। सबसे बड़ा खर्च {biggest.title} का ₹{biggest.amount:.0f} था।"
    return f"You recorded {len(expenses)} expenses today, totalling ₹{total:.0f}. The largest was {biggest.title} at ₹{biggest.amount:.0f}."