from datetime import date, datetime, timedelta, timezone
import re
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.expense import Expense
from app.models.membership import MembershipStatus, RoomMembership
from app.models.user import User
from app.routers.deps import get_current_user
from app.schemas.ai import (
    AiChatRequest,
    AiChatResponse,
    AiDailySummary,
    AiExpenseDraft,
    ReceiptAnalysis,
)
from app.services.gemini_ai import gemini_json
from app.services.receipt_ai import analyze_receipt_content
from app.schemas.expense import ExpenseCreate
from app.routers.expenses import create_expense

router = APIRouter(prefix="/ai", tags=["ai"])

_CHAT_CATEGORIES = {
    "groceries": "Groceries",
    "vegetables": "Vegetables",
    "food": "Food & Dining",
    "food & dining": "Food & Dining",
    "dining": "Food & Dining",
    "utilities": "Utilities",
    "rent": "Rent",
    "household": "Household",
    "snacks": "Snacks",
    "other": "Other",
}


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


@router.post("/chat", response_model=AiChatResponse)
def ai_chat(
    request: AiChatRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AiChatResponse:
    """Chat about a room's expenses and optionally prepare/confirm an expense.

    The model only proposes an expense on the first message.  The client sends
    ``confirm=true`` with the returned draft before anything is written, which
    prevents an accidental chat message from creating a duplicate expense.
    """

    membership = _active_membership(db, request.room_id, current_user.id)
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not an active member of this room",
        )

    members = (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == request.room_id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .all()
    )
    member_rows = [
        {
            "id": member.user_id,
            "name": member.user.full_name,
            "username": member.user.username,
            "email": member.user.email,
        }
        for member in members
    ]

    if request.confirm:
        if request.draft is None:
            return AiChatResponse(
                reply="Please tell me which expense you want to add.",
                intent="needs_details",
                missing_fields=["expense details"],
            )
        draft = _resolve_draft(request.draft, member_rows, current_user.id)
        missing = _missing_draft_fields(draft)
        if missing:
            return AiChatResponse(
                reply=_missing_reply(missing, request.language),
                intent="needs_details",
                missing_fields=missing,
                draft=draft,
                provider="rules",
            )
        duplicate = _find_duplicate(db, request.room_id, draft)
        if duplicate is not None:
            return AiChatResponse(
                reply=_duplicate_reply(duplicate, request.language),
                intent="duplicate_warning",
                draft=draft,
                duplicate_expense_id=duplicate.id,
                duplicate_message="A similar expense already exists for this room.",
                provider="rules",
            )
        created = create_expense(
            request.room_id,
            ExpenseCreate(
                title=draft.title or "Expense",
                amount=draft.amount or 0,
                category=draft.category or "Other",
                expense_date=draft.expense_date,
                paid_by_id=draft.paid_by_id,
                split_user_ids=draft.split_user_ids or None,
                description=draft.description,
            ),
            db,
            current_user,
        )
        return AiChatResponse(
            reply=f"Added {created.title} for ₹{created.amount:.2f}.",
            intent="create_expense",
            draft=draft,
            provider="rules",
        )

    recent = (
        db.query(Expense)
        .filter(Expense.room_id == request.room_id)
        .order_by(Expense.expense_date.desc(), Expense.created_at.desc())
        .limit(35)
        .all()
    )
    ai_data = _chat_with_gemini(request, member_rows, recent)
    provider = "gemini" if ai_data else "rules"
    if ai_data is None:
        parsed = analyze_receipt_content(supplied_text=request.message)
        ai_data = {
            "reply": "I found the expense details. Please review them and tap Add expense."
            if parsed.title and parsed.amount
            else "Please share the expense name and amount, for example: 'Blinkit ₹450 today'.",
            "intent": "create_expense" if parsed.title and parsed.amount else "needs_details",
            "expense": {
                "title": parsed.title,
                "amount": parsed.amount,
                "category": parsed.category or "Other",
                "expense_date": parsed.expense_date.isoformat() if parsed.expense_date else date.today().isoformat(),
                "description": parsed.description,
            },
        }

    draft = _resolve_draft(
        _draft_from_ai(ai_data), member_rows, current_user.id
    )
    missing = _missing_draft_fields(draft)
    duplicate = _find_duplicate(db, request.room_id, draft) if not missing else None
    if duplicate is not None:
        return AiChatResponse(
            reply=_duplicate_reply(duplicate, request.language),
            intent="duplicate_warning",
            draft=draft,
            duplicate_expense_id=duplicate.id,
            duplicate_message="A similar expense already exists for this room.",
            provider=provider,
        )

    intent = "needs_details" if missing else "create_expense"
    reply = str(ai_data.get("reply") or "").strip()
    if missing:
        reply = reply or _missing_reply(missing, request.language)
    elif not reply or str(ai_data.get("intent", "")).lower() == "needs_details":
        reply = "I found the details. Please review the draft and tap Add expense."
    return AiChatResponse(
        reply=reply,
        intent=intent,
        missing_fields=missing,
        draft=draft,
        provider=provider,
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


def _active_membership(db: Session, room_id: int, user_id: int) -> RoomMembership | None:
    return (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == user_id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )


def _chat_with_gemini(
    request: AiChatRequest,
    members: list[dict[str, Any]],
    recent: list[Expense],
) -> dict[str, Any] | None:
    if not settings.GEMINI_API_KEY or settings.AI_PROVIDER.strip().lower() in {
        "rules", "off", "disabled", "ollama"
    }:
        return None
    history = "\n".join(
        f"{item.role}: {item.content[:600]}" for item in request.history[-10:]
    )
    expense_rows = "\n".join(
        f"- id={item.id}, title={item.title}, amount={item.amount:.2f}, "
        f"category={item.category}, date={item.expense_date.isoformat()}"
        for item in recent
    ) or "(none)"
    member_rows = "\n".join(
        f"- id={item['id']}, name={item['name']}, username={item['username']}"
        for item in members
    )
    prompt = (
        "You are RoomieSplit's multilingual expense chat assistant. Understand the "
        "user's language (Hindi, Hinglish, English and Indian languages) and answer "
        "in that language. Return ONLY JSON with keys reply, intent, expense. intent "
        "must be answer, create_expense, or needs_details. If the user is asking to "
        "add/record/save an expense, extract a short title, numeric amount, one of "
        "Groceries, Vegetables, Food & Dining, Utilities, Rent, Household, Snacks, "
        "Other, ISO expense_date, description, paid_by_name, and split_with_names. "
        "Title must never be the whole user sentence. Missing title or amount must "
        "stay null and intent must be needs_details. Date may default to today only "
        "when the user clearly means today's expense. Payer/split names are optional; "
        "never invent a person. For normal questions, expense may be null. Do not say "
        "that an expense was added because the app will ask for confirmation.\n\n"
        f"Requested language: {request.language}\n"
        f"Conversation:\n{history}\nuser: {request.message}\n\n"
        f"Room members:\n{member_rows}\n\nRecent expenses for duplicate awareness:\n{expense_rows}"
    )
    return gemini_json(prompt)


def _draft_from_ai(data: dict[str, Any]) -> AiExpenseDraft:
    raw = data.get("expense") if isinstance(data.get("expense"), dict) else data
    if not isinstance(raw, dict):
        raw = {}
    amount = raw.get("amount")
    try:
        amount = float(str(amount).replace(",", "")) if amount is not None else None
    except (TypeError, ValueError):
        amount = None
    expense_date = raw.get("expense_date") or raw.get("date")
    try:
        expense_date = date.fromisoformat(str(expense_date)[:10]) if expense_date else None
    except ValueError:
        expense_date = None
    category = str(raw.get("category") or "").strip().lower()
    category = _CHAT_CATEGORIES.get(category, "Other" if category else None)
    split_ids = []
    for value in raw.get("split_user_ids") or raw.get("split_ids") or []:
        try:
            split_ids.append(int(value))
        except (TypeError, ValueError):
            pass
    split_names = raw.get("split_with_names") or raw.get("split_with") or []
    if not isinstance(split_names, list):
        split_names = [split_names]
    return AiExpenseDraft(
        title=_text_value(raw.get("title")),
        amount=amount if amount and amount > 0 else None,
        category=category,
        expense_date=expense_date,
        description=_text_value(raw.get("description")),
        paid_by_id=_int_value(raw.get("paid_by_id")),
        split_user_ids=split_ids[:20],
        paid_by_name=_text_value(raw.get("paid_by_name") or raw.get("paid_by")),
        split_with_names=[str(item).strip() for item in split_names if str(item).strip()][:20],
    )


def _resolve_draft(
    draft: AiExpenseDraft,
    members: list[dict[str, Any]],
    current_user_id: int,
) -> AiExpenseDraft:
    by_name: dict[str, dict[str, Any]] = {}
    for member in members:
        for key in (member["name"], member["username"], member["email"]):
            by_name[str(key).strip().lower()] = member
    payer_id = draft.paid_by_id
    if payer_id not in {member["id"] for member in members}:
        payer_id = None
    if payer_id is None and draft.paid_by_name:
        payer = by_name.get(draft.paid_by_name.strip().lower())
        payer_id = payer["id"] if payer else None
    payer_id = payer_id or current_user_id
    split_ids = [value for value in draft.split_user_ids if value in {m["id"] for m in members}]
    if not split_ids and draft.split_with_names:
        for name in draft.split_with_names:
            member = by_name.get(name.strip().lower())
            if member and member["id"] not in split_ids:
                split_ids.append(member["id"])
    return draft.model_copy(
        update={
            "paid_by_id": payer_id,
            "split_user_ids": split_ids,
            "expense_date": draft.expense_date or date.today(),
        }
    )


def _missing_draft_fields(draft: AiExpenseDraft) -> list[str]:
    missing = []
    if not draft.title or not draft.title.strip():
        missing.append("title")
    if draft.amount is None or draft.amount <= 0:
        missing.append("amount")
    return missing


def _find_duplicate(db: Session, room_id: int, draft: AiExpenseDraft) -> Expense | None:
    if draft.amount is None or draft.expense_date is None:
        return None
    candidates = (
        db.query(Expense)
        .filter(
            Expense.room_id == room_id,
            Expense.amount >= round(draft.amount, 2) - 0.01,
            Expense.amount <= round(draft.amount, 2) + 0.01,
            Expense.expense_date >= draft.expense_date - timedelta(days=1),
            Expense.expense_date <= draft.expense_date + timedelta(days=1),
        )
        .order_by(Expense.created_at.desc())
        .limit(10)
        .all()
    )
    title = _normalise_phrase(draft.title)
    for candidate in candidates:
        candidate_title = _normalise_phrase(candidate.title)
        if not title or not candidate_title or title == candidate_title or title in candidate_title or candidate_title in title:
            return candidate
    return None


def _duplicate_reply(expense: Expense, language: str) -> str:
    if (language or "").lower().startswith(("hi", "hing")):
        return f"ऐसा ही खर्च पहले से मौजूद है: {expense.title} ₹{expense.amount:.2f} ({expense.expense_date.isoformat()}). दोबारा जोड़ने से पहले जाँच लें।"
    return f"A similar expense already exists: {expense.title} ₹{expense.amount:.2f} on {expense.expense_date.isoformat()}. Please check before adding it again."


def _missing_reply(fields: list[str], language: str) -> str:
    labels = ", ".join(fields)
    if (language or "").lower().startswith(("hi", "hing")):
        return f"Expense जोड़ने के लिए {labels} चाहिए। कृपया यह जानकारी भेज दें।"
    return f"I still need {labels} before I can prepare this expense."


def _text_value(value: Any) -> str | None:
    text = str(value or "").strip()
    return text[:500] if text else None


def _int_value(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _normalise_phrase(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


def _local_daily_summary(expenses: list[Expense], total: float, language: str) -> str:
    if not expenses:
        return "आज कोई खर्च दर्ज नहीं हुआ।" if language.startswith("hi") else "No expenses were recorded today."
    biggest = max(expenses, key=lambda expense: expense.amount)
    if language.startswith("hi"):
        return f"आज {len(expenses)} खर्च दर्ज हुए, कुल ₹{total:.0f}। सबसे बड़ा खर्च {biggest.title} का ₹{biggest.amount:.0f} था।"
    return f"You recorded {len(expenses)} expenses today, totalling ₹{total:.0f}. The largest was {biggest.title} at ₹{biggest.amount:.0f}."