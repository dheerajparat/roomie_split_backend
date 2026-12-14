"""AI chat, action confirmation, and daily spending summary service."""

from datetime import date, datetime, timedelta, timezone
import re
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.modules.audit.service import AuditService
from app.modules.ai.schemas import (
    AiChatRequest,
    AiChatResponse,
    AiDailySummary,
    AiExpenseDraft,
    AiPendingAction,
)
from app.modules.ai.tools import run_gemini_agent
from app.modules.balances.service import BalanceService
from app.modules.budgets.schemas import RoomBudgetUpdate
from app.modules.budgets.service import BudgetService
from app.modules.expenses.models import Expense
from app.modules.expenses.repository import ExpenseRepository
from app.modules.expenses.schemas import ExpenseCreate, ExpenseUpdate
from app.modules.expenses.service import ExpenseService
from app.modules.rooms.repository import RoomRepository
from app.modules.settlements.models import Settlement
from app.modules.settlements.schemas import SettlementCreate, SettlementDenyIn
from app.modules.settlements.service import SettlementService
from app.modules.users.models import User
from app.services.ai_assistant import (
    build_room_financial_context,
    handle_structured_or_local_query,
    prefers_hindi,
)
from app.services.gemini_ai import gemini_json
from app.services.receipt_ai import analyze_receipt_content
from app.shared.permissions import require_active_room_member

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
    r"recent|last|list|show|tell|explain|compare|predict|forecast|detect|identify|"
    r"analyze|analyse|suggest|recommend|report|graph|chart|budget|savings|trend|"
    r"pending|due|negative|overpaid|duplicate|duplicates|unusual|dispute|disputes|"
    r"kitna|kitne|kitni|kisko|kisne|kya|hisab|hisaab|kharch|kharcha|batao|bata|"
    r"dikhao|banao|kaun|kaunsi|kaunsa|kaha|kahan|kab|kaise|bachat|agar)\b|\?",
    re.IGNORECASE,
)

_ADD_EXPENSE_HINTS = re.compile(
    r"\b(add|record|save|log|create|paid|pay|spent|spend|bought|buy|"
    r"ordered|order|kharch\s+kiya|diya|diye|kharida|laya|liya|"
    r"mangwaya|bhar\s*diya|order\s*kiya|jodo|jod|likh)\b",
    re.IGNORECASE,
)

_EXCLUSION_HINTS = re.compile(
    r"\b(?:chh?o[dr]\s*ke|chh?o[dr]kar|ke\s+bina|ke\s+alawa|hata\s*ke|"
    r"hata\s+do|nikal\s+do|except|excluding|exclude|without|other\s+than|"
    r"leave\s+out|not\s+including|not\s+include|don'?t\s+include|do\s+not\s+include|"
    r"minus|bina)\b",
    re.IGNORECASE,
)

_INCLUSION_HINTS = re.compile(
    r"\b(?:only|just|sirf|bas|split\s+with|split\s+between|between|"
    r"ke\s+beech|beech|ke\s+liye|share\s+with|among|ham\s+dono|hum\s+dono)\b",
    re.IGNORECASE,
)

_SELF_REF_HINTS = re.compile(
    r"\b(?:me|my|myself|i|mere|mera|meri|mujhe|mujhko|main|mai|maine|"
    r"hum|ham|apne|khud)\b",
    re.IGNORECASE,
)


class AiService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.room_repo = RoomRepository(db)
        self.expense_repo = ExpenseRepository(db)

    def chat(self, request: AiChatRequest, current_user: User) -> AiChatResponse:
        require_active_room_member(self.db, request.room_id, current_user.id)

        members = self.room_repo.get_active_memberships_with_users(request.room_id)
        member_rows = [
            {
                "id": member.user_id,
                "name": member.user.full_name,
                "username": member.user.username,
                "email": member.user.email,
                "upi_id": member.user.upi_id,
            }
            for member in members
        ]

        is_hi = prefers_hindi(request.message, request.language)

        if request.confirm and request.pending_action is not None:
            return self._execute_pending_action(
                action=request.pending_action,
                room_id=request.room_id,
                current_user=current_user,
                is_hindi=is_hi,
            )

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
            duplicate = _find_duplicate(self.db, request.room_id, draft)
            if duplicate is not None:
                return AiChatResponse(
                    reply=_duplicate_reply(duplicate, request.language),
                    intent="duplicate_warning",
                    draft=draft,
                    duplicate_expense_id=duplicate.id,
                    duplicate_message="A similar expense already exists for this room.",
                    provider="rules",
                )
            created = ExpenseService(self.db).create_expense(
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
                current_user,
            )
            return AiChatResponse(
                reply=f"Added {created.title} for ₹{created.amount:.2f}.",
                intent="create_expense",
                draft=draft,
                provider="rules",
            )

        if request.pending_action is not None:
            lower_msg = request.message.strip().lower()
            if re.fullmatch(
                r"(?:haan|ha|han|yes|yep|yeah|ok|okay|thik\s+hai|theek\s+hai|done|confirm|kar\s*do)[!.\s]*",
                lower_msg,
            ):
                return self._execute_pending_action(
                    action=request.pending_action,
                    room_id=request.room_id,
                    current_user=current_user,
                    is_hindi=is_hi,
                )
            if re.fullmatch(r"(?:no|nahi|nahin|cancel|mat\s+karo|chhodo|stop)[!.\s]*", lower_msg):
                return AiChatResponse(
                    reply="ठीक है, यह एक्शन कैंसिल कर दिया गया है।" if is_hi else "Cancelled. No changes were made.",
                    intent="answer",
                    provider="rules",
                )

        room = self.room_repo.get_by_id(request.room_id)
        all_expenses = self.expense_repo.list_by_room(request.room_id)
        settlements = (
            self.db.query(Settlement)
            .filter(Settlement.room_id == request.room_id)
            .order_by(Settlement.settled_at.desc())
            .all()
        )
        balances = BalanceService(self.db).compute_room_balances(request.room_id)
        ctx = build_room_financial_context(
            room=room,
            member_rows=member_rows,
            all_expenses=all_expenses,
            balances=balances,
            settlements=settlements,
            current_user=current_user,
        )

        if request.draft is not None and request.draft.title and request.draft.amount:
            if re.fullmatch(
                r"(?:haan|ha|han|yes|yep|yeah|ok|okay|thik\s+hai|theek\s+hai|done|confirm|"
                r"add\s+kar\s*do|save\s+kar\s*do|kar\s*do|jod\s+do|add\s+it|save\s+it)[!.\s]*",
                request.message.strip().lower(),
            ):
                quick_confirm = _handle_pending_draft_followup(
                    request=request,
                    db=self.db,
                    member_rows=member_rows,
                    current_user=current_user,
                    is_hindi=is_hi,
                )
                if quick_confirm is not None:
                    return quick_confirm

        gemini_response = run_gemini_agent(
            request=request,
            db=self.db,
            ctx=ctx,
        )
        if gemini_response is not None:
            return gemini_response

        draft_followup = _handle_pending_draft_followup(
            request=request,
            db=self.db,
            member_rows=member_rows,
            current_user=current_user,
            is_hindi=is_hi,
        )
        if draft_followup is not None:
            return draft_followup

        structured = handle_structured_or_local_query(
            request=request,
            ctx=ctx,
            force_rules_fallback=True,
        )
        if structured is not None:
            return structured

        return _local_chat_response(
            request=request,
            db=self.db,
            member_rows=member_rows,
            all_expenses=all_expenses,
            balances=balances,
            current_user=current_user,
            ctx=ctx,
        )

    def daily_summary(
        self,
        *,
        room_id: int,
        summary_date: date | None,
        language: str,
        current_user: User,
    ) -> AiDailySummary:
        require_active_room_member(self.db, room_id, current_user.id)

        target_date = summary_date or datetime.now(timezone.utc).date()
        expenses = (
            self.db.query(Expense)
            .filter(Expense.room_id == room_id, Expense.expense_date == target_date)
            .order_by(Expense.amount.desc())
            .all()
        )
        by_category: dict[str, float] = {}
        total = 0.0
        for expense in expenses:
            total += float(expense.amount)
            by_category[expense.category] = by_category.get(expense.category, 0.0) + float(expense.amount)

        cleaned_lang = (language or "en").strip().lower()[:12]
        local_summary = _local_daily_summary(expenses, total, cleaned_lang)
        local_highlights, local_suggestions = _local_daily_insights(
            expenses, by_category, total, cleaned_lang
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
                f"language code '{cleaned_lang}'. Be practical, non-judgmental, and do not "
                "invent facts.\n\n"
                f"Date: {target_date.isoformat()}\nTotal: {total:.2f}\nExpenses:\n{data}"
            )

        summary = (ai_result or {}).get("summary") if ai_result else None
        highlights = _clean_list((ai_result or {}).get("highlights")) if ai_result else []
        suggestions = _clean_list((ai_result or {}).get("suggestions")) if ai_result else []
        return AiDailySummary(
            room_id=room_id,
            summary_date=target_date,
            language=cleaned_lang,
            total_amount=round(total, 2),
            expense_count=len(expenses),
            by_category={key: round(value, 2) for key, value in by_category.items()},
            summary=str(summary).strip() if summary else local_summary,
            highlights=highlights or local_highlights,
            suggestions=suggestions or local_suggestions,
            provider="gemini" if summary else "rules",
            warning=None,
        )

    def _execute_pending_action(
        self,
        *,
        action: AiPendingAction,
        room_id: int,
        current_user: User,
        is_hindi: bool,
    ) -> AiChatResponse:
        AuditService(self.db).record(
            action=f"AI_ACTION_{action.action_type.upper()}",
            entity_type="ai_action",
            entity_id=action.target_id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"summary": action.summary},
        )
        if action.action_type == "delete_expense":
            exp_id = action.target_id or int(action.payload.get("expense_id"))
            ExpenseService(self.db).delete_expense(room_id, exp_id, current_user)
            title = action.payload.get("title", "expense")
            return AiChatResponse(
                reply=(f"'{title}' डिलीट कर दिया गया है।" if is_hindi else f"Deleted '{title}' from room expenses."),
                intent="action_completed",
                provider="rules",
            )
        if action.action_type == "update_expense":
            exp_id = action.target_id or int(action.payload.get("expense_id"))
            updated = ExpenseService(self.db).update_expense(
                room_id,
                exp_id,
                ExpenseUpdate(
                    category=action.payload.get("category"),
                    title=action.payload.get("title"),
                    amount=action.payload.get("amount"),
                ),
                current_user,
            )
            return AiChatResponse(
                reply=(
                    f"'{updated.title}' को {updated.category} में अपडेट कर दिया गया है।"
                    if is_hindi
                    else f"Updated '{updated.title}' to category {updated.category}."
                ),
                intent="action_completed",
                provider="rules",
            )
        if action.action_type == "set_budget":
            budget_out = BudgetService(self.db).update_budget(
                room_id,
                current_user.id,
                RoomBudgetUpdate(
                    monthly_budget=action.payload.get("monthly_budget"),
                    category_budgets=action.payload.get("category_budgets"),
                ),
            )
            if budget_out.monthly_budget is not None and action.payload.get("monthly_budget") is not None:
                msg_out = (
                    f"मंथली बजट ₹{budget_out.monthly_budget:,.0f} सेव हो गया!"
                    if is_hindi
                    else f"Monthly room budget updated to ₹{budget_out.monthly_budget:,.0f}!"
                )
            else:
                msg_out = (
                    "कैटेगरी बजट सेव हो गया!"
                    if is_hindi
                    else f"Category budget updated: {budget_out.category_budgets}."
                )
            return AiChatResponse(
                reply=msg_out,
                intent="action_completed",
                provider="rules",
            )
        if action.action_type == "record_settlement":
            created = SettlementService(self.db).record_settlement(
                room_id,
                SettlementCreate(
                    receiver_id=int(action.payload["receiver_id"]),
                    amount=float(action.payload["amount"]),
                    notes=action.payload.get("notes") or "Recorded via AI Chat",
                    payment_mode=action.payload.get("payment_mode"),
                ),
                current_user,
            )
            return AiChatResponse(
                reply=(
                    f"₹{created.amount:.2f} की सेटलमेंट पेमेंट {created.receiver.full_name} के नाम दर्ज हो गई (कन्फर्मेशन के लिए पेंडिंग)।"
                    if is_hindi
                    else f"Recorded ₹{created.amount:.2f} settlement payment to {created.receiver.full_name} (awaiting their verification)."
                ),
                intent="action_completed",
                provider="rules",
            )
        if action.action_type == "verify_settlement":
            sid = action.target_id or int(action.payload["settlement_id"])
            SettlementService(self.db).verify_settlement(room_id, sid, current_user)
            return AiChatResponse(
                reply="पेमेंट वेरिफाई हो गई और बैलेंस अपडेट हो गए!" if is_hindi else "Payment verified and room balances updated!",
                intent="action_completed",
                provider="rules",
            )
        if action.action_type == "deny_settlement":
            sid = action.target_id or int(action.payload["settlement_id"])
            SettlementService(self.db).deny_settlement(
                room_id,
                sid,
                SettlementDenyIn(reason=action.payload.get("reason")),
                current_user,
            )
            return AiChatResponse(
                reply="पेमेंट को Deny मार्क कर दिया गया है।" if is_hindi else "Settlement marked as denied. Balances remain unchanged.",
                intent="action_completed",
                provider="rules",
            )
        return AiChatResponse(
            reply="Unsupported action.",
            intent="answer",
            provider="rules",
        )


def _clean_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip()[:240] for item in value if str(item).strip()][:6]


def _member_matches_text(member: dict[str, Any], text: str) -> bool:
    full = str(member["name"] or "").strip().lower()
    first = full.split()[0] if full else ""
    username = str(member.get("username") or "").strip().lower()
    for token in (full, first, username):
        if len(token) >= 2 and re.search(rf"\b{re.escape(token)}\b", text, re.IGNORECASE):
            return True
    return False


def _extract_split_and_payer(
    message: str,
    member_rows: list[dict[str, Any]],
    current_user: User,
) -> tuple[str | None, list[str]]:
    """Infer payer name and split_with_names from natural Hinglish/Hindi/English text."""
    lower = message.lower()
    payer_name: str | None = None
    remaining = message

    self_payer = re.search(
        r"\b(?:paid\s+by\s+me|by\s+me|maine(?:\s+(?:diya|pay\s+kiya|bhar\s+diya))?|i\s+paid)\b",
        lower,
    )
    if self_payer:
        payer_name = current_user.full_name
        remaining = re.sub(
            r"\b(?:paid\s+by\s+me|by\s+me|maine\s+(?:diya|pay\s+kiya|bhar\s+diya)|maine|i\s+paid)\b",
            " ",
            remaining,
            flags=re.IGNORECASE,
        )
    else:
        for m in member_rows:
            first = str(m["name"]).strip().split()[0].lower()
            uname = str(m.get("username") or "").strip().lower()
            for token in (first, uname):
                if len(token) < 2:
                    continue
                pat = re.compile(
                    rf"\b(?:paid\s+by|by)\s+{re.escape(token)}\b|"
                    rf"\b{re.escape(token)}\s+(?:ne\s+(?:diya|pay\s+kiya|bhar\s+diya)|paid)\b",
                    re.IGNORECASE,
                )
                if pat.search(remaining):
                    payer_name = m["name"]
                    remaining = pat.sub(" ", remaining)
                    break
            if payer_name:
                break

    rem_lower = remaining.lower()

    if _EXCLUSION_HINTS.search(rem_lower):
        excl_clause = remaining
        after_excl = re.search(
            r"\b(?:except|excluding|exclude|without|other\s+than|leave\s+out|not\s+including|minus)\b\s+(.+)$",
            remaining,
            re.IGNORECASE,
        )
        before_excl = re.search(
            r"(.+?)\b(?:ko\s+)?(?:chh?o[dr]\s*ke|chh?o[dr]kar|ke\s+bina|ke\s+alawa|hata\s*ke|hata\s+do|nikal\s+do)\b",
            remaining,
            re.IGNORECASE,
        )
        if after_excl:
            excl_clause = after_excl.group(1)
        elif before_excl:
            excl_clause = before_excl.group(1)[-60:]

        excluded_ids = {
            m["id"] for m in member_rows if _member_matches_text(m, excl_clause)
        }
        if not excluded_ids:
            excluded_ids = {
                m["id"] for m in member_rows if _member_matches_text(m, rem_lower)
            }
        if re.search(
            r"\b(?:mere\s+(?:alawa|bina)|mujhe\s+chh?o[dr]|except\s+me|without\s+me|excluding\s+me)\b",
            rem_lower,
        ):
            excluded_ids.add(current_user.id)

        if excluded_ids:
            included = [m["name"] for m in member_rows if m["id"] not in excluded_ids]
            if included:
                return payer_name, included

    if re.search(
        r"\b(?:only\s+me|just\s+me|sirf\s+(?:mere|apne)\s+liye|bas\s+mere\s+liye|khud\s+ke\s+liye)\b",
        rem_lower,
    ) and not any(_member_matches_text(m, rem_lower) and m["id"] != current_user.id for m in member_rows):
        return payer_name, [current_user.full_name]

    if _INCLUSION_HINTS.search(rem_lower):
        if re.search(r"\b(?:sabke\s+liye|sab\s+ke\s+liye|everyone|all\s+members|sab\s+mein)\b", rem_lower):
            return payer_name, []

        split_members = [m for m in member_rows if _member_matches_text(m, rem_lower)]
        split_names = [m["name"] for m in split_members]
        split_ids = {m["id"] for m in split_members}

        has_self_ref = bool(_SELF_REF_HINTS.search(rem_lower))
        has_split_with = bool(re.search(r"\b(?:split\s+with|share\s+with)\b", rem_lower))
        if (has_self_ref or has_split_with) and current_user.id not in split_ids:
            split_names.insert(0, current_user.full_name)
            split_ids.add(current_user.id)

        if split_names:
            return payer_name, split_names

    return payer_name, []


def _handle_pending_draft_followup(
    *,
    request: AiChatRequest,
    db: Session,
    member_rows: list[dict[str, Any]],
    current_user: User,
    is_hindi: bool,
) -> AiChatResponse | None:
    draft = request.draft
    if draft is None or not draft.title or not draft.amount:
        return None

    msg = request.message.strip()
    lower = msg.lower()

    if re.fullmatch(
        r"(?:haan|ha|han|yes|yep|yeah|ok|okay|thik\s+hai|theek\s+hai|done|confirm|"
        r"add\s+kar\s*do|save\s+kar\s*do|kar\s*do|jod\s+do|add\s+it|save\s+it)[!.\s]*",
        lower,
    ):
        resolved = _resolve_draft(draft, member_rows, current_user.id)
        duplicate = _find_duplicate(db, request.room_id, resolved)
        if duplicate is not None:
            return AiChatResponse(
                reply=_duplicate_reply(duplicate, request.language),
                intent="duplicate_warning",
                draft=resolved,
                duplicate_expense_id=duplicate.id,
                duplicate_message="A similar expense already exists for this room.",
                provider="rules",
            )
        created = ExpenseService(db).create_expense(
            request.room_id,
            ExpenseCreate(
                title=resolved.title or "Expense",
                amount=resolved.amount or 0,
                category=resolved.category or "Other",
                expense_date=resolved.expense_date,
                paid_by_id=resolved.paid_by_id,
                split_user_ids=resolved.split_user_ids or None,
                description=resolved.description,
            ),
            current_user,
        )
        return AiChatResponse(
            reply=(
                f"जोड़ दिया गया: {created.title} • ₹{created.amount:.0f}!"
                if is_hindi
                else f"Saved {created.title} for ₹{created.amount:.2f}!"
            ),
            intent="expense_saved",
            draft=None,
            provider="rules",
        )

    is_explicit_edit = bool(
        re.search(
            r"^(?:amount|title|naam|category|date|paid\s+by|payer|split|sabko|everyone|all\b)|"
            r"\b(?:kar\s*do|hata\s*do|nikal\s*do|change|update|edit)\b",
            lower,
        )
    )
    wants_edit = bool(
        is_explicit_edit
        or _EXCLUSION_HINTS.search(lower)
        or _INCLUSION_HINTS.search(lower)
        or re.search(
            r"\b(?:sabko|everyone|all|amount|rs|₹|paid\s+by|payer|category|title|naam|add\s+\w+)\b",
            lower,
        )
    )
    parsed_new = analyze_receipt_content(supplied_text=msg)
    if not is_explicit_edit and parsed_new.title and parsed_new.amount:
        return None

    if not wants_edit:
        return None

    updated = _resolve_draft(draft, member_rows, current_user.id)
    changed = False

    amt_match = re.search(
        r"(?:₹|rs\.?|inr|amount)?\s*([0-9]{1,6}(?:\.[0-9]{1,2})?)\s*(?:kar\s*do|rs\.?|inr)?",
        lower,
    )
    if amt_match and re.search(r"\b(?:amount|kar\s*do|change|update|₹|rs)\b", lower):
        val = float(amt_match.group(1))
        if 0 < val <= 500000:
            updated = updated.model_copy(update={"amount": val})
            changed = True

    if re.search(r"\b(?:sabke\s+liye|sabko|everyone|all\s+members|sab\s+mein)\b", lower):
        updated = updated.model_copy(update={"split_user_ids": [], "split_with_names": []})
        changed = True
    else:
        new_payer, new_splits = _extract_split_and_payer(msg, member_rows, current_user)
        if new_payer:
            updated = _resolve_draft(
                updated.model_copy(update={"paid_by_name": new_payer, "paid_by_id": None}),
                member_rows,
                current_user.id,
            )
            changed = True
        if new_splits:
            if _EXCLUSION_HINTS.search(lower) and updated.split_user_ids:
                to_exclude = {
                    m["id"] for m in member_rows if _member_matches_text(m, lower)
                }
                remaining_ids = [uid for uid in updated.split_user_ids if uid not in to_exclude]
                remaining_names = [
                    m["name"] for m in member_rows if m["id"] in remaining_ids
                ]
                if remaining_ids:
                    updated = updated.model_copy(
                        update={"split_user_ids": remaining_ids, "split_with_names": remaining_names}
                    )
                    changed = True
            else:
                updated = _resolve_draft(
                    updated.model_copy(update={"split_user_ids": [], "split_with_names": new_splits}),
                    member_rows,
                    current_user.id,
                )
                changed = True

    if not changed:
        return None

    split_label = ", ".join(updated.split_with_names) if updated.split_with_names else "Everyone"
    reply = (
        f"अपडेट हो गया: {updated.title} • ₹{updated.amount:.0f} (Split: {split_label})। सेव करने के लिए Add दबाएँ।"
        if is_hindi
        else f"Updated draft: {updated.title} • ₹{updated.amount:.0f} (Split: {split_label}). Tap Add to save."
    )
    return AiChatResponse(
        reply=reply,
        intent="create_expense",
        missing_fields=[],
        draft=updated,
        provider="rules",
    )


def _local_chat_response(
    *,
    request: AiChatRequest,
    db: Session,
    member_rows: list[dict[str, Any]],
    all_expenses: list[Expense],
    balances: Any,
    current_user: User,
    ctx: dict[str, Any] | None = None,
) -> AiChatResponse:
    msg = request.message.strip()
    lower = msg.lower()
    is_hindi = prefers_hindi(msg, request.language)

    followup = _handle_pending_draft_followup(
        request=request,
        db=db,
        member_rows=member_rows,
        current_user=current_user,
        is_hindi=is_hindi,
    )
    if followup is not None:
        return followup

    if re.fullmatch(
        r"(?:hi|hello|hey|namaste|hlo|hlw|yo|sup|help|madad|kya\s+hal|kaise\s+ho|how\s+are\s+you)[!.\s?]*",
        lower,
    ):
        reply = (
            "नमस्ते! आप मुझसे बिल्कुल नॉर्मल बात कर सकते हैं — जैसे 'kal raat 600 ka khana mangwaya bas rahul ko chhor ke', "
            "'iss hafte kitna kharch hua?', 'agar Rahul ko ₹500 doon toh mera balance?', या 'financial health report banao'।"
            if is_hindi
            else "Hey! Just talk naturally — e.g. 'Ordered 600 dinner last night except Rahul', "
            "'How much did we spend this week?', 'Who owes whom?', or 'Financial health report'."
        )
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    if re.fullmatch(r"(?:thanks|thank\s+you|thx|shukriya|dhanyawad|nice|great|awesome|cool|ok|okay)[!.\s]*", lower):
        reply = (
            "कोई बात नहीं! कुछ और खर्च जोड़ना हो या हिसाब देखना हो तो बताइए।"
            if is_hindi
            else "Anytime! Let me know if you want to log an expense or check balances."
        )
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    if ctx is None:
        room = RoomRepository(db).get_by_id(request.room_id)
        settlements = (
            db.query(Settlement)
            .filter(Settlement.room_id == request.room_id)
            .order_by(Settlement.settled_at.desc())
            .all()
        )
        ctx = build_room_financial_context(
            room=room,
            member_rows=member_rows,
            all_expenses=all_expenses,
            balances=balances,
            settlements=settlements,
            current_user=current_user,
        )
    smart_resp = handle_structured_or_local_query(
        request=request,
        ctx=ctx,
        force_rules_fallback=True,
    )
    if smart_resp is not None:
        return smart_resp

    parsed = analyze_receipt_content(supplied_text=msg)
    looks_like_question = bool(_QUESTION_HINTS.search(lower)) and not bool(
        _ADD_EXPENSE_HINTS.search(lower) and parsed.amount is not None
    )

    if not looks_like_question and parsed.title and parsed.amount:
        payer_name, split_names = _extract_split_and_payer(msg, member_rows, current_user)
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
        split_label = ", ".join(draft.split_with_names) if draft.split_with_names else "Everyone"
        reply = (
            f"खर्च तैयार है: {draft.title} • ₹{draft.amount:.0f} ({draft.category or 'Other'}) • Split: {split_label}। जोड़ने के लिए Add दबाएँ।"
            if is_hindi
            else f"Prepared draft: {draft.title} for ₹{draft.amount:.0f} ({draft.category or 'Other'}) • Split: {split_label}. Tap Add to save it."
        )
        return AiChatResponse(
            reply=reply,
            intent="create_expense",
            missing_fields=[],
            draft=draft,
            provider="rules",
        )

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

    if re.search(r"\b(sabse\s+jyada|sabse\s+zyada|sabse\s+bada|most|highest|biggest|largest|top\s+spender|max)\b", lower):
        if not all_expenses:
            return AiChatResponse(
                reply="No expenses recorded in this room yet.",
                intent="answer",
                provider="rules",
            )
        biggest = max(all_expenses, key=lambda e: float(e.amount))
        top_member = max(balances.member_balances, key=lambda m: float(m.total_paid), default=None)
        top_line = (
            f"Top spender: {top_member.user.full_name} (₹{top_member.total_paid:.0f} paid)."
            if top_member
            else ""
        )
        reply = (
            f"सबसे बड़ा खर्च: {biggest.title} (₹{biggest.amount:.0f}, {biggest.expense_date.isoformat()})।\n{top_line}"
            if is_hindi
            else f"Biggest expense: {biggest.title} (₹{biggest.amount:.0f} on {biggest.expense_date.isoformat()}).\n{top_line}"
        )
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    if re.search(r"\b(mera|meri|mere|my\s+spend|my\s+share|how\s+much\s+did\s+i)\b", lower):
        my_bal = next(
            (m for m in balances.member_balances if m.user_id == current_user.id),
            None,
        )
        if my_bal is not None:
            status_text = (
                f"आपको ₹{my_bal.net_balance:.2f} मिलने हैं"
                if (is_hindi and my_bal.net_balance >= 0)
                else f"आपको ₹{abs(my_bal.net_balance):.2f} देने हैं"
                if is_hindi
                else f"you are owed ₹{my_bal.net_balance:.2f}"
                if my_bal.net_balance >= 0
                else f"you owe ₹{abs(my_bal.net_balance):.2f}"
            )
            reply = (
                f"आपने ₹{my_bal.total_paid:.2f} दिए हैं, आपका शेयर ₹{my_bal.total_share:.2f} है, और {status_text}।"
                if is_hindi
                else f"You've paid ₹{my_bal.total_paid:.2f}, your share is ₹{my_bal.total_share:.2f}, so {status_text}."
            )
            return AiChatResponse(reply=reply, intent="answer", provider="rules")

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

    if re.search(r"\b(today|aaj)\b", lower):
        today = date.today()
        today_exps = [e for e in all_expenses if e.expense_date == today]
        today_total = sum(float(e.amount) for e in today_exps)
        if not today_exps:
            reply = "आज अभी तक कोई खर्च दर्ज नहीं हुआ है।" if is_hindi else "No expenses recorded today yet."
        else:
            reply = f"Today's total: ₹{today_total:.2f} across {len(today_exps)} expense(s)."
        return AiChatResponse(reply=reply, intent="answer", provider="rules")

    if re.search(r"\b(week|hafta|hafte|7\s*days)\b", lower):
        week_start = date.today() - timedelta(days=6)
        week_exps = [e for e in all_expenses if e.expense_date >= week_start]
        week_total = sum(float(e.amount) for e in week_exps)
        reply = (
            f"पिछले 7 दिनों में {len(week_exps)} खर्च हुए, कुल ₹{week_total:.2f}।"
            if is_hindi
            else f"Last 7 days total: ₹{week_total:.2f} across {len(week_exps)} expense(s)."
        )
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
