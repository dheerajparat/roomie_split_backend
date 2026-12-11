from __future__ import annotations

import calendar
import csv
import io
import math
import re
from datetime import date, datetime, timedelta
from typing import Any

from app.models.expense import Expense
from app.models.room import Room
from app.models.settlement import Settlement
from app.models.user import User
from app.routers.rooms import parse_category_budgets
from app.schemas.ai import AiChatRequest, AiChatResponse, AiExpenseDraft, AiPendingAction

_BILL_TOPICS: dict[str, tuple[str, tuple[str, ...]]] = {
    "electricity": (
        "Electricity",
        ("electricity", "bijli", "power bill", "bescom", "tata power", "mseb", "adani electricity", "electric"),
    ),
    "internet": (
        "Internet / WiFi",
        ("internet", "wifi", "wi-fi", "broadband", "fiber", "fibernet", "airtel", "jio", "act"),
    ),
    "rent": (
        "Rent",
        ("rent", "kiraya", "house rent", "flat rent", "room rent", "maintenance", "society"),
    ),
    "gas": (
        "Gas",
        ("gas", "cylinder", "lpg", "indane", "hp gas", "bharatgas", "piped gas"),
    ),
    "water": (
        "Water",
        ("water", "pani", "paani", "bisleri", "tanker"),
    ),
    "maid": (
        "Maid / Cleaning",
        ("maid", "cook", "cleaning", "safai", "househelp"),
    ),
}

_CATEGORY_ALIASES: dict[str, str] = {
    "groceries": "Groceries",
    "grocery": "Groceries",
    "kirana": "Groceries",
    "ration": "Groceries",
    "vegetables": "Vegetables",
    "vegetable": "Vegetables",
    "sabzi": "Vegetables",
    "sabji": "Vegetables",
    "food": "Food & Dining",
    "food & dining": "Food & Dining",
    "dining": "Food & Dining",
    "khana": "Food & Dining",
    "utilities": "Utilities",
    "utility": "Utilities",
    "bill": "Utilities",
    "bills": "Utilities",
    "rent": "Rent",
    "kiraya": "Rent",
    "household": "Household",
    "snacks": "Snacks",
    "snack": "Snacks",
    "other": "Other",
}

_MONTH_NAME_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def prefers_hindi(text: str, language: str) -> bool:
    lang = (language or "").strip().lower()
    if lang.startswith("hi"):
        return True
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return True
    return bool(
        re.search(
            r"\b(kya|kitna|kitne|kitni|kisko|kisne|kis|kaun|kaunsi|kaunsa|hisab|hisaab|"
            r"kharch|kharcha|batao|dikhao|banao|karo|rakh|hatao|jodo|doodh|sabzi|"
            r"aaj|kal|parso|mahina|mahine|hafte|hafta|paisa|paise|bachat|agar|toh|mein|mera|mere|meri|maine|hum|hamare)\b",
            text,
            re.IGNORECASE,
        )
    )


def _month_shift(year: int, month: int, delta_months: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta_months
    new_year, new_month_zero = divmod(total, 12)
    return new_year, new_month_zero + 1


def _month_label(year: int, month: int) -> str:
    return date(year, month, 1).strftime("%b %Y")


def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _match_member_in_text(member: dict[str, Any], text: str) -> bool:
    full = str(member.get("name") or "").strip().lower()
    first = full.split()[0] if full else ""
    username = str(member.get("username") or "").strip().lower()
    for token in (full, first, username):
        if len(token) >= 2 and re.search(rf"\b{re.escape(token)}\b", text, re.IGNORECASE):
            return True
    return False


def _find_mentioned_members(member_rows: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    seen: set[int] = set()
    for m in member_rows:
        if m["id"] not in seen and _match_member_in_text(m, text):
            matched.append(m)
            seen.add(m["id"])
    return matched


def _expense_matches_topic(exp: Expense, topic_key: str) -> bool:
    _, keywords = _BILL_TOPICS[topic_key]
    hay = f"{exp.title} {exp.description or ''} {exp.category}".lower()
    return any(kw in hay for kw in keywords)


def _detect_topic_in_text(lower: str) -> str | None:
    for key, (_, keywords) in _BILL_TOPICS.items():
        if any(re.search(rf"\b{re.escape(kw)}\b", lower) for kw in keywords):
            return key
    return None


def _detect_category_in_text(lower: str) -> str | None:
    for alias, canonical in _CATEGORY_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", lower):
            return canonical
    return None


def _extract_numbers(text: str) -> list[float]:
    cleaned = text.replace(",", "")
    nums: list[float] = []
    for m in re.finditer(r"(?<![A-Za-z0-9.])([0-9]+(?:\.[0-9]{1,2})?)", cleaned):
        try:
            nums.append(float(m.group(1)))
        except ValueError:
            pass
    return nums


def _extract_rupee_amount(text: str) -> float | None:
    cleaned = text.replace(",", "")
    m = re.search(r"(?:₹|rs\.?|inr)\s*([0-9]+(?:\.[0-9]{1,2})?)", cleaned, re.IGNORECASE)
    if m:
        return float(m.group(1))
    m2 = re.search(r"\b([0-9]+(?:\.[0-9]{1,2})?)\s*(?:rs\.?|inr|rupees?|rupaye|ka|ki|ke)\b", cleaned, re.IGNORECASE)
    if m2:
        return float(m2.group(1))
    return None


def _simplify_debts(net_map: dict[int, float], name_map: dict[int, str]) -> list[dict[str, Any]]:
    debtors = [{"id": uid, "amount": -bal} for uid, bal in net_map.items() if bal < -0.01]
    creditors = [{"id": uid, "amount": bal} for uid, bal in net_map.items() if bal > 0.01]
    debtors.sort(key=lambda x: x["amount"], reverse=True)
    creditors.sort(key=lambda x: x["amount"], reverse=True)
    txns: list[dict[str, Any]] = []
    di, ci = 0, 0
    while di < len(debtors) and ci < len(creditors):
        d = debtors[di]
        c = creditors[ci]
        amt = round(min(d["amount"], c["amount"]), 2)
        if amt >= 0.01:
            txns.append({
                "from_id": d["id"],
                "from_name": name_map.get(d["id"], f"User {d['id']}"),
                "to_id": c["id"],
                "to_name": name_map.get(c["id"], f"User {c['id']}"),
                "amount": amt,
            })
        d["amount"] = round(d["amount"] - amt, 2)
        c["amount"] = round(c["amount"] - amt, 2)
        if d["amount"] < 0.01:
            di += 1
        if c["amount"] < 0.01:
            ci += 1
    return txns


def build_room_financial_context(
    *,
    room: Room | None,
    member_rows: list[dict[str, Any]],
    all_expenses: list[Expense],
    balances: Any,
    settlements: list[Settlement],
    current_user: User,
    today: date | None = None,
) -> dict[str, Any]:
    today = today or date.today()
    yesterday = today - timedelta(days=1)
    week_start = today - timedelta(days=6)
    prev_week_start = today - timedelta(days=13)
    prev_week_end = today - timedelta(days=7)

    cur_ym = (today.year, today.month)
    last_ym = _month_shift(today.year, today.month, -1)

    month_exps = [e for e in all_expenses if (e.expense_date.year, e.expense_date.month) == cur_ym]
    last_month_exps = [e for e in all_expenses if (e.expense_date.year, e.expense_date.month) == last_ym]
    week_exps = [e for e in all_expenses if week_start <= e.expense_date <= today]
    prev_week_exps = [e for e in all_expenses if prev_week_start <= e.expense_date <= prev_week_end]
    today_exps = [e for e in all_expenses if e.expense_date == today]
    yesterday_exps = [e for e in all_expenses if e.expense_date == yesterday]

    month_total = round(sum(float(e.amount) for e in month_exps), 2)
    last_month_total = round(sum(float(e.amount) for e in last_month_exps), 2)
    week_total = round(sum(float(e.amount) for e in week_exps), 2)
    prev_week_total = round(sum(float(e.amount) for e in prev_week_exps), 2)
    today_total = round(sum(float(e.amount) for e in today_exps), 2)
    yesterday_total = round(sum(float(e.amount) for e in yesterday_exps), 2)

    def cat_map(exps: list[Expense]) -> dict[str, float]:
        out: dict[str, float] = {}
        for e in exps:
            out[e.category] = round(out.get(e.category, 0.0) + float(e.amount), 2)
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    cats_all = cat_map(all_expenses)
    cats_month = cat_map(month_exps)
    cats_last_month = cat_map(last_month_exps)

    # Last 6 months series (oldest -> newest)
    months_6: list[dict[str, Any]] = []
    for offset in range(-5, 1):
        y, m = _month_shift(today.year, today.month, offset)
        exps = [e for e in all_expenses if (e.expense_date.year, e.expense_date.month) == (y, m)]
        tot = round(sum(float(e.amount) for e in exps), 2)
        cm = cat_map(exps)
        top_c = next(iter(cm.items()), (None, 0.0))
        months_6.append({
            "year": y,
            "month": m,
            "label": _month_label(y, m),
            "total": tot,
            "count": len(exps),
            "categories": cm,
            "top_category": top_c[0],
        })

    # Per-member personal & payment metrics
    personal_paid: dict[int, float] = {m["id"]: 0.0 for m in member_rows}
    personal_share_month: dict[int, float] = {m["id"]: 0.0 for m in member_rows}
    personal_paid_month: dict[int, float] = {m["id"]: 0.0 for m in member_rows}
    personal_only_total: dict[int, float] = {m["id"]: 0.0 for m in member_rows}
    personal_only_count: dict[int, int] = {m["id"]: 0 for m in member_rows}
    paid_counts: dict[int, int] = {m["id"]: 0 for m in member_rows}

    for exp in all_expenses:
        pid = exp.paid_by_id
        paid_counts[pid] = paid_counts.get(pid, 0) + 1
        personal_paid[pid] = personal_paid.get(pid, 0.0) + float(exp.amount)
        is_cur_month = (exp.expense_date.year, exp.expense_date.month) == cur_ym
        if is_cur_month:
            personal_paid_month[pid] = personal_paid_month.get(pid, 0.0) + float(exp.amount)
        split_ids = [s.user_id for s in exp.splits]
        if len(split_ids) == 1:
            uid = split_ids[0]
            personal_only_total[uid] = personal_only_total.get(uid, 0.0) + float(exp.amount)
            personal_only_count[uid] = personal_only_count.get(uid, 0) + 1
        if is_cur_month:
            for s in exp.splits:
                personal_share_month[s.user_id] = personal_share_month.get(s.user_id, 0.0) + float(s.share_amount)

    # Duplicate candidates
    duplicates: list[tuple[Expense, Expense]] = []
    sorted_exps = sorted(all_expenses, key=lambda e: (e.expense_date, e.id))
    for i in range(len(sorted_exps)):
        a = sorted_exps[i]
        na = _norm(a.title)
        for j in range(i + 1, len(sorted_exps)):
            b = sorted_exps[j]
            if (b.expense_date - a.expense_date).days > 2:
                break
            if abs(float(a.amount) - float(b.amount)) <= 1.0:
                nb = _norm(b.title)
                if na and nb and (na == nb or na in nb or nb in na):
                    duplicates.append((a, b))

    # Unusual spending / anomaly detection
    anomalies: list[dict[str, Any]] = []
    if len(all_expenses) >= 4:
        amounts = [float(e.amount) for e in all_expenses]
        mean_amt = sum(amounts) / len(amounts)
        var = sum((x - mean_amt) ** 2 for x in amounts) / len(amounts)
        std_amt = math.sqrt(var)
        cat_avgs: dict[str, float] = {}
        cat_counts: dict[str, int] = {}
        for e in all_expenses:
            cat_avgs[e.category] = cat_avgs.get(e.category, 0.0) + float(e.amount)
            cat_counts[e.category] = cat_counts.get(e.category, 0) + 1
        for k in cat_avgs:
            cat_avgs[k] /= max(1, cat_counts[k])

        for e in all_expenses:
            amt = float(e.amount)
            c_avg = cat_avgs.get(e.category, mean_amt)
            # Exclude Rent from simple amount outlier unless > 2x rent avg
            if e.category == "Rent" and cat_counts.get("Rent", 0) <= 1:
                continue
            threshold = max(mean_amt + 1.5 * std_amt, c_avg * 2.2)
            if amt > threshold and amt >= 500:
                anomalies.append({
                    "expense": e,
                    "reason": f"₹{amt:.0f} vs category avg ₹{c_avg:.0f}",
                })

    # Recurring bills analysis
    recurring_bills: dict[str, dict[str, Any]] = {}
    for key, (label, _) in _BILL_TOPICS.items():
        matched = [e for e in all_expenses if _expense_matches_topic(e, key)]
        if not matched:
            continue
        matched_sorted = sorted(matched, key=lambda e: (e.expense_date, e.id), reverse=True)
        latest = matched_sorted[0]
        cur_m_bills = [e for e in matched_sorted if (e.expense_date.year, e.expense_date.month) == cur_ym]
        last_m_bills = [e for e in matched_sorted if (e.expense_date.year, e.expense_date.month) == last_ym]
        avg_days = round(sum(e.expense_date.day for e in matched_sorted[:6]) / min(6, len(matched_sorted)))
        days_in_cur_month = calendar.monthrange(today.year, today.month)[1]
        due_day = min(max(1, avg_days), days_in_cur_month)
        due_date = date(today.year, today.month, due_day)
        if cur_m_bills or due_date < today:
            ny, nm = _month_shift(today.year, today.month, 1)
            due_date = date(ny, nm, min(due_day, calendar.monthrange(ny, nm)[1]))
        recurring_bills[key] = {
            "label": label,
            "all": matched_sorted,
            "latest": latest,
            "avg_amount": round(sum(float(e.amount) for e in matched_sorted) / len(matched_sorted), 2),
            "current_month": cur_m_bills,
            "last_month": last_m_bills,
            "paid_this_month": len(cur_m_bills) > 0,
            "next_due_date": due_date,
        }

    # Budget configuration & smart suggestions
    monthly_budget = float(room.monthly_budget) if room and room.monthly_budget else None
    category_budgets = parse_category_budgets(room.category_budgets_json) if room else {}

    non_zero_months = [m["total"] for m in months_6[:-1] if m["total"] > 0]
    if non_zero_months:
        avg_past = sum(non_zero_months) / len(non_zero_months)
        suggested_budget = round(max(avg_past * 1.05, month_total) / 100.0) * 100.0
    elif month_total > 0:
        days_elapsed = max(1, today.day)
        days_in_m = calendar.monthrange(today.year, today.month)[1]
        fixed = sum(float(e.amount) for e in month_exps if e.category in {"Rent", "Utilities"})
        variable = max(0.0, month_total - fixed)
        projected = fixed + (variable / days_elapsed) * days_in_m
        suggested_budget = max(1000.0, round(projected * 1.05 / 100.0) * 100.0)
    else:
        suggested_budget = max(5000.0, len(member_rows) * 5000.0)

    verified_settlements = [s for s in settlements if s.is_verified or getattr(s, "status", "PENDING") == "APPROVED"]
    denied_settlements = [s for s in settlements if getattr(s, "status", "PENDING") == "DENIED"]
    pending_settlements = [
        s
        for s in settlements
        if not s.is_verified and getattr(s, "status", "PENDING") != "DENIED"
    ]

    return {
        "today": today,
        "yesterday": yesterday,
        "cur_ym": cur_ym,
        "last_ym": last_ym,
        "days_in_month": calendar.monthrange(today.year, today.month)[1],
        "days_elapsed": today.day,
        "days_remaining": calendar.monthrange(today.year, today.month)[1] - today.day,
        "month_exps": month_exps,
        "last_month_exps": last_month_exps,
        "week_exps": week_exps,
        "prev_week_exps": prev_week_exps,
        "today_exps": today_exps,
        "yesterday_exps": yesterday_exps,
        "month_total": month_total,
        "last_month_total": last_month_total,
        "week_total": week_total,
        "prev_week_total": prev_week_total,
        "today_total": today_total,
        "yesterday_total": yesterday_total,
        "cats_all": cats_all,
        "cats_month": cats_month,
        "cats_last_month": cats_last_month,
        "months_6": months_6,
        "personal_paid_month": personal_paid_month,
        "personal_share_month": personal_share_month,
        "personal_only_total": personal_only_total,
        "personal_only_count": personal_only_count,
        "paid_counts": paid_counts,
        "duplicates": duplicates,
        "anomalies": anomalies,
        "recurring_bills": recurring_bills,
        "monthly_budget": monthly_budget,
        "category_budgets": category_budgets,
        "suggested_budget": suggested_budget,
        "verified_settlements": verified_settlements,
        "denied_settlements": denied_settlements,
        "pending_settlements": pending_settlements,
        "member_rows": member_rows,
        "all_expenses": all_expenses,
        "balances": balances,
        "settlements": settlements,
        "current_user": current_user,
    }


def build_gemini_context_block(ctx: dict[str, Any]) -> str:
    today: date = ctx["today"]
    balances = ctx["balances"]
    member_rows = ctx["member_rows"]
    cur_user: User = ctx["current_user"]

    months_line = " | ".join(
        f"{m['label']}: ₹{m['total']:.0f} ({m['count']})" for m in ctx["months_6"]
    )
    budget_val = ctx["monthly_budget"]
    budget_line = (
        f"Configured monthly budget: ₹{budget_val:.0f} "
        f"(used ₹{ctx['month_total']:.0f} = {ctx['month_total'] / budget_val * 100:.1f}%, "
        f"remaining ₹{budget_val - ctx['month_total']:.0f})"
        if budget_val and budget_val > 0
        else f"Monthly budget: not set yet (suggested baseline: ₹{ctx['suggested_budget']:.0f})"
    )
    if ctx["category_budgets"]:
        cat_b_str = ", ".join(f"{k}=₹{v:.0f}" for k, v in ctx["category_budgets"].items())
        budget_line += f" | Category budgets: {cat_b_str}"

    bills_lines = []
    for key, b in ctx["recurring_bills"].items():
        latest: Expense = b["latest"]
        bills_lines.append(
            f"- {b['label']}: latest ₹{latest.amount:.0f} on {latest.expense_date.isoformat()} "
            f"(paid by {latest.payer.full_name if latest.payer else latest.paid_by_id}), "
            f"avg ₹{b['avg_amount']:.0f}, paid_this_month={b['paid_this_month']}, "
            f"est_next_due={b['next_due_date'].isoformat()}"
        )
    bills_block = "\n".join(bills_lines) or "(none detected)"

    pending_settle_lines = "\n".join(
        f"- {s.payer.full_name if s.payer else s.payer_id} -> {s.receiver.full_name if s.receiver else s.receiver_id}: ₹{s.amount:.2f} (awaiting receiver approval, {s.settled_at.date().isoformat()})"
        for s in ctx["pending_settlements"][:10]
    ) or "(none)"
    verified_settle_lines = "\n".join(
        f"- {s.payer.full_name if s.payer else s.payer_id} -> {s.receiver.full_name if s.receiver else s.receiver_id}: ₹{s.amount:.2f} (verified, {s.settled_at.date().isoformat()})"
        for s in ctx["verified_settlements"][:10]
    ) or "(none)"

    dup_lines = "\n".join(
        f"- '{a.title}' ₹{a.amount:.0f} ({a.expense_date}) vs '{b.title}' ₹{b.amount:.0f} ({b.expense_date})"
        for a, b in ctx["duplicates"][:5]
    ) or "(none)"
    anom_lines = "\n".join(
        f"- '{item['expense'].title}' ₹{item['expense'].amount:.0f} on {item['expense'].expense_date} ({item['reason']})"
        for item in ctx["anomalies"][:5]
    ) or "(none)"

    my_m_paid = ctx["personal_paid_month"].get(cur_user.id, 0.0)
    my_m_share = ctx["personal_share_month"].get(cur_user.id, 0.0)
    my_only_tot = ctx["personal_only_total"].get(cur_user.id, 0.0)
    my_only_cnt = ctx["personal_only_count"].get(cur_user.id, 0)

    recent_splits = "\n".join(
        f"- id={e.id}, title={e.title}, amount=₹{e.amount:.2f}, cat={e.category}, "
        f"date={e.expense_date.isoformat()}, paid_by={e.payer.full_name if e.payer else e.paid_by_id}, "
        f"splits=[{', '.join(f'{s.user.full_name if s.user else s.user_id}:₹{s.share_amount:.0f}' for s in e.splits)}]"
        for e in ctx["all_expenses"][:25]
    ) or "(none)"

    return (
        f"Today: {today.isoformat()} (day {ctx['days_elapsed']} of {ctx['days_in_month']}, {ctx['days_remaining']} days left)\n"
        f"Room size: {len(member_rows)} active members\n"
        f"Current user month stats: paid=₹{my_m_paid:.2f}, share=₹{my_m_share:.2f}, personal-only={my_only_cnt} expenses (₹{my_only_tot:.2f})\n"
        f"Time windows: today=₹{ctx['today_total']:.2f} ({len(ctx['today_exps'])}), "
        f"yesterday=₹{ctx['yesterday_total']:.2f} ({len(ctx['yesterday_exps'])}), "
        f"last_7_days=₹{ctx['week_total']:.2f} ({len(ctx['week_exps'])}), "
        f"prev_7_days=₹{ctx['prev_week_total']:.2f}, "
        f"this_month=₹{ctx['month_total']:.2f} ({len(ctx['month_exps'])}), "
        f"last_month=₹{ctx['last_month_total']:.2f} ({len(ctx['last_month_exps'])})\n"
        f"6-month series: {months_line}\n"
        f"This month categories: {', '.join(f'{k}=₹{v:.0f}' for k, v in ctx['cats_month'].items()) or '(none)'}\n"
        f"Last month categories: {', '.join(f'{k}=₹{v:.0f}' for k, v in ctx['cats_last_month'].items()) or '(none)'}\n"
        f"Budget: {budget_line}\n"
        f"Recurring bills:\n{bills_block}\n"
        f"Pending (unverified) settlements:\n{pending_settle_lines}\n"
        f"Recent verified settlements:\n{verified_settle_lines}\n"
        f"Potential duplicate expenses:\n{dup_lines}\n"
        f"Unusual/outlier expenses:\n{anom_lines}\n"
        f"Recent expenses with splits:\n{recent_splits}"
    )


def handle_structured_or_local_query(
    *,
    request: AiChatRequest,
    ctx: dict[str, Any],
    force_rules_fallback: bool = False,
) -> AiChatResponse | None:
    """Handle deterministic actions, math calculators, simulations, and (when offline/no-Gemini) full Q&A.

    When ``force_rules_fallback`` is False (Gemini available), returns a response ONLY for
    structured commands/actions (delete, recategorize, set budget, mark payment, export, reminder)
    or exact pending-action follow-ups so Gemini can answer general conversational queries freely.
    When ``force_rules_fallback`` is True, handles ALL 100+ supported questions deterministically.
    """
    msg = request.message.strip()
    lower = msg.lower()
    is_hindi = prefers_hindi(msg, request.language)
    cur_user: User = ctx["current_user"]
    all_expenses: list[Expense] = ctx["all_expenses"]
    member_rows: list[dict[str, Any]] = ctx["member_rows"]
    balances = ctx["balances"]

    # ── 1. Natural Language Commands / Actions (always deterministic) ──────────
    # 1a. Delete last transaction (Q84)
    if re.search(
        r"\b(?:delete|remove|hatao|hata\s+do|mitao)\b.*\b(?:last|aakhri|akhri|latest|recent)\b|"
        r"\b(?:last|aakhri|akhri|latest)\b.*\b(?:transaction|expense|entry|kharch)\b.*\b(?:delete|remove|hatao|hata\s+do)\b",
        lower,
    ):
        if not all_expenses:
            return AiChatResponse(
                reply="कोई खर्च मौजूद नहीं है जिसे हटाया जा सके।" if is_hindi else "There are no expenses in this room to delete.",
                intent="answer",
                provider="rules",
            )
        target = all_expenses[0]
        if target.paid_by_id != cur_user.id:
            payer_name = target.payer.full_name if target.payer else "the payer"
            return AiChatResponse(
                reply=(
                    f"आख़िरी खर्च '{target.title}' (₹{target.amount:.0f}) {payer_name} ने पे किया था, इसलिए केवल वही इसे डिलीट कर सकते हैं।"
                    if is_hindi
                    else f"The last expense '{target.title}' (₹{target.amount:.0f}) was paid by {payer_name}. Only the payer can delete it."
                ),
                intent="answer",
                provider="rules",
            )
        summary = f"Delete '{target.title}' (₹{target.amount:.2f}, {target.category}, {target.expense_date.isoformat()})"
        return AiChatResponse(
            reply=(
                f"क्या आप यह आख़िरी खर्च डिलीट करना चाहते हैं?\n• {target.title} — ₹{target.amount:.2f} ({target.expense_date.isoformat()})\nकन्फर्म करने के लिए 'Confirm' दबाएँ या 'haan' लिखें।"
                if is_hindi
                else f"Confirm deleting your last expense?\n• {target.title} — ₹{target.amount:.2f} ({target.expense_date.isoformat()})\nTap Confirm or reply 'yes'."
            ),
            intent="confirm_action",
            pending_action=AiPendingAction(
                action_type="delete_expense",
                target_id=target.id,
                summary=summary,
                payload={"expense_id": target.id, "title": target.title, "amount": float(target.amount)},
            ),
            provider="rules",
        )

    # 1b. Move / recategorize expense (Q85)
    if re.search(r"\b(?:move|shift|recategorize|category\s+change|change\s+category|bhejo|daal\s+do|kar\s+do)\b", lower) and re.search(
        r"\b(?:category|groceries|grocery|food|dining|utilities|rent|household|snacks|vegetables|other)\b",
        lower,
    ):
        target_cat = None
        to_match = re.search(
            r"\b(?:to|into|in|mein|me)\s+(groceries|grocery|vegetables|vegetable|food\s*&?\s*dining|food|dining|utilities|utility|rent|household|snacks|snack|other)\b",
            lower,
        )
        if to_match:
            target_cat = _CATEGORY_ALIASES.get(to_match.group(1).strip())
        if not target_cat:
            # Look after "category"
            for alias, canonical in _CATEGORY_ALIASES.items():
                if re.search(rf"\b{re.escape(alias)}\s+category\b", lower):
                    target_cat = canonical
                    break
        if target_cat and all_expenses:
            amt = _extract_rupee_amount(msg)
            nums = _extract_numbers(msg)
            if amt is None and nums:
                amt = nums[0]
            candidates = all_expenses
            if amt is not None:
                amt_matches = [e for e in candidates if abs(float(e.amount) - amt) <= 1.0]
                if amt_matches:
                    candidates = amt_matches
            # Filter by source category/keyword if mentioned before "ko"/"to"
            src_part = re.split(r"\b(?:ko|to|into)\b", lower)[0]
            src_cat = _detect_category_in_text(src_part)
            if src_cat and src_cat != target_cat:
                cat_matches = [e for e in candidates if e.category == src_cat]
                if cat_matches:
                    candidates = cat_matches
            target = candidates[0]
            is_creator = room_creator_id(target) == cur_user.id
            if target.paid_by_id != cur_user.id and not is_creator:
                return AiChatResponse(
                    reply=(
                        f"'{target.title}' (₹{target.amount:.0f}) को केवल पेयर या रूम क्रिएटर एडिट कर सकते हैं।"
                        if is_hindi
                        else f"Only the payer or room creator can move '{target.title}' (₹{target.amount:.0f}) to {target_cat}."
                    ),
                    intent="answer",
                    provider="rules",
                )
            summary = f"Move '{target.title}' (₹{target.amount:.0f}) from {target.category} → {target_cat}"
            return AiChatResponse(
                reply=(
                    f"क्या आप '{target.title}' (₹{target.amount:.0f}) को {target.category} से {target_cat} में मूव करना चाहते हैं? कन्फर्म करने के लिए 'Confirm' दबाएँ।"
                    if is_hindi
                    else f"Confirm moving '{target.title}' (₹{target.amount:.0f}) from {target.category} to {target_cat}?"
                ),
                intent="confirm_action",
                pending_action=AiPendingAction(
                    action_type="update_expense",
                    target_id=target.id,
                    summary=summary,
                    payload={"expense_id": target.id, "category": target_cat},
                ),
                provider="rules",
            )

    # 1c. Set / update budget command ("monthly budget 15000 set karo", "grocery budget 4000 rakh do")
    if re.search(r"\b(?:set|update|fix|rakh|rakhna|rakho|karo|kar\s*do)\b", lower) and re.search(r"\bbudget\b", lower):
        amt = _extract_rupee_amount(msg)
        if amt is None:
            nums = _extract_numbers(msg)
            amt = next((n for n in nums if n >= 100), None)
        if amt is not None and amt > 0:
            cat = _detect_category_in_text(lower)
            payload: dict[str, Any] = (
                {"category_budgets": {cat: round(amt, 2)}} if cat else {"monthly_budget": round(amt, 2)}
            )
            label = f"{cat} budget" if cat else "Monthly room budget"
            return AiChatResponse(
                reply=(
                    f"{label} ₹{amt:,.0f} सेट करने के लिए कन्फर्म करें।"
                    if is_hindi
                    else f"Confirm setting {label} to ₹{amt:,.0f}?"
                ),
                intent="confirm_action",
                pending_action=AiPendingAction(
                    action_type="set_budget",
                    summary=f"Set {label} to ₹{amt:,.0f}",
                    payload=payload,
                ),
                provider="rules",
            )

    # 1d. Mark payment received / record settlement (Q86)
    if re.search(
        r"\b(?:payment\s+received|received\s+mark|mark.*(?:paid|received|settled)|verify\s+payment|settlement\s+mark|paisa\s+mil\s+gaya|paise\s+mil\s+gaye)\b",
        lower,
    ):
        mentioned = _find_mentioned_members(member_rows, msg)
        other = next((m for m in mentioned if m["id"] != cur_user.id), None)
        amt = _extract_rupee_amount(msg)
        if amt is None:
            nums = _extract_numbers(msg)
            amt = nums[0] if nums else None
        if other is not None:
            # Check if there is a pending unverified settlement from `other` to current user
            pending_match = next(
                (
                    s for s in ctx["pending_settlements"]
                    if s.payer_id == other["id"] and s.receiver_id == cur_user.id
                    and (amt is None or abs(float(s.amount) - amt) <= 1.0)
                ),
                None,
            )
            if pending_match is not None:
                return AiChatResponse(
                    reply=(
                        f"{other['name']} से ₹{pending_match.amount:.2f} की पेंडिंग पेमेंट को verified मार्क करें?"
                        if is_hindi
                        else f"Verify pending settlement of ₹{pending_match.amount:.2f} from {other['name']}?"
                    ),
                    intent="confirm_action",
                    pending_action=AiPendingAction(
                        action_type="verify_settlement",
                        target_id=pending_match.id,
                        summary=f"Verify ₹{pending_match.amount:.2f} received from {other['name']}",
                        payload={"settlement_id": pending_match.id},
                    ),
                    provider="rules",
                )
            if amt is not None and amt > 0:
                # Direction: "Aman ko ₹300 payment received mark karo" / "Aman paid me 300" vs "I paid Aman 300"
                self_paid = bool(re.search(r"\b(?:maine|i\s+paid|paid\s+to\s+\w+|ko\s+diya)\b", lower))
                if self_paid:
                    return AiChatResponse(
                        reply=(
                            f"{other['name']} को ₹{amt:.2f} सेटलमेंट पेमेंट रिकॉर्ड करें?"
                            if is_hindi
                            else f"Record settlement payment of ₹{amt:.2f} to {other['name']}?"
                        ),
                        intent="confirm_action",
                        pending_action=AiPendingAction(
                            action_type="record_settlement",
                            summary=f"Record ₹{amt:.2f} paid to {other['name']}",
                            payload={"receiver_id": other["id"], "amount": round(amt, 2), "notes": "Recorded via AI Chat"},
                        ),
                        provider="rules",
                    )
                # Current user is marking that `other` paid them -> verify or explain
                return AiChatResponse(
                    reply=(
                        f"{other['name']} की तरफ़ से कोई अनवेरिफाइड ₹{amt:.0f} सेटलमेंट रिक्वेस्ट अभी नहीं मिली। "
                        f"जब {other['name']} Balances टैब से 'Settle' दर्ज करेंगे, आप उसे तुरंत Verify कर सकते हैं (या अगर आपने {other['name']} को पे किया है तो 'I paid {other['name']} ₹{amt:.0f}' बोलें)।"
                        if is_hindi
                        else f"No pending settlement request of ₹{amt:.0f} from {other['name']} was found yet. "
                        f"Once {other['name']} submits it in the Balances tab, you can approve it here — or if you paid {other['name']}, say 'Mark ₹{amt:.0f} paid to {other['name']}'."
                    ),
                    intent="answer",
                    provider="rules",
                )

    # 1e. Export month / room expenses (Q87)
    if re.search(r"\b(?:export|csv|download\s+expenses|excel|sheet)\b", lower):
        target_exps = ctx["last_month_exps"] if re.search(r"\blast\s+month|pichhle\s+mahine\b", lower) else (
            ctx["month_exps"] if re.search(r"\bthis\s+month|is\s+month|iss\s+mahine\b", lower) else all_expenses
        )
        csv_text = _build_expenses_csv(target_exps)
        total = sum(float(e.amount) for e in target_exps)
        preview = "\n".join(
            f"• {e.expense_date.isoformat()} | {e.title} | ₹{e.amount:.0f} | {e.category} | {e.payer.full_name if e.payer else e.paid_by_id}"
            for e in target_exps[:8]
        ) or "(No expenses in this period)"
        return AiChatResponse(
            reply=(
                f"एक्सपोर्ट तैयार है ({len(target_exps)} खर्च, कुल ₹{total:,.2f}):\n{preview}\n\nनीचे Export/Copy बटन से CSV सेव या शेयर करें।"
                if is_hindi
                else f"Export ready ({len(target_exps)} expenses, total ₹{total:,.2f}):\n{preview}\n\nUse the Copy / Export CSV button below."
            ),
            intent="answer",
            export_data=csv_text,
            provider="rules",
        )

    # 1f. Payment reminder generator (Q88)
    if re.search(r"\b(?:reminder|remind|yaad\s+dila|message\s+bhej|bhejo)\b", lower):
        mentioned = _find_mentioned_members(member_rows, msg)
        target_m = next((m for m in mentioned if m["id"] != cur_user.id), None)
        settlements_due = balances.suggested_settlements
        if target_m is not None:
            due = next(
                (s for s in settlements_due if s.from_user.id == target_m["id"] and s.to_user.id == cur_user.id),
                None,
            ) or next((s for s in settlements_due if s.from_user.id == target_m["id"]), None)
            if due is None:
                return AiChatResponse(
                    reply=(
                        f"{target_m['name']} पर अभी कोई पेंडिंग पेमेंट नहीं है।"
                        if is_hindi
                        else f"{target_m['name']} has no pending payment right now."
                    ),
                    intent="answer",
                    provider="rules",
                )
            upi_note = f" (UPI: {cur_user.upi_id})" if getattr(cur_user, "upi_id", None) and due.to_user.id == cur_user.id else ""
            share_msg = (
                f"Hi {due.from_user.full_name.split()[0]}, gentle reminder from RoomieSplit: "
                f"₹{due.amount:.2f} is pending to {due.to_user.full_name}{upi_note}. Please settle when convenient!"
            )
            return AiChatResponse(
                reply=(
                    f"{due.from_user.full_name} के लिए पेमेंट रिमाइंडर तैयार है:\n\"{share_msg}\"\nनीचे Share/Copy बटन से भेज सकते हैं।"
                    if is_hindi
                    else f"Ready-to-send reminder for {due.from_user.full_name}:\n\"{share_msg}\""
                ),
                intent="answer",
                share_text=share_msg,
                provider="rules",
            )
        elif settlements_due:
            lines = [f"• {s.from_user.full_name} → {s.to_user.full_name}: ₹{s.amount:.2f}" for s in settlements_due]
            share_msg = "RoomieSplit Pending Payments:\n" + "\n".join(lines)
            return AiChatResponse(
                reply=f"Pending payment reminders:\n" + "\n".join(lines),
                intent="answer",
                share_text=share_msg,
                provider="rules",
            )

    if not force_rules_fallback:
        return None

    # ── 2. Full Rules Intelligence (100+ Supported Questions) ──────────────────
    # 2a. Help / Supported questions overview
    if re.search(r"\b(kya\s+kya\s+puch|what\s+can\s+you\s+do|capabilities|features|commands)\b", lower):
        return AiChatResponse(
            reply=_help_text(is_hindi),
            intent="answer",
            provider="rules",
        )

    # 2b. What-if simulations & pure math calculators (check before generic balance/expense rules!)
    sim_resp = _handle_simulations_and_calculators(msg=msg, lower=lower, is_hindi=is_hindi, ctx=ctx)
    if sim_resp is not None:
        return sim_resp

    # 2c. Advanced Diagnostics & Forecasts (Q94–Q100, Q80)
    adv_resp = _handle_advanced_diagnostics(msg=msg, lower=lower, is_hindi=is_hindi, ctx=ctx)
    if adv_resp is not None:
        return adv_resp

    # 2d. Smart AI Recommendations (Q71–Q79)
    rec_resp = _handle_recommendations(lower=lower, is_hindi=is_hindi, ctx=ctx)
    if rec_resp is not None:
        return rec_resp

    # 2e. Budget Management (Q41–Q50)
    budget_resp = _handle_budget_queries(lower=lower, is_hindi=is_hindi, ctx=ctx)
    if budget_resp is not None:
        return budget_resp

    # 2f. Bill & Utility Management (Q51–Q60)
    bill_resp = _handle_bill_queries(msg=msg, lower=lower, is_hindi=is_hindi, ctx=ctx)
    if bill_resp is not None:
        return bill_resp

    # 2g. Analytics & Reports (Q61–Q70, Q3, Q6)
    analytics_resp = _handle_analytics_queries(lower=lower, is_hindi=is_hindi, ctx=ctx)
    if analytics_resp is not None:
        return analytics_resp

    # 2h. Settlements & Roommate Balances (Q16, Q17, Q21–Q40)
    bal_resp = _handle_balance_and_settlement_queries(msg=msg, lower=lower, is_hindi=is_hindi, ctx=ctx)
    if bal_resp is not None:
        return bal_resp

    # 2i. Expense Management & Search (Q1–Q10, Q18, Q63, Q89, Q90, item/merchant search)
    exp_resp = _handle_expense_queries(msg=msg, lower=lower, is_hindi=is_hindi, ctx=ctx)
    if exp_resp is not None:
        return exp_resp

    return None


def room_creator_id(expense: Expense) -> int | None:
    try:
        return expense.room.created_by_id if expense.room else None
    except Exception:
        return None


def _build_expenses_csv(expenses: list[Expense]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Date", "Title", "Category", "Amount", "Paid By", "Split Count", "Description"])
    for e in expenses:
        writer.writerow([
            e.id,
            e.expense_date.isoformat(),
            e.title,
            e.category,
            f"{float(e.amount):.2f}",
            e.payer.full_name if e.payer else e.paid_by_id,
            len(e.splits),
            e.description or "",
        ])
    return buf.getvalue()


def _help_text(is_hindi: bool) -> str:
    if is_hindi:
        return (
            "मैं ये सभी काम कर सकता हूँ:\n"
            "• खर्च जोड़ना/एडिट/डिलीट: 'Aaj ₹250 grocery add karo', 'Last transaction delete karo'\n"
            "• स्प्लिट कैलकुलेटर: '₹2000 4 logon mein split karo, ek ka double', 'Percentage se divide karo'\n"
            "• बैलेंस और सेटलमेंट: 'Kisko kitna dena hai?', 'Minimum transactions?', 'Agar Rahul ko ₹500 doon toh?'\n"
            "• बजट और बिल्स: 'Monthly budget ₹15000 set karo', 'Pending bills?', '3 months electricity compare'\n"
            "• रिपोर्ट व स्मार्ट AI: 'Monthly graph', 'Duplicate detect karo', 'Financial health report', 'Next month predict karo'"
        )
    return (
        "I can help with:\n"
        "• Expenses: 'Add ₹250 grocery today', 'Delete last transaction', 'Last month expenses'\n"
        "• Split Math: 'Split ₹2000 among 4 with one double share', 'Split 50% 30% 20%'\n"
        "• Balances & What-If: 'Who owes whom?', 'Minimum transactions?', 'If I pay Rahul ₹500?'\n"
        "• Budgets & Bills: 'Set monthly budget ₹15000', 'Pending bills?', 'Compare 3 months electricity'\n"
        "• Reports & AI Diagnostics: 'Monthly expense graph', 'Find duplicates', 'Predict next month', 'Financial health report'"
    )


def _handle_simulations_and_calculators(
    *,
    msg: str,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    member_rows = ctx["member_rows"]
    n_members = max(1, len(member_rows))
    balances = ctx["balances"]
    cur_user: User = ctx["current_user"]

    # Q28 / Q35: What-if payment between user and a roommate
    if re.search(r"\b(?:agar|if)\b", lower) and re.search(
        r"\b(?:balance|kya\s+hoga|kya\s+change|hoga|change|bachega)\b", lower
    ) and not re.search(r"\b(?:rent|roommate|chhod|leave|add|save|daily)\b", lower):
        mentioned = _find_mentioned_members(member_rows, msg)
        other = next((m for m in mentioned if m["id"] != cur_user.id), None)
        amt = _extract_rupee_amount(msg) or (next(iter(_extract_numbers(msg)), None))
        if other is not None and amt is not None and amt > 0:
            net_map = {mb.user_id: float(mb.net_balance) for mb in balances.member_balances}
            name_map = {mb.user_id: mb.user.full_name for mb in balances.member_balances}
            cur_my = net_map.get(cur_user.id, 0.0)
            cur_other = net_map.get(other["id"], 0.0)
            # Determine direction: "Aman mujhe pay kar de" vs "main Rahul ko de doon"
            other_pays_me = bool(
                re.search(r"\b(?:mujhe|mujhko|me|to\s+me)\b", lower)
                and not re.search(r"\b(?:main|mai|i)\s+.*\bko\b", lower)
            )
            if other_pays_me:
                new_my = round(cur_my - amt, 2)
                new_other = round(cur_other + amt, 2)
                action_desc = f"{other['name']} pays you ₹{amt:.2f}"
            else:
                new_my = round(cur_my + amt, 2)
                new_other = round(cur_other - amt, 2)
                action_desc = f"You pay {other['name']} ₹{amt:.2f}"
            net_map[cur_user.id] = new_my
            net_map[other["id"]] = new_other
            new_txns = _simplify_debts(net_map, name_map)
            txn_text = ", ".join(f"{t['from_name']} → {t['to_name']}: ₹{t['amount']:.0f}" for t in new_txns) or "All settled!"
            return AiChatResponse(
                reply=(
                    f"सिमुलेशन ({action_desc}):\n"
                    f"• आपका बैलेंस: {cur_my:+.2f} → {new_my:+.2f}\n"
                    f"• {other['name']} का बैलेंस: {cur_other:+.2f} → {new_other:+.2f}\n"
                    f"• बचे हुए सेटलमेंट: {txn_text}"
                    if is_hindi
                    else f"Simulation ({action_desc}):\n"
                    f"• Your balance: {cur_my:+.2f} → {new_my:+.2f}\n"
                    f"• {other['name']}: {cur_other:+.2f} → {new_other:+.2f}\n"
                    f"• Remaining settlements: {txn_text}"
                ),
                intent="answer",
                provider="rules",
            )

    # Q91: If one roommate leaves
    if re.search(r"\b(?:chh?o[dr]\s*de|leave|leaves|move\s+out|nikal\s+jaye)\b", lower) and re.search(
        r"\b(?:roommate|member|person|banda|ek|someone)\b", lower
    ):
        base_monthly = ctx["month_total"] or ctx["last_month_total"] or ctx["suggested_budget"]
        if n_members <= 1:
            return AiChatResponse(
                reply="रूम में अभी केवल 1 सदस्य है, इसलिए कम से कम 1 व्यक्ति का खर्च रहेगा।" if is_hindi else "There is only 1 active member in this room right now.",
                intent="answer",
                provider="rules",
            )
        new_n = n_members - 1
        old_share = base_monthly / n_members
        new_share = base_monthly / new_n
        diff = new_share - old_share
        pct = (diff / old_share * 100) if old_share else 0.0
        return AiChatResponse(
            reply=(
                f"अगर 1 रूममेट रूम छोड़ देता है ({n_members} → {new_n} सदस्य):\n"
                f"• पुराने रिकॉर्ड और बैलेंस वही रहेंगे (जाने से पहले पेंडिंग हिसाब सेटल करें)।\n"
                f"• किराया/फिक्स्ड खर्च (~₹{base_monthly:,.0f}/माह मानकर): प्रति व्यक्ति हिस्सा ₹{old_share:,.0f} से बढ़कर ₹{new_share:,.0f} (+₹{diff:,.0f}, +{pct:.1f}%) हो जाएगा।"
                if is_hindi
                else f"If 1 roommate leaves ({n_members} → {new_n} members):\n"
                f"• Past splits and balances remain unchanged (settle pending dues before they leave).\n"
                f"• Shared monthly baseline (~₹{base_monthly:,.0f}): per-person share rises from ₹{old_share:,.0f} to ₹{new_share:,.0f} (+₹{diff:,.0f}, +{pct:.1f}%)."
            ),
            intent="answer",
            provider="rules",
        )

    # Q92: If a new roommate joins
    if re.search(r"\b(?:naya\s+roommate|new\s+roommate|new\s+member|add\s+karne\s+par|join)\b", lower) and re.search(
        r"\b(?:budget|expense|kharch|share|change)\b", lower
    ):
        base_monthly = ctx["monthly_budget"] or ctx["month_total"] or ctx["last_month_total"] or ctx["suggested_budget"]
        fixed = sum(float(e.amount) for e in (ctx["month_exps"] or ctx["last_month_exps"]) if e.category in {"Rent", "Utilities"})
        variable = max(0.0, base_monthly - fixed)
        new_n = n_members + 1
        est_variable_new = variable * (new_n / n_members)
        est_total_new = fixed + est_variable_new
        old_per = base_monthly / n_members
        new_per = est_total_new / new_n
        return AiChatResponse(
            reply=(
                f"नया रूममेट जुड़ने पर ({n_members} → {new_n} सदस्य):\n"
                f"• फिक्स्ड कॉस्ट (Rent/Utilities ~₹{fixed:,.0f}) अब {new_n} लोगों में बंटेगा — प्रति व्यक्ति कम होगा।\n"
                f"• वेरिएबल खर्च (Groceries/Food) लगभग {(new_n / n_members - 1) * 100:.0f}% बढ़ सकता है।\n"
                f"• अनुमानित कुल मासिक बजट: ₹{base_monthly:,.0f} → ₹{est_total_new:,.0f} (प्रति व्यक्ति: ₹{old_per:,.0f} → ₹{new_per:,.0f})।"
                if is_hindi
                else f"Adding 1 new roommate ({n_members} → {new_n} members):\n"
                f"• Fixed costs (Rent/Utilities ~₹{fixed:,.0f}) split across {new_n}, lowering per-person fixed share.\n"
                f"• Variable costs (Groceries/Food) typically scale by +{(new_n / n_members - 1) * 100:.0f}%.\n"
                f"• Estimated monthly budget: ₹{base_monthly:,.0f} → ₹{est_total_new:,.0f} (per person: ₹{old_per:,.0f} → ₹{new_per:,.0f})."
            ),
            intent="answer",
            provider="rules",
        )

    # Q93: Rent increase simulation
    if re.search(r"\brent\b", lower) and re.search(r"\b(?:increase|badh|badhega|hike|zyada)\b", lower):
        delta = _extract_rupee_amount(msg) or (next(iter(_extract_numbers(msg)), None))
        if delta is not None and delta > 0:
            rent_bill = ctx["recurring_bills"].get("rent")
            old_rent = float(rent_bill["latest"].amount) if rent_bill else 0.0
            new_rent = old_rent + delta
            extra_per = delta / n_members
            if old_rent > 0:
                old_per = old_rent / n_members
                new_per = new_rent / n_members
                return AiChatResponse(
                    reply=(
                        f"रेंट ₹{delta:,.0f} बढ़ने पर ({n_members} रूममेट्स):\n"
                        f"• पुराना रेंट: ₹{old_rent:,.0f} (₹{old_per:,.2f}/व्यक्ति)\n"
                        f"• नया रेंट: ₹{new_rent:,.0f} (₹{new_per:,.2f}/व्यक्ति)\n"
                        f"• हर किसी का हिस्सा ₹{extra_per:,.2f}/माह बढ़ेगा।"
                        if is_hindi
                        else f"If rent increases by ₹{delta:,.0f} ({n_members} roommates):\n"
                        f"• Current rent: ₹{old_rent:,.0f} (₹{old_per:,.2f}/person)\n"
                        f"• New rent: ₹{new_rent:,.0f} (₹{new_per:,.2f}/person)\n"
                        f"• Each roommate's share rises by ₹{extra_per:,.2f}/month."
                    ),
                    intent="answer",
                    provider="rules",
                )
            return AiChatResponse(
                reply=(
                    f"अभी कोई पिछला रेंट रिकॉर्ड नहीं है, लेकिन ₹{delta:,.0f} बढ़ने पर {n_members} रूममेट्स में हर व्यक्ति का हिस्सा +₹{extra_per:,.2f}/माह बढ़ जाएगा।"
                    if is_hindi
                    else f"No prior rent expense is logged yet, but a ₹{delta:,.0f} hike adds +₹{extra_per:,.2f}/month per person across {n_members} roommates."
                ),
                intent="answer",
                provider="rules",
            )

    # Q46: Daily spend -> monthly projection
    if re.search(r"\bdaily\b|\broz\b|\bhar\s+din\b", lower) and re.search(r"\b(?:kharch|spend|expense|monthly)\b", lower) and not re.search(r"\baverage\b", lower):
        daily = _extract_rupee_amount(msg) or (next(iter(_extract_numbers(msg)), None))
        if daily is not None and daily > 0:
            m30 = daily * 30
            m31 = daily * 31
            yearly = daily * 365
            per_person = m30 / n_members
            return AiChatResponse(
                reply=(
                    f"रोज़ ₹{daily:,.0f} खर्च करने पर:\n"
                    f"• साप्ताहिक (7 दिन): ₹{daily * 7:,.0f}\n"
                    f"• मासिक (30 दिन): ₹{m30:,.0f} (31 दिन: ₹{m31:,.0f})\n"
                    f"• प्रति रूममेट ({n_members} लोग): ₹{per_person:,.2f}/माह\n"
                    f"• सालाना: ₹{yearly:,.0f}"
                    if is_hindi
                    else f"At ₹{daily:,.0f}/day:\n"
                    f"• Weekly (7d): ₹{daily * 7:,.0f}\n"
                    f"• Monthly (30d): ₹{m30:,.0f} (31d: ₹{m31:,.0f})\n"
                    f"• Per roommate ({n_members} members): ₹{per_person:,.2f}/month\n"
                    f"• Yearly: ₹{yearly:,.0f}"
                ),
                intent="answer",
                provider="rules",
            )

    # Q77: Daily savings -> yearly savings projection
    if re.search(r"\bdaily\b|\broz\b|\bhar\s+din\b", lower) and re.search(r"\b(?:save|bacha|bachat|savings)\b", lower):
        daily = _extract_rupee_amount(msg) or (next(iter(_extract_numbers(msg)), None))
        if daily is not None and daily > 0:
            return AiChatResponse(
                reply=(
                    f"रोज़ ₹{daily:,.0f} बचाने पर:\n"
                    f"• मासिक (30 दिन): ₹{daily * 30:,.0f}\n"
                    f"• 6 महीने: ₹{daily * 182:,.0f}\n"
                    f"• सालाना (365 दिन): ₹{daily * 365:,.0f} (और {n_members} लोगों द्वारा अलग-अलग बचाने पर कुल ₹{daily * 365 * n_members:,.0f})!"
                    if is_hindi
                    else f"Saving ₹{daily:,.0f}/day yields:\n"
                    f"• Monthly (30d): ₹{daily * 30:,.0f}\n"
                    f"• 6 months: ₹{daily * 182:,.0f}\n"
                    f"• Yearly (365d): ₹{daily * 365:,.0f} (or ₹{daily * 365 * n_members:,.0f} combined across {n_members} roommates)!"
                ),
                intent="answer",
                provider="rules",
            )

    # Q13: "Agar main ₹500 pay karta hoon toh baaki log kitna denge?"
    if re.search(r"\b(?:agar|if)\b.*\b(?:pay|diya|kharch)\b.*\b(?:baaki|baki|others|rest|kitna\s+denge|owe)\b", lower):
        amt = _extract_rupee_amount(msg) or (next(iter(_extract_numbers(msg)), None))
        if amt is not None and amt > 0:
            per_head = round(amt / n_members, 2)
            others_count = max(0, n_members - 1)
            total_receivable = round(amt - per_head, 2)
            if others_count == 0:
                return AiChatResponse(
                    reply=f"रूम में अभी केवल आप ही हैं, इसलिए पूरा ₹{amt:,.2f} आपका ही शेयर है।" if is_hindi else f"You are the only member in this room, so the full ₹{amt:,.2f} is your share.",
                    intent="answer",
                    provider="rules",
                )
            return AiChatResponse(
                reply=(
                    f"₹{amt:,.2f} को {n_members} रूममेट्स में बराबर बाँटने पर:\n"
                    f"• प्रति व्यक्ति हिस्सा: ₹{per_head:,.2f}\n"
                    f"• बाकी {others_count} रूममेट्स आपको ₹{per_head:,.2f} प्रति व्यक्ति देंगे (कुल वापस मिलने वाले: ₹{total_receivable:,.2f})।"
                    if is_hindi
                    else f"Splitting ₹{amt:,.2f} equally among {n_members} roommates:\n"
                    f"• Per-person share: ₹{per_head:,.2f}\n"
                    f"• Each of the other {others_count} roommate(s) owes you ₹{per_head:,.2f} (total receivable: ₹{total_receivable:,.2f})."
                ),
                intent="answer",
                provider="rules",
            )

    # Q110: Tax / GST / Tip split math
    if re.search(r"\b(?:gst|tax|tip|service\s+charge)\b", lower) and re.search(r"\b(?:split|divide|hisab|share)\b", lower):
        amt = _extract_rupee_amount(msg)
        pct_m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*%", lower)
        tip_m = re.search(r"(?:₹|rs\.?)?\s*([0-9]+(?:\.[0-9]+)?)\s*tip|tip\s*(?:of)?\s*(?:₹|rs\.?)?\s*([0-9]+(?:\.[0-9]+)?)", lower)
        ppl_m = re.search(r"([0-9]+)\s*(?:logon|log|people|persons|roommates|members)", lower)
        if amt:
            gst_pct = float(pct_m.group(1)) if pct_m else 0.0
            tip = float(tip_m.group(1) or tip_m.group(2)) if tip_m else 0.0
            count = int(ppl_m.group(1)) if ppl_m else n_members
            tax_amt = round(amt * gst_pct / 100.0, 2)
            grand = round(amt + tax_amt + tip, 2)
            per = round(grand / max(1, count), 2)
            return AiChatResponse(
                reply=f"Base ₹{amt:.2f} + Tax ₹{tax_amt:.2f} ({gst_pct:.1f}%) + Tip ₹{tip:.2f} = Total ₹{grand:.2f}.\nSplit among {count}: ₹{per:.2f} per person.",
                intent="answer",
                provider="rules",
            )

    # Q20: Percentage split calculator
    if re.search(r"(?:\b(?:percent|percentage|pratishat)\b|%)", lower) and re.search(
        r"\b(?:split|divide|bant|baant|calculate|bill|share)\b", lower
    ):
        pcts = [float(p) for p in re.findall(r"([0-9]+(?:\.[0-9]+)?)\s*%", lower)]
        amt = _extract_rupee_amount(msg)
        if pcts and amt:
            total_pct = sum(pcts)
            if abs(total_pct - 100.0) > 0.5:
                return AiChatResponse(
                    reply=f"Percentages add up to {total_pct:.1f}% instead of 100%. Please adjust them to total 100%.",
                    intent="answer",
                    provider="rules",
                )
            parts = [f"Person {i + 1} ({p:.0f}%): ₹{amt * p / 100:.2f}" for i, p in enumerate(pcts)]
            return AiChatResponse(
                reply=f"Percentage split of ₹{amt:,.2f}:\n" + "\n".join(f"• {line}" for line in parts),
                intent="answer",
                provider="rules",
            )
        return AiChatResponse(
            reply=(
                "परसेंटेज से स्प्लिट करने के लिए राशि और प्रतिशत लिखें, जैसे: '₹1000 ko 50% 30% 20% mein split karo'।"
                if is_hindi
                else "To split by percentage, include the amount and percentages — e.g., 'Split ₹1000 as 50% 30% 20%'."
            ),
            intent="answer",
            provider="rules",
        )

    # Q12: Weighted / Double-share split ("₹2000 ka bill 4 logon mein split karo, lekin ek person ka share double hona chahiye")
    if re.search(r"\b(?:double|twice|duguna|2x|triple|ratio)\b", lower) or re.search(r"\b\d+\s*:\s*\d+\b", lower):
        amt = _extract_rupee_amount(msg) or (next(iter(_extract_numbers(msg)), None))
        if re.search(r"\b\d+\s*:\s*\d+\b", lower) and amt:
            parts_str = re.search(r"\b([0-9]+(?:\s*:\s*[0-9]+)+)\b", lower)
            if parts_str:
                weights = [float(x.strip()) for x in parts_str.group(1).split(":")]
                total_w = sum(weights)
                lines = [f"• Person {i + 1} (weight {w:g}): ₹{amt * w / total_w:.2f}" for i, w in enumerate(weights)]
                return AiChatResponse(
                    reply=f"Ratio {parts_str.group(1)} split of ₹{amt:,.2f}:\n" + "\n".join(lines),
                    intent="answer",
                    provider="rules",
                )
        ppl_m = re.search(r"([0-9]+)\s*(?:logon|log|people|persons|roommates|members)", lower)
        if amt is not None and amt > 0:
            count = int(ppl_m.group(1)) if ppl_m else max(2, n_members)
            mult = 3.0 if re.search(r"\b(?:triple|3x|tiguna)\b", lower) else 2.0
            total_units = (count - 1) + mult
            unit = amt / total_units
            heavy = round(unit * mult, 2)
            regular = round(unit, 2)
            return AiChatResponse(
                reply=(
                    f"₹{amt:,.2f} को {count} लोगों में (1 व्यक्ति {mult:g}x शेयर के साथ) स्प्लिट करने पर:\n"
                    f"• डबल/विशेष शेयर वाला व्यक्ति: ₹{heavy:,.2f}\n"
                    f"• बाकी {count - 1} व्यक्ति: ₹{regular:,.2f} प्रत्येक"
                    if is_hindi
                    else f"Weighted split of ₹{amt:,.2f} among {count} people (1 person at {mult:g}x share):\n"
                    f"• Weighted person: ₹{heavy:,.2f}\n"
                    f"• Other {count - 1} people: ₹{regular:,.2f} each"
                ),
                intent="answer",
                provider="rules",
            )

    # Q11 / Q14 / Q15 / Q19: Equal / Exclude-one / Unequal split calculator
    calc_amt = _extract_rupee_amount(msg)
    is_expense_creation_cmd = bool(
        re.search(r"\b(?:add|record|save|log|pay\s+kiya|paid\s+by)\b", lower)
        or (calc_amt is not None and re.search(r"\bexpense\b", lower))
    )
    if re.search(r"\b(?:split|divide|bant|baant|share\s+calculate)\b", lower) and not is_expense_creation_cmd and not re.search(
        r"\b(?:history|rent|electricity|gas|internet|wifi)\b", lower
    ):
        if re.search(r"\bunequal\b", lower):
            return AiChatResponse(
                reply=(
                    "असमान (Unequal) स्प्लिट के लिए रेशियो, डबल शेयर या परसेंटेज लिखें — जैसे:\n"
                    "• '₹2000 ko 4 logon mein split karo ek ka double'\n"
                    "• '₹1500 ko 2:1:1 mein split karo'\n"
                    "• '₹1000 ko 50% 30% 20% mein divide karo'"
                    if is_hindi
                    else "For an unequal split, specify a ratio, multiplier, or percentages — e.g.:\n"
                    "• 'Split ₹2000 among 4 with one double share'\n"
                    "• 'Split ₹1500 in 2:1:1 ratio'\n"
                    "• 'Split ₹1000 as 50% 30% 20%'"
                ),
                intent="answer",
                provider="rules",
            )
        amt = _extract_rupee_amount(msg)
        ppl_m = re.search(r"([0-9]+)\s*(?:logon|log|people|persons|roommates|members)", lower)
        excl_one = bool(re.search(r"\b(?:exclude|excluding|chhor\s*ke|chhod\s*ke|hata\s*ke)\b", lower))
        mentioned = _find_mentioned_members(member_rows, msg)
        # Q16: If specific roommate names are asked with "share", let balance handler report their shares
        if mentioned and amt is None and not excl_one:
            return None
        if excl_one and amt is None:
            return AiChatResponse(
                reply=(
                    f"किसी एक व्यक्ति को हटाकर ({max(1, n_members - 1)} लोगों में) स्प्लिट करने के लिए राशि या नाम लिखें — जैसे: '₹600 khana bas Rahul ko chhor ke'।"
                    if is_hindi
                    else f"To split excluding someone (among {max(1, n_members - 1)} members), include the amount or excluded name — e.g., 'Dinner ₹600 except Rahul'."
                ),
                intent="answer",
                provider="rules",
            )
        if amt is None and ctx["all_expenses"] and not re.search(r"\bcalculate\b", lower):
            # Q14: "Is expense ko equally divide karo" -> latest expense
            latest = ctx["all_expenses"][0]
            per = round(float(latest.amount) / n_members, 2)
            return AiChatResponse(
                reply=f"Latest expense '{latest.title}' (₹{latest.amount:.2f}) divided equally among {n_members} roommates = ₹{per:.2f} per person.",
                intent="answer",
                provider="rules",
            )
        if amt is not None and amt > 0:
            count = int(ppl_m.group(1)) if ppl_m else n_members
            if excl_one and count > 1 and not ppl_m:
                count -= 1
            per = round(amt / max(1, count), 2)
            return AiChatResponse(
                reply=(
                    f"₹{amt:,.2f} को {count} लोगों में बराबर बाँटने पर प्रति व्यक्ति शेयर: ₹{per:,.2f}।"
                    if is_hindi
                    else f"₹{amt:,.2f} split equally among {count} people = ₹{per:,.2f} per person."
                ),
                intent="answer",
                provider="rules",
            )

    return None


def _handle_advanced_diagnostics(
    *,
    msg: str,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    all_expenses: list[Expense] = ctx["all_expenses"]
    balances = ctx["balances"]
    member_rows = ctx["member_rows"]
    today: date = ctx["today"]

    # Q100 / Q80: Financial health report
    if re.search(r"\b(?:financial\s+health|health\s+report|health\s+analyze|complete.*report)\b", lower):
        return AiChatResponse(
            reply=_build_financial_health_report(ctx, is_hindi=is_hindi),
            intent="answer",
            provider="rules",
        )

    # Q96: Duplicate transactions
    if re.search(r"\b(?:duplicate|duplicates|dobara|double\s+entry|repeated)\b", lower):
        dups = ctx["duplicates"]
        if not dups:
            return AiChatResponse(
                reply="बढ़िया! अभी तक कोई डुप्लिकेट ट्रांजैक्शन नहीं मिला।" if is_hindi else "No potential duplicate transactions detected in this room!",
                intent="answer",
                provider="rules",
            )
        lines = [
            f"• '{a.title}' ₹{a.amount:.0f} ({a.expense_date.isoformat()}) ↔ '{b.title}' ₹{b.amount:.0f} ({b.expense_date.isoformat()})"
            for a, b in dups[:6]
        ]
        return AiChatResponse(
            reply=("संभावित डुप्लिकेट ट्रांजैक्शन:\n" if is_hindi else "Potential duplicate transactions found:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q97: Unusual spending detection
    if re.search(r"\b(?:unusual|anomaly|anomalies|outlier|ajeeb|spike|abnormal)\b", lower):
        anoms = ctx["anomalies"]
        if not anoms:
            return AiChatResponse(
                reply="कोई असामान्य या अचानक बढ़ा हुआ खर्च नहीं मिला — पैटर्न सामान्य है।" if is_hindi else "No unusual spending spikes detected — your expenses look consistent.",
                intent="answer",
                provider="rules",
            )
        lines = [
            f"• {a['expense'].title}: ₹{a['expense'].amount:.0f} ({a['expense'].category}, {a['expense'].expense_date.isoformat()}) — {a['reason']}"
            for a in anoms[:6]
        ]
        return AiChatResponse(
            reply=("असामान्य / ज़्यादा खर्च वाले ट्रांजैक्शन:\n" if is_hindi else "Unusual spending detected:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q95: Financial disputes / imbalance detection
    if re.search(r"\b(?:dispute|disputes|jhagda|unfair|imbalance|conflict)\b", lower):
        issues: list[str] = []
        if ctx["pending_settlements"]:
            issues.append(f"• {len(ctx['pending_settlements'])} settlement(s) awaiting receiver verification.")
        total_paid = sum(float(m.total_paid) for m in balances.member_balances)
        n = max(1, len(balances.member_balances))
        for mb in balances.member_balances:
            pct = (float(mb.total_paid) / total_paid * 100) if total_paid > 0 else 0.0
            if n >= 2 and pct > 65:
                issues.append(f"• Heavy payment imbalance: {mb.user.full_name} paid {pct:.0f}% of all room expenses.")
            if float(mb.net_balance) < -1000:
                issues.append(f"• Large pending due: {mb.user.full_name} owes ₹{abs(mb.net_balance):.0f}.")
        if ctx["duplicates"]:
            issues.append(f"• {len(ctx['duplicates'])} potential duplicate expense pair(s) found.")
        if not issues:
            return AiChatResponse(
                reply="कोई बड़ा वित्तीय विवाद या असंतुलन नहीं मिला — सब हिस्सेदारी संतुलित है!" if is_hindi else "No financial disputes or major imbalances detected — contributions and settlements look healthy!",
                intent="answer",
                provider="rules",
            )
        return AiChatResponse(
            reply=("संभावित वित्तीय मुद्दे / असंतुलन:\n" if is_hindi else "Potential financial friction points:\n") + "\n".join(issues),
            intent="answer",
            provider="rules",
        )

    # Q98: Payment behavior analysis
    if re.search(r"\b(?:payment\s+behavio[u]?r|behavio[u]?r\s+analysis|kaun\s+time\s+par)\b", lower):
        if not balances.member_balances:
            return AiChatResponse(reply="No member data yet.", intent="answer", provider="rules")
        lines = []
        for mb in sorted(balances.member_balances, key=lambda x: -float(x.total_paid)):
            uid = mb.user_id
            cnt = ctx["paid_counts"].get(uid, 0)
            avg = (float(mb.total_paid) / cnt) if cnt else 0.0
            v_paid = sum(1 for s in ctx["verified_settlements"] if s.payer_id == uid)
            p_paid = sum(1 for s in ctx["pending_settlements"] if s.payer_id == uid)
            role = "Primary payer" if mb.net_balance > 100 else ("Owes" if mb.net_balance < -100 else "Balanced")
            lines.append(
                f"• {mb.user.full_name}: {cnt} bills paid (avg ₹{avg:.0f}), net {mb.net_balance:+.0f} [{role}], settlements={v_paid} verified / {p_paid} pending"
            )
        return AiChatResponse(
            reply=("रूममेट्स के पेमेंट व्यवहार का विश्लेषण:\n" if is_hindi else "Roommate Payment Behavior Analysis:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q94: Predict next month expenses
    if re.search(r"\b(?:predict|forecast|expected\s+expenses|agle\s+month.*expect|anum[aā]n)\b", lower):
        months_6 = ctx["months_6"]
        hist = [m["total"] for m in months_6[:-1] if m["total"] > 0]
        fixed = 0.0
        for b in ctx["recurring_bills"].values():
            fixed += float(b["avg_amount"])
        if hist:
            avg_hist = sum(hist) / len(hist)
            pred = round(max(avg_hist, fixed), 0)
        else:
            days_elapsed = max(1, ctx["days_elapsed"])
            var_month = max(0.0, ctx["month_total"] - fixed)
            pred = round(fixed + (var_month / days_elapsed) * 30, 0)
        ny, nm = _month_shift(today.year, today.month, 1)
        label = _month_label(ny, nm)
        return AiChatResponse(
            reply=(
                f"{label} के लिए अनुमानित खर्च: ~₹{pred:,.0f} (प्रति व्यक्ति ~₹{pred / max(1, len(member_rows)):,.0f})।\n"
                f"• फिक्स्ड रिकरिंग बिल्स: ~₹{fixed:,.0f}\n"
                f"• अनुमानित वेरिएबल खर्च: ~₹{max(0.0, pred - fixed):,.0f}"
                if is_hindi
                else f"Expected expenses for {label}: ~₹{pred:,.0f} (~₹{pred / max(1, len(member_rows)):,.0f}/person).\n"
                f"• Estimated fixed recurring bills: ~₹{fixed:,.0f}\n"
                f"• Estimated variable spend: ~₹{max(0.0, pred - fixed):,.0f}"
            ),
            intent="answer",
            provider="rules",
        )

    # Q99: Expected outstanding balance up to a particular date
    if re.search(r"\b(?:particular\s+date|specific\s+date|date\s+tak|tak\s+expected|till\s+\d|until\s+\d)\b", lower) or (
        re.search(r"\btak\b", lower) and re.search(r"\bbalance\b", lower)
    ):
        target_d = _parse_target_date(msg, today)
        if target_d is None:
            cur_pending = sum(max(0.0, float(m.net_balance)) for m in balances.member_balances)
            return AiChatResponse(
                reply=(
                    f"आज ({today.isoformat()}) तक कुल बकाया ₹{cur_pending:,.2f} है। किसी खास तारीख का हिसाब जानने के लिए तारीख लिखें — जैसे '15 Dec tak expected balance'।"
                    if is_hindi
                    else f"Current outstanding balance as of {today.isoformat()} is ₹{cur_pending:,.2f}. Specify a date (e.g. 'Balance till 2026-12-15' or '15 Dec tak balance') for a date-specific calculation."
                ),
                intent="answer",
                provider="rules",
            )
        paid_map: dict[int, float] = {m["id"]: 0.0 for m in member_rows}
        share_map: dict[int, float] = {m["id"]: 0.0 for m in member_rows}
        name_map: dict[int, str] = {m["id"]: m["name"] for m in member_rows}
        for e in all_expenses:
            if e.expense_date <= target_d:
                paid_map[e.paid_by_id] = paid_map.get(e.paid_by_id, 0.0) + float(e.amount)
                for s in e.splits:
                    share_map[s.user_id] = share_map.get(s.user_id, 0.0) + float(s.share_amount)
        for s in ctx["verified_settlements"]:
            if s.settled_at.date() <= target_d:
                paid_map[s.payer_id] = paid_map.get(s.payer_id, 0.0) + float(s.amount)
                paid_map[s.receiver_id] = paid_map.get(s.receiver_id, 0.0) - float(s.amount)
        net_map = {uid: round(paid_map[uid] - share_map[uid], 2) for uid in paid_map}
        total_out = sum(max(0.0, v) for v in net_map.values())
        lines = [f"• {name_map[uid]}: {val:+.2f}" for uid, val in net_map.items()]
        return AiChatResponse(
            reply=(
                f"{target_d.isoformat()} तक का नेट बैलेंस (कुल बकाया: ₹{total_out:,.2f}):\n" + "\n".join(lines)
            ),
            intent="answer",
            provider="rules",
        )

    return None


def _parse_target_date(text: str, today: date) -> date | None:
    iso = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", text)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            pass
    dm = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})(?:\s+(20\d{2}))?\b", text)
    if dm:
        m = _MONTH_NAME_MAP.get(dm.group(2).lower())
        if m:
            y = int(dm.group(3)) if dm.group(3) else today.year
            try:
                return date(y, m, int(dm.group(1)))
            except ValueError:
                pass
    return None


def _build_financial_health_report(ctx: dict[str, Any], *, is_hindi: bool) -> str:
    balances = ctx["balances"]
    total_all = float(balances.total_room_expenses)
    m_tot = ctx["month_total"]
    lm_tot = ctx["last_month_total"]
    budget = ctx["monthly_budget"]
    pending_debt = sum(max(0.0, float(m.net_balance)) for m in balances.member_balances)
    unverified_cnt = len(ctx["pending_settlements"])
    top_cat = next(iter(ctx["cats_month"].items()), None) or next(iter(ctx["cats_all"].items()), None)

    score = 100
    if budget and m_tot > budget:
        score -= 25
    elif budget and m_tot > budget * 0.9:
        score -= 10
    if unverified_cnt > 0:
        score -= min(15, unverified_cnt * 5)
    if pending_debt > max(1500.0, m_tot * 0.4):
        score -= 15
    if ctx["duplicates"]:
        score -= 10
    if ctx["anomalies"]:
        score -= 10
    score = max(30, min(100, score))

    trend_str = "N/A"
    if lm_tot > 0:
        delta_pct = (m_tot - lm_tot) / lm_tot * 100
        trend_str = f"{delta_pct:+.1f}% vs last month (₹{lm_tot:,.0f} → ₹{m_tot:,.0f})"

    budget_str = (
        f"₹{m_tot:,.0f} / ₹{budget:,.0f} ({m_tot / budget * 100:.0f}% used)"
        if budget
        else f"Not set (suggested ₹{ctx['suggested_budget']:,.0f})"
    )
    settle_str = (
        f"{len(balances.suggested_settlements)} transaction(s) totaling ₹{pending_debt:,.0f}"
        if balances.suggested_settlements
        else "All settled (₹0)"
    )

    return (
        f"### Group Financial Health Report\n"
        f"> **Health Score: {score}/100**\n\n"
        f"- **Total Room Spend:** ₹{total_all:,.0f} ({len(ctx['all_expenses'])} txns)\n"
        f"- **This Month:** ₹{m_tot:,.0f} ({len(ctx['month_exps'])} txns) | **Trend:** {trend_str}\n"
        f"- **Budget Status:** {budget_str}\n"
        f"- **Top Category:** {f'{top_cat[0]} (₹{top_cat[1]:,.0f})' if top_cat else 'None'}\n"
        f"- **Outstanding Dues:** {settle_str} | **Unverified:** {unverified_cnt}\n"
        f"- **Risk Flags:** {len(ctx['duplicates'])} duplicate pair(s), {len(ctx['anomalies'])} unusual spike(s)"
    )


def _handle_recommendations(
    *,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    cats_m = ctx["cats_month"] or ctx["cats_all"]
    cats_lm = ctx["cats_last_month"]

    # Q78: Where did spending increase vs last month?
    if re.search(r"\b(?:kahan\s+badhi|where.*increase|spending\s+increase|kis.*badh)\b", lower):
        if not cats_lm:
            return AiChatResponse(
                reply="पिछले महीने का कोई डेटा नहीं है, इसलिए तुलना संभव नहीं है।" if is_hindi else "No expenses recorded last month to compare category increases.",
                intent="answer",
                provider="rules",
            )
        diffs = []
        for cat in set(cats_m) | set(cats_lm):
            d = cats_m.get(cat, 0.0) - cats_lm.get(cat, 0.0)
            if d > 0:
                diffs.append((d, cat, cats_lm.get(cat, 0.0), cats_m.get(cat, 0.0)))
        diffs.sort(reverse=True)
        if not diffs:
            return AiChatResponse(
                reply="अच्छी खबर! पिछले महीने की तुलना में इस महीने किसी कैटेगरी में खर्च नहीं बढ़ा है।" if is_hindi else "Good news! No category has increased compared to last month.",
                intent="answer",
                provider="rules",
            )
        lines = [f"• {c}: ₹{old:,.0f} → ₹{new:,.0f} (+₹{d:,.0f})" for d, c, old, new in diffs[:4]]
        return AiChatResponse(
            reply=("पिछले महीने की तुलना में इन कैटेगरीज में खर्च बढ़ा है:\n" if is_hindi else "Spending increased in these categories vs last month:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q79: Rent and utilities affordability
    if re.search(r"\b(?:afford|affordability)\b", lower):
        fixed = sum(float(e.amount) for e in (ctx["month_exps"] or ctx["last_month_exps"]) if e.category in {"Rent", "Utilities"})
        total = ctx["month_total"] or ctx["last_month_total"]
        n = max(1, len(ctx["member_rows"]))
        ratio = (fixed / total * 100) if total > 0 else 0.0
        budget = ctx["monthly_budget"]
        budget_ratio = (fixed / budget * 100) if budget else None
        extra = f" (which is {budget_ratio:.0f}% of your ₹{budget:,.0f} budget)" if budget_ratio is not None else ""
        verdict = "Comfortable (under 55%)" if ratio <= 55 else "High fixed load (>55%)"
        return AiChatResponse(
            reply=(
                f"Rent & Utilities: ₹{fixed:,.0f}/month (₹{fixed / n:,.0f}/person), which is {ratio:.1f}% of spending{extra}. Status: {verdict}."
            ),
            intent="answer",
            provider="rules",
        )

    # Q73: Grocery reduction tips
    if re.search(r"\bgrocery|groceries\b", lower) and re.search(r"\b(?:reduce|tips|kam|save|control)\b", lower):
        g_total = cats_m.get("Groceries", 0.0) + cats_m.get("Vegetables", 0.0)
        g_count = sum(1 for e in (ctx["month_exps"] or ctx["all_expenses"]) if e.category in {"Groceries", "Vegetables"})
        return AiChatResponse(
            reply=(
                f"अभी Groceries + Vegetables पर खर्च ₹{g_total:,.0f} ({g_count} ऑर्डर) है। बचत के टिप्स:\n"
                "1. छोटे इंस्टेंट डिलीवरी ऑर्डर (Blinkit/Zepto) के बजाय हफ्ते में 1 बार थोक (DMart/BigBasket) ऑर्डर करें।\n"
                "2. आटा, दाल, तेल जैसी चीज़ें बड़े पैक में लें (10–15% बचत)।\n"
                f"3. इस कैटेगरी पर ₹{max(1000, round(g_total * 0.85 / 100) * 100):,.0f} का मंथली बजट सेट करें।"
                if is_hindi
                else f"Your current Groceries + Vegetables spend is ₹{g_total:,.0f} across {g_count} order(s). Ways to cut 15–20%:\n"
                "1. Batch weekly staples (DMart/BigBasket) instead of frequent small instant-delivery orders.\n"
                "2. Buy shared staples (atta, rice, oil, detergent) in bulk.\n"
                f"3. Set a category cap around ₹{max(1000, round(g_total * 0.85 / 100) * 100):,.0f}/month."
            ),
            intent="answer",
            provider="rules",
        )

    # Q72: Unnecessary spending
    if re.search(r"\b(?:unnecessary|faltu|waste|wasteful)\b", lower):
        disc = {k: v for k, v in cats_m.items() if k in {"Food & Dining", "Snacks", "Other"}}
        if not disc:
            return AiChatResponse(
                reply="अभी Food & Dining या Snacks में कोई बड़ा अनावश्यक खर्च नहीं दिख रहा।" if is_hindi else "No major discretionary/unnecessary spending spikes in Food & Dining or Snacks.",
                intent="answer",
                provider="rules",
            )
        lines = [f"• {k}: ₹{v:,.0f}" for k, v in sorted(disc.items(), key=lambda x: -x[1])]
        return AiChatResponse(
            reply=("इन कैटेगरीज में सबसे ज़्यादा वैकल्पिक (discretionary) खर्च हो रहा है, जहाँ कटौती संभव है:\n" if is_hindi else "Highest discretionary spending areas where you can trim waste:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q75: Which category has maximum savings possible
    if re.search(r"\b(?:savings\s+possible|sabse\s+zyada\s+savings|save\s+most|most\s+savings)\b", lower):
        disc = [(v, k) for k, v in cats_m.items() if k not in {"Rent", "Utilities"}]
        disc.sort(reverse=True)
        if not disc:
            return AiChatResponse(
                reply="अभी मुख्य खर्च Rent/Utilities में हैं; Groceries या Food जुड़ने पर बचत के मौके दिखेंगे।" if is_hindi else "Most recorded spending is fixed (Rent/Utilities). Variable savings opportunities will appear as Groceries/Food are logged.",
                intent="answer",
                provider="rules",
            )
        top_v, top_k = disc[0]
        est_save = round(top_v * 0.20, 0)
        return AiChatResponse(
            reply=(
                f"सबसे ज़्यादा बचत '{top_k}' कैटेगरी में संभव है (मौजूदा खर्च: ₹{top_v:,.0f} — 20% कम करने पर ~₹{est_save:,.0f}/माह बच सकते हैं)।"
                if is_hindi
                else f"Highest savings potential is in '{top_k}' (currently ₹{top_v:,.0f} — trimming 20% saves ~₹{est_save:,.0f}/month)."
            ),
            intent="answer",
            provider="rules",
        )

    # Q71 / Q74: How to save money / control spending this month
    if re.search(r"\b(?:kaise\s+save|save\s+money|how\s+to\s+save|spending\s+control|control\s+kaise)\b", lower):
        top_var = next(((k, v) for k, v in cats_m.items() if k not in {"Rent"}), None)
        budget = ctx["monthly_budget"] or ctx["suggested_budget"]
        rem = max(0.0, budget - ctx["month_total"])
        days_left = max(1, ctx["days_remaining"])
        daily_cap = rem / days_left
        tip_cat = f"{top_var[0]} (₹{top_var[1]:,.0f})" if top_var else "discretionary categories"
        return AiChatResponse(
            reply=(
                f"इस महीने खर्च कंट्रोल करने की योजना:\n"
                f"• बाकी {days_left} दिनों के लिए रोज़ाना सीमा: ₹{daily_cap:,.0f}/दिन (बजट ₹{budget:,.0f} के अंदर रहने के लिए)।\n"
                f"• मुख्य फोकस: {tip_cat} में 15–20% कटौती करें।\n"
                "• बाहर से खाना ऑर्डर करने के बजाय हफ्ते का किराना एक साथ प्लान करें।"
                if is_hindi
                else f"How to control spending this month:\n"
                f"• Safe daily cap for remaining {days_left} day(s): ₹{daily_cap:,.0f}/day (target ₹{budget:,.0f}).\n"
                f"• Biggest lever: trim {tip_cat} by 15–20%.\n"
                "• Batch grocery orders and settle dues weekly so balances stay transparent."
            ),
            intent="answer",
            provider="rules",
        )

    return None


def _handle_budget_queries(
    *,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    if not re.search(r"\b(?:budget|savings|bachat|exceed|cross)\b", lower):
        return None

    m_tot = ctx["month_total"]
    lm_tot = ctx["last_month_total"]
    budget = ctx["monthly_budget"]
    suggested = ctx["suggested_budget"]
    active_budget = budget or suggested
    cat_budgets: dict[str, float] = ctx["category_budgets"]
    cats_m = ctx["cats_month"]
    is_configured = budget is not None and budget > 0

    # Q45: Grocery monthly budget suggestion
    if re.search(r"\bgrocery|groceries\b", lower) and re.search(r"\b(?:suggest|kitna\s+rakhna|should|recommend)\b", lower):
        hist_g = [m["categories"].get("Groceries", 0.0) for m in ctx["months_6"] if m["categories"].get("Groceries", 0.0) > 0]
        rec_g = round((sum(hist_g) / len(hist_g)) * 1.05 / 100) * 100 if hist_g else max(2000.0, len(ctx["member_rows"]) * 1500.0)
        return AiChatResponse(
            reply=(
                f"आपके ग्रुप ({len(ctx['member_rows'])} लोग) के लिए Grocery का सही मंथली बजट ~₹{rec_g:,.0f} रहेगा। सेट करने के लिए लिखें: 'Set grocery budget ₹{rec_g:.0f}'।"
                if is_hindi
                else f"Recommended monthly Groceries budget for {len(ctx['member_rows'])} roommates: ~₹{rec_g:,.0f}. Say 'Set grocery budget ₹{rec_g:.0f}' to save it."
            ),
            intent="answer",
            provider="rules",
        )

    # Q44 / Q76: Suggest budget for next month / reasonable monthly budget
    if re.search(r"\b(?:suggest|reasonable|recommend|agle\s+month.*budget|next\s+month.*budget)\b", lower):
        n = max(1, len(ctx["member_rows"]))
        return AiChatResponse(
            reply=(
                f"सुझाया गया मासिक बजट: ₹{suggested:,.0f} (प्रति व्यक्ति ~₹{suggested / n:,.0f})।\n"
                f"इसे सेव करने के लिए कहें: 'Monthly budget ₹{suggested:.0f} set karo'।"
                if is_hindi
                else f"Suggested monthly budget: ₹{suggested:,.0f} (~₹{suggested / n:,.0f}/person).\n"
                f"Say 'Set monthly budget ₹{suggested:.0f}' to apply it."
            ),
            intent="answer",
            provider="rules",
        )

    # Q49: Which category exceeded budget?
    if re.search(r"\b(?:kaunsi\s+category|which\s+category|category.*exceed|exceed.*category)\b", lower):
        exceeded = []
        for cat, spent in cats_m.items():
            cap = cat_budgets.get(cat)
            if cap and spent > cap:
                exceeded.append(f"• {cat}: spent ₹{spent:,.0f} vs cap ₹{cap:,.0f} (+₹{spent - cap:,.0f})")
        if exceeded:
            return AiChatResponse(
                reply=("इन कैटेगरीज में बजट पार हो गया है:\n" if is_hindi else "Categories exceeding budget:\n") + "\n".join(exceeded),
                intent="answer",
                provider="rules",
            )
        if not cat_budgets:
            top_c = next(iter(cats_m.items()), None)
            note = f" सबसे ज़्यादा खर्च {top_c[0]} (₹{top_c[1]:,.0f}) में हुआ है।" if top_c else ""
            return AiChatResponse(
                reply=(
                    f"अभी किसी कैटेगरी का अलग बजट सेट नहीं है।{note} सेट करने के लिए लिखें: 'Set grocery budget ₹4000'।"
                    if is_hindi
                    else f"No per-category budgets are set yet (highest spend so far: {top_c[0]} ₹{top_c[1]:,.0f}). Say 'Set grocery budget ₹4000' to track category limits."
                    if top_c
                    else "No per-category budgets or expenses recorded this month yet."
                ),
                intent="answer",
                provider="rules",
            )
        return AiChatResponse(
            reply="कोई भी कैटेगरी अभी बजट से बाहर नहीं गई है!" if is_hindi else "All configured category budgets are currently within limits!",
            intent="answer",
            provider="rules",
        )

    # Q48: Budget spending report
    if re.search(r"\breport\b", lower):
        pct = (m_tot / active_budget * 100) if active_budget else 0.0
        rem = active_budget - m_tot
        cat_lines = "\n".join(
            f"• {c}: ₹{v:,.0f}" + (f" / ₹{cat_budgets[c]:,.0f}" if c in cat_budgets else "")
            for c, v in cats_m.items()
        ) or "• No spending this month yet"
        tag = "" if is_configured else " (Estimated baseline — say 'Set monthly budget ₹...' to customize)"
        return AiChatResponse(
            reply=f"Budget Report{tag}:\n• Budget: ₹{active_budget:,.0f}\n• Spent: ₹{m_tot:,.0f} ({pct:.1f}%)\n• Remaining: ₹{rem:,.0f}\n{cat_lines}",
            intent="answer",
            provider="rules",
        )

    # Q47: Savings this month
    if re.search(r"\bsavings\b|\bbachat\b", lower):
        if is_configured:
            saved = budget - m_tot
            return AiChatResponse(
                reply=(
                    f"आपके ₹{budget:,.0f} बजट में से अभी ₹{saved:,.0f} बचे हैं (कुल खर्च: ₹{m_tot:,.0f})।"
                    if saved >= 0
                    else f"इस महीने बजट ₹{abs(saved):,.0f} से ज़्यादा खर्च हो चुका है।"
                ),
                intent="answer",
                provider="rules",
            )
        if lm_tot > 0:
            diff = lm_tot - m_tot
            return AiChatResponse(
                reply=(
                    f"पिछले महीने (₹{lm_tot:,.0f}) की तुलना में इस महीने अभी तक ₹{diff:,.0f} कम खर्च हुआ है।"
                    if diff >= 0
                    else f"पिछले महीने (₹{lm_tot:,.0f}) की तुलना में इस महीने ₹{abs(diff):,.0f} ज़्यादा खर्च हो चुका है।"
                ),
                intent="answer",
                provider="rules",
            )
        return AiChatResponse(
            reply=f"इस महीने अभी तक ₹{m_tot:,.0f} खर्च हुए हैं। सेविंग्स ट्रैक करने के लिए मंथली बजट सेट करें: 'Set monthly budget ₹15000'।" if is_hindi else f"Spent ₹{m_tot:,.0f} this month. Set a monthly budget (e.g. 'Set monthly budget ₹15000') to track exact savings!",
            intent="answer",
            provider="rules",
        )

    # Q42: Budget percentage used
    if re.search(r"\b(?:percentage|percent|%|kitna\s+use)\b", lower):
        pct = (m_tot / active_budget * 100) if active_budget else 0.0
        prefix = "" if is_configured else "(Estimated baseline) "
        return AiChatResponse(
            reply=(
                f"{prefix}बजट (₹{active_budget:,.0f}) का {pct:.1f}% इस्तेमाल हो चुका है (₹{m_tot:,.0f} खर्च)।"
                if is_hindi
                else f"{prefix}You have used {pct:.1f}% of the ₹{active_budget:,.0f} budget (₹{m_tot:,.0f} spent)."
            ),
            intent="answer",
            provider="rules",
        )

    # Q43: Crossed budget?
    if re.search(r"\b(?:cross|over\s*budget|exceeded|paar)\b", lower):
        if not is_configured:
            return AiChatResponse(
                reply=f"अभी रूम बजट सेट नहीं है (इस महीने का खर्च ₹{m_tot:,.0f} है)। सेट करने के लिए बोलें: 'Set monthly budget ₹15000'।" if is_hindi else f"No monthly budget is set yet (this month's spend is ₹{m_tot:,.0f}). Say 'Set monthly budget ₹15000' to enable alerts.",
                intent="answer",
                provider="rules",
            )
        if m_tot > budget:
            return AiChatResponse(
                reply=f"हाँ, बजट ₹{m_tot - budget:,.0f} से क्रॉस हो चुका है (खर्च ₹{m_tot:,.0f} / बजट ₹{budget:,.0f})।" if is_hindi else f"Yes, you are over budget by ₹{m_tot - budget:,.0f} (spent ₹{m_tot:,.0f} vs ₹{budget:,.0f}).",
                intent="answer",
                provider="rules",
            )
        return AiChatResponse(
            reply=f"नहीं, आप बजट के अंदर हैं! ₹{budget - m_tot:,.0f} अभी बचा है।" if is_hindi else f"No, you're within budget with ₹{budget - m_tot:,.0f} remaining.",
            intent="answer",
            provider="rules",
        )

    # Q50: Remaining budget
    if re.search(r"\b(?:remaining|bacha|baki|baaki|left)\b", lower):
        rem = active_budget - m_tot
        days_left = max(1, ctx["days_remaining"])
        prefix = "" if is_configured else "(Against suggested baseline) "
        return AiChatResponse(
            reply=(
                f"{prefix}बचा हुआ बजट: ₹{rem:,.0f} (बचे {days_left} दिनों में ~₹{max(0.0, rem) / days_left:,.0f}/दिन)।"
                if is_hindi
                else f"{prefix}Remaining budget: ₹{rem:,.0f} (~₹{max(0.0, rem) / days_left:,.0f}/day for {days_left} remaining day(s))."
            ),
            intent="answer",
            provider="rules",
        )

    # Q41: Total budget this month
    if is_configured:
        return AiChatResponse(
            reply=(
                f"इस महीने का कुल बजट ₹{budget:,.0f} है (खर्च: ₹{m_tot:,.0f}, बचा: ₹{budget - m_tot:,.0f})।"
                if is_hindi
                else f"This month's budget is ₹{budget:,.0f} (spent ₹{m_tot:,.0f}, remaining ₹{budget - m_tot:,.0f})."
            ),
            intent="answer",
            provider="rules",
        )
    return AiChatResponse(
        reply=(
            f"अभी कोई मंथली बजट सेट नहीं है। आपके खर्च के अनुसार सुझाया गया बजट ₹{suggested:,.0f} है — सेट करने के लिए बोलें: 'Set monthly budget ₹{suggested:.0f}'।"
            if is_hindi
            else f"No monthly budget is set yet. Based on your room activity, ₹{suggested:,.0f} is recommended — say 'Set monthly budget ₹{suggested:.0f}' to save it."
        ),
        intent="answer",
        provider="rules",
    )


def _handle_bill_queries(
    *,
    msg: str,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    member_rows = ctx["member_rows"]
    n_members = max(1, len(member_rows))
    balances = ctx["balances"]
    recurring = ctx["recurring_bills"]

    # Q51: Who should pay electricity / next bill?
    if re.search(r"\b(?:kaun\s+pay\s+karega|who\s+should\s+pay|kisne\s+pay\s+karna)\b", lower):
        if not balances.member_balances:
            return AiChatResponse(reply="No active members found.", intent="answer", provider="rules")
        # Prefer the member with lowest net_balance (owes the most) so paying balances the group
        best = min(balances.member_balances, key=lambda m: float(m.net_balance))
        topic = _detect_topic_in_text(lower)
        last_payer_note = ""
        if topic and topic in recurring:
            lp = recurring[topic]["latest"].payer
            if lp:
                last_payer_note = f" (पिछली बार {lp.full_name} ने पे किया था)" if is_hindi else f" ({lp.full_name} paid last time)"
        return AiChatResponse(
            reply=(
                f"इस बार {best.user.full_name} को पे करना चाहिए{last_payer_note} — क्योंकि उनका नेट बैलेंस सबसे कम ({best.net_balance:+.0f}) है, जिससे हिसाब बराबर होगा।"
                if is_hindi
                else f"{best.user.full_name} should pay next{last_payer_note} — they currently have the lowest net balance ({best.net_balance:+.0f}), so paying helps balance the room."
            ),
            intent="answer",
            provider="rules",
        )

    # Q59: Compare last 3 months electricity / specific bill
    if re.search(r"\b(?:3\s*months?|three\s+months?|pichhle\s+3)\b", lower) and re.search(
        r"\b(?:compare|bill|electricity|bijli|wifi|internet|rent|gas|utilities)\b", lower
    ):
        topic = _detect_topic_in_text(lower) or "electricity"
        today: date = ctx["today"]
        lines = []
        for offset in (-2, -1, 0):
            y, m = _month_shift(today.year, today.month, offset)
            exps = [
                e for e in ctx["all_expenses"]
                if (e.expense_date.year, e.expense_date.month) == (y, m)
                and (_expense_matches_topic(e, topic) if topic in _BILL_TOPICS else e.category == "Utilities")
            ]
            tot = sum(float(e.amount) for e in exps)
            lines.append(f"• {_month_label(y, m)}: ₹{tot:,.0f} ({len(exps)} bill(s))")
        label = _BILL_TOPICS[topic][0] if topic in _BILL_TOPICS else "Utility"
        return AiChatResponse(
            reply=f"Last 3 months {label} comparison:\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q57: Which bills are pending?
    if re.search(r"\b(?:pending\s+bills|bills.*pending|kaunse\s+bills|unpaid\s+bills)\b", lower):
        missing = [b for b in recurring.values() if not b["paid_this_month"]]
        lines = []
        for b in missing:
            lines.append(f"• {b['label']}: not logged this month yet (last ₹{b['latest'].amount:,.0f} on {b['latest'].expense_date.isoformat()})")
        for s in ctx["pending_settlements"][:5]:
            lines.append(f"• Unverified settlement: {s.payer.full_name} → {s.receiver.full_name} ₹{s.amount:,.0f}")
        if not lines:
            return AiChatResponse(
                reply="इस महीने कोई पेंडिंग रिकरिंग बिल या अनवेरिफाइड सेटलमेंट नहीं मिला!" if is_hindi else "All recurring bills seen in prior months are already logged this month, and no settlements are pending!",
                intent="answer",
                provider="rules",
            )
        return AiChatResponse(
            reply=("पेंडिंग बिल्स / पेमेंट्स:\n" if is_hindi else "Pending bills & approvals:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q60: Next bill payment due date
    if re.search(r"\b(?:due\s+date|kab\s+due|next\s+bill)\b", lower):
        if not recurring:
            return AiChatResponse(
                reply="कोई पिछला रिकरिंग बिल (Rent, Electricity, WiFi) नहीं मिला जिससे ड्यू डेट अनुमानित हो सके।" if is_hindi else "No recurring bills (Rent, Electricity, WiFi) recorded yet to estimate due dates.",
                intent="answer",
                provider="rules",
            )
        ordered = sorted(recurring.values(), key=lambda b: b["next_due_date"])
        lines = [f"• {b['label']}: ~{b['next_due_date'].isoformat()} (est. ₹{b['avg_amount']:,.0f})" for b in ordered]
        return AiChatResponse(
            reply=("पिछले पैटर्न के अनुसार अगले अनुमानित बिल ड्यू डेट्स:\n" if is_hindi else "Estimated upcoming bill due dates (based on past cycles):\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q58: Total utility expenses this month
    if re.search(r"\b(?:utility|utilities)\b", lower) and re.search(r"\b(?:total|kitne|kitna|this\s+month|is\s+month)\b", lower):
        u_exps = [e for e in ctx["month_exps"] if e.category == "Utilities"]
        tot = sum(float(e.amount) for e in u_exps)
        detail = ", ".join(f"{e.title} ₹{e.amount:.0f}" for e in u_exps[:5])
        return AiChatResponse(
            reply=(
                f"इस महीने कुल Utility खर्च: ₹{tot:,.2f} ({len(u_exps)} बिल){f' — {detail}' if detail else ''}।"
                if is_hindi
                else f"This month's utility expenses: ₹{tot:,.2f} across {len(u_exps)} bill(s){f' ({detail})' if detail else ''}."
            ),
            intent="answer",
            provider="rules",
        )

    # Q53: Last month's electricity / specific bill
    topic = _detect_topic_in_text(lower)
    if topic and re.search(r"\b(?:last\s+month|pichhle\s+mahine|kitna\s+tha)\b", lower):
        b = recurring.get(topic)
        lm = b["last_month"] if b else []
        label = _BILL_TOPICS[topic][0]
        if not lm:
            return AiChatResponse(
                reply=f"पिछले महीने कोई {label} बिल दर्ज नहीं है।" if is_hindi else f"No {label} bill recorded last month.",
                intent="answer",
                provider="rules",
            )
        tot = sum(float(e.amount) for e in lm)
        return AiChatResponse(
            reply=f"Last month's {label} total: ₹{tot:,.2f} ({len(lm)} bill(s)).",
            intent="answer",
            provider="rules",
        )

    # Q52 / Q54 / Q55 / Q56: Split/calculate electricity, internet, rent, gas bill
    if topic and re.search(r"\b(?:split|divide|contribution|share|bant|baant|calculate)\b", lower) and not re.search(
        r"\b(?:add|record|save|log|expense|pay\s+kiya|paid\s+by)\b", lower
    ):
        amt = _extract_rupee_amount(msg) or (next(iter(_extract_numbers(msg)), None))
        label = _BILL_TOPICS[topic][0]
        if amt is None and topic in recurring:
            amt = float(recurring[topic]["latest"].amount)
            source = f"latest {label} bill (₹{amt:,.2f})"
        elif amt is not None:
            source = f"₹{amt:,.2f} {label} bill"
        else:
            return AiChatResponse(
                reply=(
                    f"{label} बिल की राशि लिखें (जैसे '{label} ₹1200 split karo') ताकि प्रति रूममेट शेयर निकाला जा सके।"
                    if is_hindi
                    else f"Please include the {label} bill amount (e.g. '{label} ₹1200') or log a bill first so I can calculate each roommate's share."
                ),
                intent="answer",
                provider="rules",
            )
        per = round(amt / n_members, 2)
        return AiChatResponse(
            reply=(
                f"{source} को {n_members} रूममेट्स में बाँटने पर प्रति व्यक्ति हिस्सा: ₹{per:,.2f}।"
                if is_hindi
                else f"Splitting {source} equally among {n_members} roommates = ₹{per:,.2f} per person."
            ),
            intent="answer",
            provider="rules",
        )

    return None


def _handle_analytics_queries(
    *,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    all_expenses: list[Expense] = ctx["all_expenses"]
    balances = ctx["balances"]
    member_rows = ctx["member_rows"]
    today: date = ctx["today"]

    # Q61: Compare last month and current month
    if re.search(r"\bcompare\b", lower) and re.search(r"\blast\s+month|pichhle\s+mahine\b", lower):
        cur = ctx["month_total"]
        prev = ctx["last_month_total"]
        diff = cur - prev
        pct = f" ({diff / prev * 100:+.1f}%)" if prev > 0 else ""
        return AiChatResponse(
            reply=(
                f"Month Comparison:\n"
                f"• {_month_label(*ctx['last_ym'])}: ₹{prev:,.2f} ({len(ctx['last_month_exps'])} txns)\n"
                f"• {_month_label(*ctx['cur_ym'])}: ₹{cur:,.2f} ({len(ctx['month_exps'])} txns)\n"
                f"• Difference: {diff:+,.2f}{pct}"
            ),
            intent="answer",
            provider="rules",
        )

    # Q62: Monthly expense graph
    if re.search(r"\b(?:graph|chart|bar\s+chart|visual)\b", lower):
        months_6 = ctx["months_6"]
        max_v = max((m["total"] for m in months_6), default=0.0)
        bars = []
        for m in months_6:
            fill = int(round((m["total"] / max_v) * 10)) if max_v > 0 else 0
            bar = "█" * fill + "░" * (10 - fill)
            bars.append(f"{m['label']:<9} {bar} ₹{m['total']:,.0f}")
        title = "### मासिक खर्च ग्राफ़ (पिछले 6 महीने)" if is_hindi else "### Monthly Expense Graph (Last 6 Months)"
        return AiChatResponse(
            reply=f"{title}\n```\n" + "\n".join(bars) + "\n```",
            intent="answer",
            provider="rules",
        )

    # Q68: Last 6 months financial report
    if re.search(r"\b(?:6\s*months?|six\s+months?|chhah\s+mahine|6\s*mahine)\b", lower):
        months_6 = ctx["months_6"]
        tot6 = sum(m["total"] for m in months_6)
        rows = [
            f"| {m['label']} | ₹{m['total']:,.0f} | {m['count']} | {m['top_category'] or '-'} |"
            for m in months_6
        ]
        return AiChatResponse(
            reply=(
                f"### 6-Month Financial Report\n"
                f"> **Total:** ₹{tot6:,.0f} | **Monthly Avg:** ₹{tot6 / 6:,.0f}\n\n"
                "| Month | Total | Txns | Top Category |\n"
                "| --- | ---: | ---: | --- |\n" + "\n".join(rows)
            ),
            intent="answer",
            provider="rules",
        )

    # Q69: Expense trend increase or decrease?
    if re.search(r"\btrend\b|\bincrease\s+ho\s+raha|\bdecrease\b", lower):
        cur = ctx["month_total"]
        prev = ctx["last_month_total"]
        if prev == 0 and cur == 0:
            return AiChatResponse(reply="ट्रेंड बताने के लिए पर्याप्त खर्च डेटा नहीं है।" if is_hindi else "Not enough expense history to determine a trend yet.", intent="answer", provider="rules")
        if prev == 0:
            return AiChatResponse(reply=f"इस महीने ₹{cur:,.0f} खर्च हुए (पिछले महीने ₹0 थे) — खर्च बढ़ रहा है।", intent="answer", provider="rules")
        # Compare daily pace so mid-month comparison is fair!
        prev_days = calendar.monthrange(*ctx["last_ym"])[1]
        cur_pace = cur / max(1, ctx["days_elapsed"])
        prev_pace = prev / max(1, prev_days)
        pct = (cur_pace - prev_pace) / prev_pace * 100
        direction = "increasing 📈" if pct > 5 else ("decreasing 📉" if pct < -5 else "stable ➡️")
        return AiChatResponse(
            reply=f"Spending trend is {direction} ({pct:+.1f}% daily pace: ₹{prev_pace:,.0f}/day last month → ₹{cur_pace:,.0f}/day this month).",
            intent="answer",
            provider="rules",
        )

    # Q67: Top 5 expensive transactions
    if re.search(r"\btop\s*5\b|\b5\s+expensive\b", lower):
        if not all_expenses:
            return AiChatResponse(reply="No expenses recorded yet.", intent="answer", provider="rules")
        top5 = sorted(all_expenses, key=lambda e: -float(e.amount))[:5]
        lines = [
            f"{i + 1}. {e.title}: ₹{e.amount:,.0f} ({e.category}, {e.expense_date.isoformat()}) — {e.payer.full_name if e.payer else e.paid_by_id}"
            for i, e in enumerate(top5)
        ]
        return AiChatResponse(
            reply=("सबसे महंगे टॉप 5 ट्रांजैक्शन:\n" if is_hindi else "Top 5 most expensive transactions:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q64: Daily average spending
    if re.search(r"\bdaily\s+average\b|\baverage\s+daily\b|\bper\s+day\b|\brozana\s+average\b", lower):
        days_el = max(1, ctx["days_elapsed"])
        m_avg = ctx["month_total"] / days_el
        w_avg = ctx["week_total"] / 7.0
        n = max(1, len(member_rows))
        return AiChatResponse(
            reply=(
                f"दैनिक औसत खर्च:\n• इस महीने का औसत: ₹{m_avg:,.2f}/दिन (₹{m_avg / n:,.2f}/व्यक्ति)\n• पिछले 7 दिन का औसत: ₹{w_avg:,.2f}/दिन"
                if is_hindi
                else f"Daily Average Spending:\n• This month pace: ₹{m_avg:,.2f}/day (₹{m_avg / n:,.2f}/person)\n• Last 7 days avg: ₹{w_avg:,.2f}/day"
            ),
            intent="answer",
            provider="rules",
        )

    # Q3 / Q65: This week's expenses & weekly spending report
    if re.search(r"\b(?:week|weekly|hafta|hafte|7\s*days)\b", lower):
        w_exps = ctx["week_exps"]
        w_tot = ctx["week_total"]
        pw_tot = ctx["prev_week_total"]
        if not w_exps:
            return AiChatResponse(
                reply="इस सप्ताह अभी तक कोई खर्च दर्ज नहीं हुआ है।" if is_hindi else "No expenses recorded in the last 7 days.",
                intent="answer",
                provider="rules",
            )
        lines = [f"• {e.title}: ₹{e.amount:,.0f} ({e.category}, {e.expense_date.isoformat()})" for e in w_exps[:8]]
        cmp = f" | Prev week: ₹{pw_tot:,.0f}" if pw_tot > 0 else ""
        return AiChatResponse(
            reply=f"Weekly Report (Total: ₹{w_tot:,.2f}, {len(w_exps)} txns{cmp}):\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q6 / Q66: Category-wise breakdown / highest category
    if re.search(r"\b(?:kis\s+category|which\s+category|category[- ]?wise|category\s+breakdown|categories)\b", lower):
        cats = ctx["cats_all"]
        if not cats:
            return AiChatResponse(reply="No categorized expenses recorded yet.", intent="answer", provider="rules")
        tot = sum(cats.values()) or 1.0
        top_k, top_v = next(iter(cats.items()))
        rows = [f"| {k} | ₹{v:,.0f} | {v / tot * 100:.1f}% |" for k, v in cats.items()]
        header = (
            f"### कैटेगरी विवरण\n> सबसे ज़्यादा खर्च **{top_k}** में हुआ है (**₹{top_v:,.0f}**)\n\n"
            if is_hindi
            else f"### Category Breakdown\n> Highest spending category: **{top_k}** (**₹{top_v:,.0f}**)\n\n"
        )
        return AiChatResponse(
            reply=header + "| Category | Amount | Share |\n| --- | ---: | ---: |\n" + "\n".join(rows),
            intent="answer",
            provider="rules",
        )

    # Q70: Group total financial activity summarize
    if re.search(r"\b(?:financial\s+activity|activity\s+summarize|group.*summarize)\b", lower):
        return AiChatResponse(
            reply=_build_financial_health_report(ctx, is_hindi=is_hindi),
            intent="answer",
            provider="rules",
        )

    return None


def _handle_balance_and_settlement_queries(
    *,
    msg: str,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    balances = ctx["balances"]
    member_rows = ctx["member_rows"]
    cur_user: User = ctx["current_user"]
    settlements: list[Settlement] = ctx["settlements"]

    # Q40: Payment / settlement history summary
    if re.search(r"\b(?:payment\s+history|settlement\s+history|settled\s+history)\b", lower):
        if not settlements:
            return AiChatResponse(
                reply="अभी तक कोई सेटलमेंट पेमेंट रिकॉर्ड नहीं हुआ है।" if is_hindi else "No settlement payments have been recorded yet.",
                intent="answer",
                provider="rules",
            )
        v_cnt = len(ctx["verified_settlements"])
        p_cnt = len(ctx["pending_settlements"])
        v_tot = sum(float(s.amount) for s in ctx["verified_settlements"])
        lines = [
            f"• {s.payer.full_name} → {s.receiver.full_name}: ₹{s.amount:.2f} ({'Verified' if s.is_verified else 'Pending approval'}, {s.settled_at.date().isoformat()})"
            for s in settlements[:6]
        ]
        return AiChatResponse(
            reply=f"Payment History ({v_cnt} verified totaling ₹{v_tot:,.2f}, {p_cnt} pending approval):\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q36: Can I clear everyone's balance in one payment?
    if re.search(r"\b(?:ek\s+hi\s+payment|single\s+payment|one\s+payment)\b", lower):
        my_out = [s for s in balances.suggested_settlements if s.from_user.id == cur_user.id]
        if not my_out:
            return AiChatResponse(
                reply="आपको किसी को कोई पेमेंट नहीं करनी है — आपका कोई बकाया नहीं है!" if is_hindi else "You don't owe anyone anything right now!",
                intent="answer",
                provider="rules",
            )
        if len(my_out) == 1:
            s = my_out[0]
            return AiChatResponse(
                reply=f"हाँ! सिर्फ़ 1 पेमेंट ({s.to_user.full_name} को ₹{s.amount:.2f}) में आपका पूरा हिसाब क्लियर हो जाएगा।" if is_hindi else f"Yes! Just 1 payment of ₹{s.amount:.2f} to {s.to_user.full_name} clears all your dues.",
                intent="answer",
                provider="rules",
            )
        tot = sum(float(s.amount) for s in my_out)
        rec_list = ", ".join(f"{s.to_user.full_name} (₹{s.amount:.2f})" for s in my_out)
        return AiChatResponse(
            reply=f"आपका कुल बकाया ₹{tot:.2f} है, जिसे {len(my_out)} अलग लोगों को देना है: {rec_list}।",
            intent="answer",
            provider="rules",
        )

    # Q37: Group balance after settlement
    if re.search(r"\b(?:settlement\s+ke\s+baad|after\s+settlement)\b", lower):
        lines = [f"• {mb.user.full_name}: ₹{mb.net_balance:+.2f} → ₹0.00" for mb in balances.member_balances]
        return AiChatResponse(
            reply=("सभी सुझाए गए सेटलमेंट पूरे होने के बाद सबका बैलेंस ₹0.00 हो जाएगा:\n" if is_hindi else "After completing the suggested settlements, every member's net balance becomes ₹0.00:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q39: Which roommate should pay first?
    if re.search(r"\b(?:sabse\s+pehle\s+payment|pay\s+first|who\s+should\s+pay\s+first)\b", lower):
        if not balances.suggested_settlements:
            return AiChatResponse(reply="सब हिसाब बराबर है!" if is_hindi else "Everyone is already settled!", intent="answer", provider="rules")
        top_debtor = min(balances.member_balances, key=lambda m: float(m.net_balance))
        return AiChatResponse(
            reply=(
                f"सबसे पहले {top_debtor.user.full_name} को पेमेंट करनी चाहिए (उन पर सबसे बड़ा बकाया ₹{abs(top_debtor.net_balance):,.2f} है)।"
                if is_hindi
                else f"{top_debtor.user.full_name} should pay first — they have the largest negative balance (owes ₹{abs(top_debtor.net_balance):,.2f})."
            ),
            intent="answer",
            provider="rules",
        )

    # Q31 / Q33 / Q34: Minimum transactions / Settlement plan
    if re.search(r"\b(?:minimum\s+transactions|settlement\s+plan|balance\s+zero|hisaab\s+clear)\b", lower):
        txns = balances.suggested_settlements
        if not txns:
            return AiChatResponse(
                reply="सभी बैलेंस पहले से ही ₹0.00 (सेटल्ड) हैं — 0 ट्रांजैक्शन की ज़रूरत है।" if is_hindi else "All balances are already settled — 0 transactions needed!",
                intent="answer",
                provider="rules",
            )
        lines = [f"{i + 1}. {s.from_user.full_name} → {s.to_user.full_name}: ₹{s.amount:.2f}" for i, s in enumerate(txns)]
        return AiChatResponse(
            reply=(
                f"सबका हिसाब ज़ीरो करने के लिए केवल {len(txns)} मिनिमम ट्रांजैक्शन चाहिए:\n" + "\n".join(lines)
                if is_hindi
                else f"Minimum {len(txns)} transaction(s) needed to settle everyone to ₹0:\n" + "\n".join(lines)
            ),
            intent="answer",
            provider="rules",
        )

    # Q22 / Q24: How much to receive / who owes me
    if re.search(r"\b(?:receive\s+karne|mujhe.*milne|kaun.*mere\s+paise\s+dene|who\s+owes\s+me)\b", lower):
        my_bal = next((m for m in balances.member_balances if m.user_id == cur_user.id), None)
        incoming = [s for s in balances.suggested_settlements if s.to_user.id == cur_user.id]
        if not incoming and (my_bal is None or my_bal.net_balance <= 0.01):
            return AiChatResponse(
                reply="आपको किसी से कोई पैसा नहीं लेना है।" if is_hindi else "Nobody owes you money right now.",
                intent="answer",
                provider="rules",
            )
        lines = [f"• {s.from_user.full_name}: ₹{s.amount:.2f}" for s in incoming]
        tot = my_bal.net_balance if my_bal else sum(float(s.amount) for s in incoming)
        return AiChatResponse(
            reply=f"आपको कुल ₹{tot:.2f} मिलने हैं:\n" + "\n".join(lines) if is_hindi else f"You are owed ₹{tot:.2f} in total:\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q21 / Q23 / Q32: Pending on me / who should I pay
    if re.search(r"\b(?:mere\s+upar.*pending|main\s+kisko|kisko\s+kitne\s+paise\s+den\w*|kisko\s+payment\s+karni|who\s+do\s+i\s+owe|should\s+i\s+pay)\b", lower):
        outgoing = [s for s in balances.suggested_settlements if s.from_user.id == cur_user.id]
        if not outgoing:
            return AiChatResponse(
                reply="आपके ऊपर कोई बकाया नहीं है!" if is_hindi else "You don't owe anyone anything right now!",
                intent="answer",
                provider="rules",
            )
        lines = [f"• {s.to_user.full_name}: ₹{s.amount:.2f}" for s in outgoing]
        tot = sum(float(s.amount) for s in outgoing)
        return AiChatResponse(
            reply=f"आपको कुल ₹{tot:.2f} देने हैं:\n" + "\n".join(lines) if is_hindi else f"You owe ₹{tot:.2f} in total:\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q27: Any roommate with negative balance?
    if re.search(r"\bnegative\b", lower):
        negs = [m for m in balances.member_balances if float(m.net_balance) < -0.01]
        if not negs:
            return AiChatResponse(reply="किसी भी रूममेट का बैलेंस नेगेटिव नहीं है!" if is_hindi else "No roommate has a negative balance!", intent="answer", provider="rules")
        lines = [f"• {m.user.full_name}: -₹{abs(m.net_balance):.2f}" for m in sorted(negs, key=lambda x: x.net_balance)]
        return AiChatResponse(
            reply=("नेगेटिव बैलेंस वाले रूममेट्स (देना बाकी):\n" if is_hindi else "Roommates with negative balances:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q17: Did any roommate overpay their share?
    if re.search(r"\b(?:zyada\s+pay|jyada\s+pay|overpaid|overpay)\b", lower):
        pos = [m for m in balances.member_balances if float(m.net_balance) > 0.01]
        if not pos:
            return AiChatResponse(reply="किसी ने अपने शेयर से ज़्यादा पे नहीं किया है।" if is_hindi else "Nobody has overpaid their share right now.", intent="answer", provider="rules")
        lines = [f"• {m.user.full_name}: paid ₹{m.total_paid:.0f} vs share ₹{m.total_share:.0f} (+₹{m.net_balance:.2f} extra)" for m in sorted(pos, key=lambda x: -x.net_balance)]
        return AiChatResponse(
            reply=("इन रूममेट्स ने अपने शेयर से ज़्यादा पे किया है (इनको पैसा वापस मिलना है):\n" if is_hindi else "Roommates who paid more than their share:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q25: Highest outstanding balance
    if re.search(r"\b(?:sabse\s+zyada\s+outstanding|highest\s+outstanding|largest\s+balance|biggest\s+balance)\b", lower):
        if not balances.member_balances:
            return AiChatResponse(reply="No balances available.", intent="answer", provider="rules")
        top = max(balances.member_balances, key=lambda m: abs(float(m.net_balance)))
        if abs(float(top.net_balance)) < 0.01:
            return AiChatResponse(reply="सबका बैलेंस ₹0.00 है!" if is_hindi else "Everyone's balance is ₹0.00!", intent="answer", provider="rules")
        kind = "is owed" if top.net_balance > 0 else "owes"
        return AiChatResponse(
            reply=f"{top.user.full_name} has the largest outstanding balance ({kind} ₹{abs(top.net_balance):,.2f}).",
            intent="answer",
            provider="rules",
        )

    # Q30: Total pending amount in group
    if re.search(r"\b(?:group\s+mein\s+total\s+pending|total\s+pending\s+amount)\b", lower):
        total_pending = sum(max(0.0, float(m.net_balance)) for m in balances.member_balances)
        unv_amt = sum(float(s.amount) for s in ctx["pending_settlements"])
        extra = f" (+ ₹{unv_amt:,.2f} awaiting approval)" if unv_amt > 0 else ""
        return AiChatResponse(
            reply=f"ग्रुप में कुल पेंडिंग बकाया राशि: ₹{total_pending:,.2f}{extra}।" if is_hindi else f"Total pending unsettled amount in the group: ₹{total_pending:,.2f}{extra}.",
            intent="answer",
            provider="rules",
        )

    # Q26 / Q29 / Q38: All roommates' current balances / compare / pending payments list
    if re.search(r"\b(?:sabhi\s+roommates.*balance|balances\s+compare|compare.*balances|all.*balances|pending\s+payments)\b", lower):
        if re.search(r"\bpending\s+payments\b", lower):
            txns = balances.suggested_settlements
            lines = [f"• {s.from_user.full_name} → {s.to_user.full_name}: ₹{s.amount:.2f}" for s in txns]
            for s in ctx["pending_settlements"]:
                lines.append(f"• [Awaiting approval] {s.payer.full_name} → {s.receiver.full_name}: ₹{s.amount:.2f}")
            return AiChatResponse(
                reply="\n".join(lines) if lines else ("कोई पेंडिंग पेमेंट नहीं है!" if is_hindi else "No pending payments!"),
                intent="answer",
                provider="rules",
            )
        ranked = sorted(balances.member_balances, key=lambda m: -float(m.net_balance))
        rows = [f"| {m.user.full_name} | ₹{m.total_paid:,.0f} | ₹{m.total_share:,.0f} | {m.net_balance:+,.2f} |" for m in ranked]
        title = "### सभी रूममेट्स का बैलेंस" if is_hindi else "### All Roommate Balances"
        return AiChatResponse(
            reply=f"{title}\n| Roommate | Paid | Share | Net |\n| --- | ---: | ---: | ---: |\n" + "\n".join(rows),
            intent="answer",
            provider="rules",
        )

    # Q16: "Rahul aur Aman ka share calculate karo" (specific mentioned member(s))
    mentioned = _find_mentioned_members(member_rows, msg)
    has_expense_cmd_marker = bool(
        _extract_rupee_amount(msg) is not None
        and re.search(
            r"\b(?:paid\s+by|by|add|record|save|log|not\s+includ(?:e|ing)|except|excluding|exclude|without)\b",
            lower,
        )
    )
    if mentioned and not has_expense_cmd_marker and re.search(r"\b(?:share|balance|hisab|paid|kitna|upi)\b", lower):
        if re.search(r"\bupi\b", lower):
            lines = [
                f"• {m['name']}: {m.get('upi_id') or 'UPI ID not added yet'}"
                for m in mentioned
            ]
            return AiChatResponse(reply="UPI Details:\n" + "\n".join(lines), intent="answer", provider="rules")
        lines = []
        for m in mentioned:
            mb = next((x for x in balances.member_balances if x.user_id == m["id"]), None)
            if mb:
                lines.append(
                    f"• {mb.user.full_name}: total share ₹{mb.total_share:,.2f}, paid ₹{mb.total_paid:,.2f}, net {mb.net_balance:+,.2f}"
                )
        if lines:
            return AiChatResponse(reply="\n".join(lines), intent="answer", provider="rules")

    return None


def _handle_expense_queries(
    *,
    msg: str,
    lower: str,
    is_hindi: bool,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    all_expenses: list[Expense] = ctx["all_expenses"]
    balances = ctx["balances"]
    cur_user: User = ctx["current_user"]

    # Q18: Split history of a particular expense
    if re.search(r"\bsplit\s+history\b", lower):
        if not all_expenses:
            return AiChatResponse(reply="No expenses recorded yet.", intent="answer", provider="rules")
        # Match by keyword/title if given
        target = all_expenses[0]
        for e in all_expenses:
            if e.title.lower() in lower:
                target = e
                break
        split_lines = [
            f"  - {s.user.full_name if s.user else s.user_id}: ₹{s.share_amount:.2f}"
            for s in target.splits
        ]
        payer_name = target.payer.full_name if target.payer else target.paid_by_id
        return AiChatResponse(
            reply=f"Split details for '{target.title}' (₹{target.amount:.2f} on {target.expense_date.isoformat()}, paid by {payer_name}):\n" + ("\n".join(split_lines) or "  (No split rows)"),
            intent="answer",
            provider="rules",
        )

    # Q4: Yesterday / Parso expenses
    if re.search(r"\b(?:yesterday|kal|parso)\b", lower) and not re.search(r"\b(?:kal\s+raat.*mangwaya|add|record)\b", lower):
        target_d = ctx["today"] - timedelta(days=2 if "parso" in lower else 1)
        exps = [e for e in all_expenses if e.expense_date == target_d]
        if not exps:
            return AiChatResponse(
                reply=f"{target_d.isoformat()} को कोई खर्च दर्ज नहीं हुआ था।" if is_hindi else f"No expenses recorded on {target_d.isoformat()}.",
                intent="answer",
                provider="rules",
            )
        tot = sum(float(e.amount) for e in exps)
        lines = [f"• {e.title}: ₹{e.amount:,.0f} ({e.category})" for e in exps[:8]]
        return AiChatResponse(
            reply=f"{target_d.isoformat()} कुल खर्च: ₹{tot:,.2f} ({len(exps)} खर्च):\n" + "\n".join(lines) if is_hindi else f"Expenses on {target_d.isoformat()} (Total: ₹{tot:,.2f}):\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q7: Last month's expenses
    if re.search(r"\b(?:last\s+month|pichhle\s+mahine|previous\s+month)\b", lower):
        lm = ctx["last_month_exps"]
        label = _month_label(*ctx["last_ym"])
        if not lm:
            return AiChatResponse(reply=f"{label} में कोई खर्च दर्ज नहीं था।" if is_hindi else f"No expenses recorded in {label}.", intent="answer", provider="rules")
        tot = ctx["last_month_total"]
        lines = [f"• {e.title}: ₹{e.amount:,.0f} ({e.expense_date.isoformat()})" for e in lm[:8]]
        return AiChatResponse(
            reply=f"{label} Total: ₹{tot:,.2f} ({len(lm)} txns):\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q90: My last 5 transactions
    if re.search(r"\b(?:last\s*5|recent\s*5|mere\s+last|my\s+last)\b", lower):
        mine = [
            e for e in all_expenses
            if e.paid_by_id == cur_user.id or any(s.user_id == cur_user.id for s in e.splits)
        ][:5]
        if not mine:
            return AiChatResponse(reply="आपका कोई ट्रांजैक्शन अभी तक दर्ज नहीं है।" if is_hindi else "No transactions involving you yet.", intent="answer", provider="rules")
        lines = []
        for e in mine:
            my_s = next((s.share_amount for s in e.splits if s.user_id == cur_user.id), 0.0)
            lines.append(f"• {e.title}: ₹{e.amount:,.0f} (your share ₹{my_s:,.0f}, {e.expense_date.isoformat()})")
        return AiChatResponse(
            reply=("आपके आख़िरी 5 ट्रांजैक्शन:\n" if is_hindi else "Your last 5 transactions:\n") + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Q8: My personal expenses
    if re.search(r"\b(?:personal\s+expenses|mere\s+personal)\b", lower):
        personal_exps = [e for e in all_expenses if len(e.splits) == 1 and e.splits[0].user_id == cur_user.id]
        tot = sum(float(e.amount) for e in personal_exps)
        my_bal = next((m for m in balances.member_balances if m.user_id == cur_user.id), None)
        total_share = my_bal.total_share if my_bal else 0.0
        lines = [f"• {e.title}: ₹{e.amount:,.0f} ({e.expense_date.isoformat()})" for e in personal_exps[:5]]
        return AiChatResponse(
            reply=(
                f"आपके पर्सनल (केवल आपके लिए) खर्च: {len(personal_exps)} ट्रांजैक्शन, कुल ₹{tot:,.2f}।\n"
                f"ग्रुप के शेयर्ड खर्चों सहित आपका कुल हिस्सा: ₹{total_share:,.2f}।"
                + ("\n" + "\n".join(lines) if lines else "")
                if is_hindi
                else f"Your personal-only expenses: {len(personal_exps)} txn(s), ₹{tot:,.2f}.\n"
                f"Including shared splits, your total share is ₹{total_share:,.2f}."
                + ("\n" + "\n".join(lines) if lines else "")
            ),
            intent="answer",
            provider="rules",
        )

    # Q10: Personal expense summary ("Kya tum mere expenses ka summary bana sakte ho?")
    if re.search(r"\b(?:mere\s+expenses\s+ka\s+summary|my\s+expense\s+summary|summarize\s+my\s+expenses)\b", lower):
        my_bal = next((m for m in balances.member_balances if m.user_id == cur_user.id), None)
        m_paid = ctx["personal_paid_month"].get(cur_user.id, 0.0)
        m_share = ctx["personal_share_month"].get(cur_user.id, 0.0)
        p_only = ctx["personal_only_total"].get(cur_user.id, 0.0)
        paid = my_bal.total_paid if my_bal else 0.0
        share = my_bal.total_share if my_bal else 0.0
        net = my_bal.net_balance if my_bal else 0.0
        return AiChatResponse(
            reply=(
                f"आपका पर्सनल खर्च सारांश:\n"
                f"• इस महीने आपने पे किया: ₹{m_paid:,.2f} | इस महीने आपका शेयर: ₹{m_share:,.2f}\n"
                f"• अब तक कुल पे किया: ₹{paid:,.2f} | कुल शेयर: ₹{share:,.2f}\n"
                f"• पर्सनल-ओनली खर्च: ₹{p_only:,.2f}\n"
                f"• नेट बैलेंस: {net:+,.2f}"
                if is_hindi
                else f"Your Expense Summary:\n"
                f"• This month: paid ₹{m_paid:,.2f} | share ₹{m_share:,.2f}\n"
                f"• All-time: paid ₹{paid:,.2f} | share ₹{share:,.2f}\n"
                f"• Personal-only expenses: ₹{p_only:,.2f}\n"
                f"• Net balance: {net:+,.2f}"
            ),
            intent="answer",
            provider="rules",
        )

    # Q9 & Merchant/Category/Item Search ("Is month grocery par kitna kharch hua?", "Swiggy par kitna?")
    # Skip if this looks like an expense logging command (e.g. "Aaj ka ₹250 grocery expense add karo")
    is_expense_log_cmd = bool(
        re.search(r"\b(?:add|record|save|log|pay\s+kiya|paid|kharida|mangwaya|diya|jodo|likh)\b", lower)
        or (re.search(r"\bexpense\b", lower) and _extract_rupee_amount(msg) is not None)
    )
    if is_expense_log_cmd:
        return None
    cat = _detect_category_in_text(lower)
    is_this_month = bool(re.search(r"\b(?:is\s+month|this\s+month|iss\s+mahine|mahine)\b", lower))
    if cat and not re.search(r"\b(?:all|total\s+expense|summary|compare)\b", lower):
        pool = ctx["month_exps"] if is_this_month else all_expenses
        matched = [e for e in pool if e.category == cat]
        tot = sum(float(e.amount) for e in matched)
        scope = _month_label(*ctx["cur_ym"]) if is_this_month else "all time"
        return AiChatResponse(
            reply=(
                f"{cat} ({scope}) पर कुल खर्च: ₹{tot:,.2f} ({len(matched)} ट्रांजैक्शन)।"
                if is_hindi
                else f"{cat} spending ({scope}): ₹{tot:,.2f} across {len(matched)} expense(s)."
            ),
            intent="answer",
            provider="rules",
        )

    # Q1: "Maine is month total kitna kharch kiya?"
    if is_this_month and re.search(r"\b(?:maine|main|mai|i|mera|meri|my)\b", lower):
        m_paid = ctx["personal_paid_month"].get(cur_user.id, 0.0)
        m_share = ctx["personal_share_month"].get(cur_user.id, 0.0)
        return AiChatResponse(
            reply=(
                f"इस महीने ({_month_label(*ctx['cur_ym'])}) आपने ₹{m_paid:,.2f} पे किए हैं, और ग्रुप में आपका शेयर ₹{m_share:,.2f} है।"
                if is_hindi
                else f"This month ({_month_label(*ctx['cur_ym'])}), you paid ₹{m_paid:,.2f} and your share of room expenses is ₹{m_share:,.2f}."
            ),
            intent="answer",
            provider="rules",
        )

    # Q2: "Aaj tak group ka total expense kitna hai?"
    if re.search(r"\b(?:aaj\s+tak|till\s+date|overall|all\s+time|group\s+ka\s+total)\b", lower):
        return AiChatResponse(
            reply=(
                f"आज तक ग्रुप का कुल खर्च ₹{balances.total_room_expenses:,.2f} है ({len(all_expenses)} ट्रांजैक्शन)।"
                if is_hindi
                else f"Total group expenses to date: ₹{balances.total_room_expenses:,.2f} across {len(all_expenses)} expense(s)."
            ),
            intent="answer",
            provider="rules",
        )

    # Q63: Top spender roommate
    if re.search(r"\b(?:kis\s+roommate\s+ne\s+sabse\s+zyada|who\s+spent\s+the\s+most|top\s+spender)\b", lower):
        if not balances.member_balances:
            return AiChatResponse(reply="No balances available.", intent="answer", provider="rules")
        ranked = sorted(balances.member_balances, key=lambda m: -float(m.total_paid))
        top_m = ranked[0]
        others = ", ".join(f"{m.user.full_name}: ₹{m.total_paid:,.0f}" for m in ranked)
        return AiChatResponse(
            reply=(
                f"सबसे ज़्यादा खर्च {top_m.user.full_name} ने पे किया है (₹{top_m.total_paid:,.2f})।\nसभी रूममेट्स: {others}"
                if is_hindi
                else f"Top spender: {top_m.user.full_name} (₹{top_m.total_paid:,.2f} paid).\nBreakdown: {others}"
            ),
            intent="answer",
            provider="rules",
        )

    # Q5: Most expensive transaction
    if re.search(r"\b(?:sabse\s+expensive|most\s+expensive|sabse\s+zyada\s+spend)\b", lower):
        if not all_expenses:
            return AiChatResponse(reply="No expenses recorded yet.", intent="answer", provider="rules")
        biggest = max(all_expenses, key=lambda e: float(e.amount))
        top_member = max(balances.member_balances, key=lambda m: float(m.total_paid), default=None)
        top_line = f"Top spender: {top_member.user.full_name} (₹{top_member.total_paid:,.0f} paid)." if top_member else ""
        return AiChatResponse(
            reply=(
                f"सबसे महंगा ट्रांजैक्शन: {biggest.title} — ₹{biggest.amount:,.2f} ({biggest.category}, {biggest.expense_date.isoformat()})।\n{top_line}"
                if is_hindi
                else f"Most expensive transaction: {biggest.title} — ₹{biggest.amount:,.2f} ({biggest.category}, {biggest.expense_date.isoformat()}).\n{top_line}"
            ),
            intent="answer",
            provider="rules",
        )

    # Q89: Today's summary
    if re.search(r"\b(?:aaj\s+ke\s+saare\s+expenses|today'?s?\s+summary|aaj\s+ka\s+summary)\b", lower):
        t_exps = ctx["today_exps"]
        if not t_exps:
            return AiChatResponse(reply="आज अभी तक कोई खर्च दर्ज नहीं हुआ है।" if is_hindi else "No expenses recorded today yet.", intent="answer", provider="rules")
        lines = [f"• {e.title}: ₹{e.amount:,.0f} ({e.category}) — {e.payer.full_name if e.payer else e.paid_by_id}" for e in t_exps]
        return AiChatResponse(
            reply=f"Today's Summary (Total: ₹{ctx['today_total']:,.2f}, {len(t_exps)} txns):\n" + "\n".join(lines),
            intent="answer",
            provider="rules",
        )

    # Keyword / merchant search ("Swiggy par kitna kharch hua?", "Blinkit ke bills")
    kw_match = re.search(r"\b([a-z0-9]{3,20})\s+(?:par|pe|mein|me|ke\s+saare|expenses|bills)\b", lower)
    if kw_match:
        kw = kw_match.group(1)
        if kw not in {"total", "is", "this", "last", "month", "week", "group", "room", "aaj", "kal", "mere"}:
            pool = ctx["month_exps"] if is_this_month else all_expenses
            hits = [e for e in pool if kw in f"{e.title} {e.description or ''}".lower()]
            if hits:
                tot = sum(float(e.amount) for e in hits)
                lines = [f"• {e.title}: ₹{e.amount:,.0f} ({e.expense_date.isoformat()})" for e in hits[:5]]
                return AiChatResponse(
                    reply=f"'{kw.title()}' expenses ({len(hits)}, total ₹{tot:,.2f}):\n" + "\n".join(lines),
                    intent="answer",
                    provider="rules",
                )

    return None
