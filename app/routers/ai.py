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
from app.routers.expenses import create_expense
from app.schemas.ai import (
    AiChatRequest,
    AiChatResponse,
    AiDailySummary,
    AiExpenseDraft,
    ReceiptAnalysis,
)
from app.schemas.expense import ExpenseCreate
from app.services.calculation import compute_room_balances
from app.services.gemini_ai import gemini_json
from app.services.receipt_ai import analyze_receipt_content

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

_QUESTION_HINTS = re.compile(
    r"\b(who|what|which|when|how\s+much|how\s+many|total|balance|balances|"
    r"owe|owes|settlement|settle|summary|breakdown|category|categories|"
    r"recent|last|list|show|tell|explain|kitna|kitne|kisko|kisne|kya|"
    r"hisab|kharch|kharcha|batao|bata|dikhao|kaun)\b|\?",
    re.IGNORECASE,
)

_ADD_EXPENSE_HINTS = re.compile(
    r"\b(add|record|save|log|create|paid|pay|spent|spend|bought|buy|"
    r"ordered|order|split|kharch\s+kiya|diya|diye|kharida|laya|jodo|jod|likh)\b",
    re.IGNORECASE,
)


@router.post("/receipt/analyze", response_model=ReceiptAnalysis)
async def analyze_receipt(
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
    current_user: User = Depends(get_current_user),
) -> ReceiptAnalysis:
    """Extract expense fields from receipt text, a photo, or a PDF.

    The endpoint is authenticated so uploaded receipts are not publicly
    accessible. Local extraction works without an AI key; Gemini/Ollama is used
    when configured and reachable.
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

    all_expenses = (
        db.query(Expense)
        .filter(Expense.room_id == request.room_id)
        .order_by(Expense.expense_date.desc(), Expense.created_at.desc())
        .all()
    )
    recent = all_expenses[:35]
    balances = compute_room_balances(db, request.room_id)

    ai_data = _chat_with_gemini(
        request,
        member_rows,
        recent,
        balances=balances,
        all_expenses=all_expenses,
        current_user=current_user,
    )
    provider = "gemini" if ai_data else "rules"
    if ai_data is None:
        return _local_chat_response(
            request=request,
            db=db,
            member_rows=member_rows,
            all_expenses=all_expenses,
            balances=balances,
            current_user=current_user,
        )

    raw_intent = str(ai_data.get("intent") or "").strip().lower()
    raw_expense = ai_data.get("expense")
    reply = str(ai_data.get("reply") or "").strip()

    # If Gemini explicitly answered a question and did not propose a new expense,
    # preserve intent="answer" instead of turning it into "needs_details".
    if raw_intent == "answer" and not isinstance(raw_expense, dict):
        return AiChatResponse(
            reply=reply or "Here is what I found in your room expenses.",
            intent="answer",
            missing_fields=[],
            draft=None,
            provider=provider,
        )

    draft = _resolve_draft(
        _draft_from_ai(ai_data), member_rows, current_user.id
    )
    missing = _missing_draft_fields(draft)

    if raw_intent == "answer" and missing:
        return AiChatResponse(
            reply=reply or "Here is what I found in your room expenses.",
            intent="answer",
            missing_fields=[],
            draft=None,
            provider=provider,
        )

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
    if missing:
        reply = reply or _missing_reply(missing, request.language)
    elif not reply or raw_intent == "needs_details":
        reply = "I found the details. Please review the draft and tap Add."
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
    local_highlights, local_suggestions = _local_daily_insights(
        expenses, by_category, total, language
    )

    ai_result = None
    if expenses and settings.GEMINI_API_KEY and settings.AI_PROVIDER.strip().lower() not in {"rules", "off", "disabled", "ollama"}:
        data = "\n".join(
            f"- {expense.title}: {expense.amount:.2f} ({expense.category}, paid by {expense.payer.full_name if expense.payer else 'member'})"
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
    highlights = _clean_list((ai_result or {}).get("highlights")) if ai_result else []
    suggestions = _clean_list((ai_result or {}).get("suggestions")) if ai_result else []
    return AiDailySummary(
        room_id=room_id,
        summary_date=target_date,
        language=language,
        total_amount=round(total, 2),
        expense_count=len(expenses),
        by_category={key: round(value, 2) for key, value in by_category.items()},
        summary=str(summary).strip() if summary else local_summary,
        highlights=highlights or local_highlights,
        suggestions=suggestions or local_suggestions,
        provider="gemini" if summary else "rules",
        warning=None,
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
    *,
    balances: Any,
    all_expenses: list[Expense],
    current_user: User,
) -> dict[str, Any] | None:
    if not settings.GEMINI_API_KEY or settings.AI_PROVIDER.strip().lower() in {
        "rules", "off", "disabled", "ollama"
    }:
        return None
    history = "\n".join(
        f"{item.role}: {item.content[:600]}" for item in request.history[-12:]
    )
    expense_rows = "\n".join(
        f"- id={item.id}, title={item.title}, amount={item.amount:.2f}, "
        f"category={item.category}, date={item.expense_date.isoformat()}, "
        f"paid_by={item.payer.full_name if item.payer else item.paid_by_id}"
        for item in recent
    ) or "(none)"
    member_rows = "\n".join(
        f"- id={item['id']}, name={item['name']}, username={item['username']}"
        for item in members
    )
    balance_rows = "\n".join(
        f"- {mb.user.full_name}: paid={mb.total_paid:.2f}, share={mb.total_share:.2f}, net={mb.net_balance:+.2f}"
        for mb in balances.member_balances
    ) or "(none)"
    settlement_rows = "\n".join(
        f"- {s.from_user.full_name} owes {s.to_user.full_name}: ₹{s.amount:.2f}"
        for s in balances.suggested_settlements
    ) or "(all settled)"
    category_totals: dict[str, float] = {}
    for exp in all_expenses:
        category_totals[exp.category] = category_totals.get(exp.category, 0.0) + float(exp.amount)
    category_rows = ", ".join(
        f"{cat}=₹{amt:.2f}" for cat, amt in sorted(category_totals.items(), key=lambda x: -x[1])
    ) or "(none)"

    prompt = (
        "You are RoomieSplit's multilingual expense chat assistant. Understand the "
        "user's language (Hindi, Hinglish, English and Indian languages) and answer "
        "concisely and helpfully in that language. Return ONLY JSON with keys "
        "reply, intent, expense. intent must be answer, create_expense, or needs_details. "
        "If the user is asking a question about balances, who owes whom, spending totals, "
        "categories, or past expenses, set intent='answer', expense=null, and answer "
        "accurately using the room data below. "
        "If the user is asking to add/record/save a new expense, set intent='create_expense' "
        "(or 'needs_details' if title or amount is missing) and extract a short title, "
        "numeric amount, one of Groceries, Vegetables, Food & Dining, Utilities, Rent, "
        "Household, Snacks, Other, ISO expense_date (today is "
        f"{date.today().isoformat()}), description, paid_by_name, and split_with_names. "
        "Title must never be the whole user sentence. Missing title or amount must stay null. "
        "Payer/split names are optional; never invent a person. Do not say an expense was "
        "already added because the app will ask for confirmation.\n\n"
        f"Current user: {current_user.full_name} (@{current_user.username}, id={current_user.id})\n"
        f"Requested language: {request.language}\n"
        f"Conversation:\n{history}\nuser: {request.message}\n\n"
        f"Room members:\n{member_rows}\n\n"
        f"Total room expenses: ₹{balances.total_room_expenses:.2f} ({len(all_expenses)} expenses)\n"
        f"Category totals: {category_rows}\n"
        f"Member balances:\n{balance_rows}\n"
        f"Who owes whom:\n{settlement_rows}\n\n"
        f"Recent expenses:\n{expense_rows}"
    )
    return gemini_json(prompt)


def _local_chat_response(
    *,
    request: AiChatRequest,
    db: Session,
    member_rows: list[dict[str, Any]],
    all_expenses: list[Expense],
    balances: Any,
    current_user: User,
) -> AiChatResponse:
    msg = request.message.strip()
    lower = msg.lower()
    is_hindi = _prefers_hindi(msg, request.language)

    # 1. Greetings & help
    if re.fullmatch(r"(?:hi|hello|hey|namaste|hlo|yo|sup|help|madad)[!.\s?]*", lower):
        reply = (
            "नमस्ते! आप खर्च जोड़ सकते हैं (जैसे 'Blinkit ₹450 today') या पूछ सकते हैं: "
            "'kisko kitna dena hai?', 'total kitna kharch hua?', 'aaj ka hisab'।"
            if is_hindi
            else "Hi! You can ask me things like 'Who owes whom?', 'Total spent this month?', "
            "'Recent expenses', or add one like 'Blinkit ₹450 paid by me'."
        )
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    # 2. Check if message looks like an expense creation command first vs a question
    parsed = analyze_receipt_content(supplied_text=msg)
    looks_like_question = bool(_QUESTION_HINTS.search(lower)) and not bool(
        _ADD_EXPENSE_HINTS.search(lower) and parsed.amount is not None
    )

    if not looks_like_question and parsed.title and parsed.amount:
        payer_name = None
        if re.search(r"\b(?:paid\s+by\s+me|maine\s+diya|by\s+me)\b", lower):
            payer_name = current_user.full_name
        else:
            for m in member_rows:
                first = m["name"].split()[0].lower()
                if re.search(rf"\b(?:paid\s+by|by)\s+{re.escape(first)}\b", lower):
                    payer_name = m["name"]
                    break
        split_names = []
        if re.search(r"\bsplit\s+with\b", lower):
            for m in member_rows:
                first = m["name"].split()[0].lower()
                if re.search(rf"\b{re.escape(first)}\b", lower):
                    split_names.append(m["name"])
            if split_names and current_user.full_name not in split_names:
                split_names.insert(0, current_user.full_name)

        ai_data = {
            "expense": {
                "title": parsed.title,
                "amount": parsed.amount,
                "category": parsed.category or "Other",
                "expense_date": (parsed.expense_date or date.today()).isoformat(),
                "description": parsed.description,
                "paid_by_name": payer_name,
                "split_with_names": split_names,
            }
        }
        draft = _resolve_draft(_draft_from_ai(ai_data), member_rows, current_user.id)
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
        reply = (
            f"खर्च तैयार है: {draft.title} • ₹{draft.amount:.0f} ({draft.category or 'Other'})। जोड़ने के लिए Add दबाएँ।"
            if is_hindi
            else f"Prepared draft: {draft.title} for ₹{draft.amount:.0f} ({draft.category or 'Other'}). Tap Add to save it."
        )
        return AiChatResponse(
            reply=reply,
            intent="create_expense",
            missing_fields=[],
            draft=draft,
            provider="rules",
        )

    # 3. Balance / Who owes whom
    if re.search(r"\b(owe|owes|balance|balances|settle|settlement|hisab|udhar|dena|lena)\b", lower):
        if not balances.suggested_settlements:
            reply = (
                "इस रूम में कोई बकाया नहीं है — सब हिसाब बराबर है!"
                if is_hindi
                else "All settled up! Nobody owes anything in this room right now."
            )
        else:
            lines = [
                f"• {s.from_user.full_name} → {s.to_user.full_name}: ₹{s.amount:.2f}"
                for s in balances.suggested_settlements
            ]
            my_bal = next(
                (m for m in balances.member_balances if m.user_id == current_user.id),
                None,
            )
            my_line = ""
            if my_bal is not None:
                if my_bal.net_balance > 0.01:
                    my_line = f"\nYour net balance: +₹{my_bal.net_balance:.2f} (owed to you)."
                elif my_bal.net_balance < -0.01:
                    my_line = f"\nYour net balance: -₹{abs(my_bal.net_balance):.2f} (you owe)."
                else:
                    my_line = "\nYour net balance is ₹0.00."
            header = "हिसाब विवरण:" if is_hindi else "Who owes whom:"
            reply = f"{header}\n" + "\n".join(lines) + my_line
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    # 4. Recent / Last expenses
    if re.search(r"\b(recent|last|latest|list|expenses|history|kharida)\b", lower):
        if not all_expenses:
            return AiChatResponse(
                reply="No expenses recorded in this room yet.",
                intent="answer",
                provider="rules",
            )
        lines = [
            f"• {e.title}: ₹{e.amount:.0f} ({e.category}, {e.expense_date.isoformat()}) — by {e.payer.full_name if e.payer else 'Member'}"
            for e in all_expenses[:5]
        ]
        return AiChatResponse(
            reply="Recent expenses:\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # 5. Category / Total / Today / Month / Member spending
    if re.search(r"\b(today|aaj)\b", lower):
        today = date.today()
        today_exps = [e for e in all_expenses if e.expense_date == today]
        today_total = sum(float(e.amount) for e in today_exps)
        if not today_exps:
            reply = "आज अभी तक कोई खर्च दर्ज नहीं हुआ है।" if is_hindi else "No expenses recorded today yet."
        else:
            reply = f"Today's total: ₹{today_total:.2f} across {len(today_exps)} expense(s)."
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    if re.search(r"\b(month|mahina|category|categories|breakdown|total|spent|spend|summary|kitna|kharch|kharcha)\b", lower):
        today = date.today()
        month_exps = [
            e for e in all_expenses
            if e.expense_date.year == today.year and e.expense_date.month == today.month
        ]
        month_total = sum(float(e.amount) for e in month_exps)
        cats: dict[str, float] = {}
        for e in all_expenses:
            cats[e.category] = cats.get(e.category, 0.0) + float(e.amount)
        top_cats = ", ".join(
            f"{k} ₹{v:.0f}" for k, v in sorted(cats.items(), key=lambda x: -x[1])[:4]
        ) or "none"
        reply = (
            f"Room total: ₹{balances.total_room_expenses:.2f} ({len(all_expenses)} expenses).\n"
            f"This month: ₹{month_total:.2f} ({len(month_exps)} expenses).\n"
            f"Top categories: {top_cats}."
        )
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    # 6. Mentioned a member's name?
    for mb in balances.member_balances:
        first = mb.user.full_name.split()[0].lower()
        if re.search(rf"\b{re.escape(first)}\b", lower) or mb.user.username.lower() in lower:
            status_text = (
                f"is owed ₹{mb.net_balance:.2f}"
                if mb.net_balance >= 0
                else f"owes ₹{abs(mb.net_balance):.2f}"
            )
            return AiChatResponse(
                reply=(
                    f"{mb.user.full_name} has paid ₹{mb.total_paid:.2f}, "
                    f"their total share is ₹{mb.total_share:.2f}, and net balance {status_text}."
                ),
                intent="answer",
                provider="rules",
            )

    # 7. Partial expense intent or fallback prompt
    if parsed.title or parsed.amount:
        missing = []
        if not parsed.title:
            missing.append("title")
        if not parsed.amount:
            missing.append("amount")
        draft = _resolve_draft(
            AiExpenseDraft(
                title=parsed.title,
                amount=parsed.amount,
                category=parsed.category or "Other",
                expense_date=parsed.expense_date or date.today(),
                description=parsed.description,
            ),
            member_rows,
            current_user.id,
        )
        return AiChatResponse(
            reply=_missing_reply(missing, request.language),
            intent="needs_details",
            missing_fields=missing,
            draft=draft,
            provider="rules",
        )

    reply = (
        "मैं आपकी रूम के खर्च, बैलेंस ('who owes whom?'), या नया खर्च जोड़ने ('Blinkit ₹450 today') में मदद कर सकता हूँ।"
        if is_hindi
        else "I can help with room balances ('Who owes whom?'), spending totals ('Total this month?'), "
        "recent expenses, or adding an expense (e.g. 'Blinkit ₹450 today')."
    )
    return AiChatResponse(reply=reply, intent="answer", provider="rules")


def _prefers_hindi(text: str, language: str) -> bool:
    lang = (language or "").strip().lower()
    if lang.startswith("hi"):
        return True
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return True
    return bool(
        re.search(
            r"\b(kya|kitna|kitne|kisko|kisne|hisab|kharch|kharcha|batao|jodo|doodh|sabzi|aaj|kal)\b",
            text,
            re.IGNORECASE,
        )
    )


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
        first = str(member["name"]).strip().split()[0].lower()
        if first and first not in by_name:
            by_name[first] = member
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


def _local_daily_insights(
    expenses: list[Expense],
    by_category: dict[str, float],
    total: float,
    language: str,
) -> tuple[list[str], list[str]]:
    if not expenses:
        if language.startswith("hi"):
            return [], ["रसीद या बिल स्कैन करके तुरंत खर्च जोड़ें।"]
        return [], ["Scan a receipt or ask AI Chat to log today's first expense."]
    top_cat, top_val = max(by_category.items(), key=lambda item: item[1])
    avg = total / len(expenses)
    biggest = max(expenses, key=lambda expense: expense.amount)
    highlights = [
        f"Top category: {top_cat} (₹{top_val:.0f})",
        f"Largest expense: {biggest.title} (₹{biggest.amount:.0f})",
        f"Average per entry: ₹{avg:.0f}",
    ]
    suggestions = [
        "Verify splits in the Balances tab before settling up.",
    ]
    return highlights, suggestions
