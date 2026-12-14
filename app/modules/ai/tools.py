"""Gemini NLU + Function-Calling Agent Toolkit for RoomieSplit."""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.modules.ai.schemas import (
    AiChatRequest,
    AiChatResponse,
    AiExpenseDraft,
    AiPendingAction,
)
from app.modules.expenses.models import Expense
from app.modules.settlements.models import Settlement
from app.modules.users.models import User
from app.services.ai_assistant import (
    _BILL_TOPICS,
    _CATEGORY_ALIASES,
    _expense_matches_topic,
    _simplify_debts,
    prefers_hindi,
    room_creator_id,
)
from app.services.gemini_ai import gemini_tool_chat

_ALLOWED_CATEGORIES = (
    "Groceries",
    "Vegetables",
    "Food & Dining",
    "Utilities",
    "Rent",
    "Household",
    "Snacks",
    "Other",
)


GEMINI_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "search_and_filter_expenses",
        "description": (
            "Search and filter room expenses from the database by date range, category, "
            "utility bill topic (electricity, internet, rent, gas, water, maid), payer name, "
            "participant name, keyword, or amount range, and return matching transactions plus totals."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "date_from": {"type": "string", "description": "Optional ISO start date YYYY-MM-DD."},
                "date_to": {"type": "string", "description": "Optional ISO end date YYYY-MM-DD."},
                "category": {"type": "string", "description": "Optional category name (Groceries, Rent, Utilities, Food & Dining, Vegetables, Household, Snacks, Other)."},
                "topic": {"type": "string", "description": "Optional recurring bill topic: electricity, internet, rent, gas, water, maid."},
                "payer_name": {"type": "string", "description": "Optional name/username of who paid."},
                "participant_name": {"type": "string", "description": "Optional name/username included in splits."},
                "personal_only_for_user": {"type": "boolean", "description": "If true, filter expenses split solely for the current user."},
                "search_query": {"type": "string", "description": "Optional keyword to match title or description."},
                "sort_by": {"type": "string", "description": "Sort order: date_desc (default), amount_desc, amount_asc."},
                "limit": {"type": "integer", "description": "Maximum transactions to return (default 20, max 50)."},
            },
        },
    },
    {
        "name": "get_balances_and_settlements",
        "description": (
            "Fetch live roommate net balances (paid, share, net), greedy minimum-transaction "
            "settlement plan (including whether receiver has a UPI ID saved), and settlement "
            "history (pending, approved, denied)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "member_name": {"type": "string", "description": "Optional member name to highlight."},
            },
        },
    },
    {
        "name": "get_budget_and_trends",
        "description": (
            "Get room monthly budget, category budgets, % used, remaining budget, savings vs budget, "
            "this month vs last month comparison, 6-month trend series, recurring bills comparison & "
            "estimated due dates, daily spend average, and end-of-month forecast."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "months_back": {"type": "integer", "description": "Number of past months to inspect (default 6)."},
            },
        },
    },
    {
        "name": "run_room_diagnostics",
        "description": (
            "Run AI financial diagnostics: potential duplicate expenses, unusual spending spikes/outliers, "
            "roommate payment behavior & pending settlement delays, and potential financial disputes."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "calculate_and_simulate",
        "description": (
            "Run exact split math or what-if simulations: equal split, weighted/double-share split, "
            "percentage split, what-if paying X to roommate Y, roommate leaving/joining redistribution, "
            "rent hike impact, daily spend/save projection, historical/future date balance, or specific expense split detail."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "description": (
                        "One of: equal_split, weighted_split, percentage_split, what_if_pay, "
                        "rent_hike, simulate_leave, simulate_join, daily_projection, "
                        "balance_on_date, expense_detail"
                    ),
                },
                "amount": {"type": "number", "description": "Bill/payment amount or delta."},
                "people_count": {"type": "integer", "description": "Number of people splitting."},
                "weights": {"type": "array", "items": {"type": "number"}, "description": "Weights for weighted_split (e.g. [2,1,1,1])."},
                "percentages": {"type": "array", "items": {"type": "number"}, "description": "Percentages for percentage_split (e.g. [50,25,25])."},
                "exclude_names": {"type": "array", "items": {"type": "string"}, "description": "Member names to exclude from split."},
                "include_names": {"type": "array", "items": {"type": "string"}, "description": "Specific member names to include."},
                "target_member_name": {"type": "string", "description": "Member name for what_if_pay or simulate_leave."},
                "days": {"type": "integer", "description": "Days for daily_projection (default 30 or 365)."},
                "target_date": {"type": "string", "description": "ISO date YYYY-MM-DD for balance_on_date."},
                "expense_id": {"type": "integer", "description": "Expense ID for expense_detail."},
                "expense_keyword": {"type": "string", "description": "Expense keyword for expense_detail."},
            },
            "required": ["mode"],
        },
    },
    {
        "name": "prepare_expense_draft",
        "description": (
            "Prepare a new expense draft for user confirmation in the UI (never auto-saves without "
            "confirmation). Use ONLY when the user wants to add/log/record a new expense."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short item/merchant title (e.g. 'Electricity Bill', 'Blinkit Groceries')."},
                "amount": {"type": "number", "description": "Positive numeric rupee amount."},
                "category": {"type": "string", "description": "One of Groceries, Vegetables, Food & Dining, Utilities, Rent, Household, Snacks, Other."},
                "expense_date": {"type": "string", "description": "ISO date YYYY-MM-DD (defaults to today)."},
                "paid_by_name": {"type": "string", "description": "Name of member who paid (defaults to current user)."},
                "split_with_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Explicit participant full names (leave empty [] to split equally among all active members).",
                },
                "excluded_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Member names explicitly excluded (e.g. 'Rahul ko chhor ke').",
                },
                "description": {"type": "string", "description": "Optional note."},
            },
            "required": ["title", "amount"],
        },
    },
    {
        "name": "prepare_room_action",
        "description": (
            "Prepare a safe confirmation card for mutating room state: delete_expense (only last/specific), "
            "update_expense (rename/recategorize/amount), set_budget (monthly or category), "
            "record_settlement (mark payment sent), verify_settlement (receiver approves payment), "
            "or deny_settlement (receiver denies unreceived payment)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action_type": {
                    "type": "string",
                    "description": "One of: delete_expense, update_expense, set_budget, record_settlement, verify_settlement, deny_settlement.",
                },
                "expense_id": {"type": "integer", "description": "Expense ID for delete_expense or update_expense (optional, defaults to matching/latest)."},
                "title": {"type": "string", "description": "New or matching expense title."},
                "amount": {"type": "number", "description": "Amount for settlement/update/matching."},
                "category": {"type": "string", "description": "Target category for update_expense or category budget."},
                "monthly_budget": {"type": "number", "description": "Room monthly budget amount for set_budget."},
                "receiver_name": {"type": "string", "description": "Receiver member name for record_settlement."},
                "payment_mode": {"type": "string", "description": "ONLINE_UPI or OFFLINE_CASH for record_settlement."},
                "notes": {"type": "string", "description": "Reason (for deny_settlement) or payment note."},
                "settlement_id": {"type": "integer", "description": "Settlement ID for verify_settlement or deny_settlement."},
            },
            "required": ["action_type"],
        },
    },
    {
        "name": "generate_export_and_reminder",
        "description": (
            "Generate downloadable/copyable CSV expense export data (export_data) and/or a ready-to-send "
            "WhatsApp/UPI payment reminder text (share_text)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "include_csv": {"type": "boolean", "description": "Set true to generate CSV export_data."},
                "date_from": {"type": "string", "description": "Optional CSV filter start date YYYY-MM-DD."},
                "date_to": {"type": "string", "description": "Optional CSV filter end date YYYY-MM-DD."},
                "category": {"type": "string", "description": "Optional CSV filter category."},
                "reminder_for_name": {"type": "string", "description": "Member name (or empty for all debtors) to generate payment reminder message."},
            },
        },
    },
]


class GeminiRoomToolkit:
    """Stateful per-request tool executor that bridges Gemini with room DB state."""

    def __init__(
        self,
        *,
        request: AiChatRequest,
        db: Session,
        ctx: dict[str, Any],
        is_hindi: bool,
    ) -> None:
        self.request = request
        self.db = db
        self.ctx = ctx
        self.is_hindi = is_hindi
        self.member_rows: list[dict[str, Any]] = ctx["member_rows"]
        self.all_expenses: list[Expense] = ctx["all_expenses"]
        self.settlements: list[Settlement] = ctx["settlements"]
        self.balances = ctx["balances"]
        self.current_user: User = ctx["current_user"]
        self.today: date = ctx["today"]

        self.intent: str = "answer"
        self.draft: AiExpenseDraft | None = None
        self.missing_fields: list[str] = []
        self.pending_action: AiPendingAction | None = None
        self.export_data: str | None = None
        self.share_text: str | None = None
        self.duplicate_expense_id: int | None = None
        self.duplicate_message: str | None = None

    def _find_member(self, name: str | None) -> dict[str, Any] | None:
        if not name:
            return None
        needle = name.strip().lower()
        if not needle:
            return None
        if needle in {"me", "myself", "i", "main", "mai", "mere", "mera", "meri", "khud"}:
            return next(
                (m for m in self.member_rows if m["id"] == self.current_user.id),
                None,
            )
        for m in self.member_rows:
            full = str(m["name"] or "").strip().lower()
            username = str(m.get("username") or "").strip().lower()
            first = full.split()[0] if full else ""
            if needle in {full, username, first}:
                return m
        for m in self.member_rows:
            full = str(m["name"] or "").strip().lower()
            if needle in full:
                return m
        return None

    def _normalize_category(self, raw: str | None) -> str:
        if not raw:
            return "Other"
        cleaned = raw.strip()
        for allowed in _ALLOWED_CATEGORIES:
            if cleaned.lower() == allowed.lower():
                return allowed
        return _CATEGORY_ALIASES.get(cleaned.lower(), "Other")

    @staticmethod
    def _parse_iso_date(raw: str | None) -> date | None:
        if not raw:
            return None
        try:
            return date.fromisoformat(str(raw).strip()[:10])
        except ValueError:
            return None

    def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"error": f"Unknown tool: {name}"}
        return handler(args or {})

    def _tool_search_and_filter_expenses(self, args: dict[str, Any]) -> dict[str, Any]:
        filtered = list(self.all_expenses)
        d_from = self._parse_iso_date(args.get("date_from"))
        d_to = self._parse_iso_date(args.get("date_to"))
        if d_from:
            filtered = [e for e in filtered if e.expense_date >= d_from]
        if d_to:
            filtered = [e for e in filtered if e.expense_date <= d_to]

        raw_cat = args.get("category")
        if raw_cat:
            canon_cat = self._normalize_category(str(raw_cat))
            filtered = [e for e in filtered if e.category == canon_cat]

        raw_topic = str(args.get("topic") or "").strip().lower()
        if raw_topic and raw_topic in _BILL_TOPICS:
            filtered = [e for e in filtered if _expense_matches_topic(e, raw_topic)]

        payer_name = args.get("payer_name")
        if payer_name:
            pm = self._find_member(str(payer_name))
            if pm:
                filtered = [e for e in filtered if e.paid_by_id == pm["id"]]

        part_name = args.get("participant_name")
        if part_name:
            pm = self._find_member(str(part_name))
            if pm:
                filtered = [
                    e for e in filtered if any(s.user_id == pm["id"] for s in e.splits)
                ]

        if args.get("personal_only_for_user"):
            filtered = [
                e
                for e in filtered
                if len(e.splits) == 1 and e.splits[0].user_id == self.current_user.id
            ]

        q = str(args.get("search_query") or "").strip().lower()
        if q:
            filtered = [
                e
                for e in filtered
                if q in (e.title or "").lower()
                or q in (e.description or "").lower()
                or q in (e.category or "").lower()
            ]

        sort_by = str(args.get("sort_by") or "date_desc").lower()
        if sort_by == "amount_desc":
            filtered.sort(key=lambda e: float(e.amount), reverse=True)
        elif sort_by == "amount_asc":
            filtered.sort(key=lambda e: float(e.amount))
        else:
            filtered.sort(key=lambda e: (e.expense_date, e.id), reverse=True)

        limit = min(50, max(1, int(args.get("limit") or 20)))
        total = round(sum(float(e.amount) for e in filtered), 2)
        by_cat: dict[str, float] = {}
        for e in filtered:
            by_cat[e.category] = round(by_cat.get(e.category, 0.0) + float(e.amount), 2)

        return {
            "match_count": len(filtered),
            "total_amount": total,
            "average_amount": round(total / len(filtered), 2) if filtered else 0.0,
            "category_breakdown": by_cat,
            "expenses": [
                {
                    "id": e.id,
                    "title": e.title,
                    "amount": round(float(e.amount), 2),
                    "category": e.category,
                    "date": e.expense_date.isoformat(),
                    "paid_by": e.payer.full_name if e.payer else str(e.paid_by_id),
                    "paid_by_id": e.paid_by_id,
                    "description": e.description,
                    "splits": [
                        {
                            "user_id": s.user_id,
                            "name": s.user.full_name if s.user else str(s.user_id),
                            "share": round(float(s.share_amount), 2),
                        }
                        for s in e.splits
                    ],
                }
                for e in filtered[:limit]
            ],
        }

    def _tool_get_balances_and_settlements(self, args: dict[str, Any]) -> dict[str, Any]:
        highlight = self._find_member(args.get("member_name"))
        upi_by_id = {m["id"]: m.get("upi_id") for m in self.member_rows}
        return {
            "current_user_id": self.current_user.id,
            "current_user_name": self.current_user.full_name,
            "highlighted_member": highlight["name"] if highlight else None,
            "total_room_expenses": round(float(self.balances.total_room_expenses), 2),
            "member_balances": [
                {
                    "user_id": mb.user_id,
                    "name": mb.user.full_name,
                    "total_paid": round(float(mb.total_paid), 2),
                    "total_share": round(float(mb.total_share), 2),
                    "net_balance": round(float(mb.net_balance), 2),
                    "has_upi": bool(upi_by_id.get(mb.user_id)),
                }
                for mb in self.balances.member_balances
            ],
            "suggested_settlements": [
                {
                    "from_id": s.from_user.id,
                    "from_name": s.from_user.full_name,
                    "to_id": s.to_user.id,
                    "to_name": s.to_user.full_name,
                    "amount": round(float(s.amount), 2),
                    "receiver_has_upi": bool(upi_by_id.get(s.to_user.id)),
                }
                for s in self.balances.suggested_settlements
            ],
            "settlement_history": [
                {
                    "id": s.id,
                    "payer": s.payer.full_name if s.payer else str(s.payer_id),
                    "payer_id": s.payer_id,
                    "receiver": s.receiver.full_name if s.receiver else str(s.receiver_id),
                    "receiver_id": s.receiver_id,
                    "amount": round(float(s.amount), 2),
                    "status": getattr(s, "status", None) or ("APPROVED" if s.is_verified else "PENDING"),
                    "payment_mode": getattr(s, "payment_mode", None),
                    "denied_reason": getattr(s, "denied_reason", None),
                    "is_verified": bool(s.is_verified),
                    "notes": s.notes,
                    "settled_at": s.settled_at.isoformat() if s.settled_at else None,
                }
                for s in self.settlements[:25]
            ],
        }

    def _tool_get_budget_and_trends(self, args: dict[str, Any]) -> dict[str, Any]:
        del args
        days_elapsed = max(1, self.ctx["days_elapsed"])
        days_in_month = self.ctx["days_in_month"]
        month_total = round(float(self.ctx["month_total"]), 2)
        last_month_total = round(float(self.ctx["last_month_total"]), 2)
        monthly_budget = self.ctx["monthly_budget"]
        daily_avg = round(month_total / days_elapsed, 2)
        projected_month = round(daily_avg * days_in_month, 2)

        cat_budgets: dict[str, float] = self.ctx["category_budgets"] or {}
        cats_month: dict[str, float] = self.ctx["cats_month"] or {}
        exceeded_cats = [
            {
                "category": c,
                "spent": round(cats_month.get(c, 0.0), 2),
                "budget": round(limit, 2),
                "over_by": round(cats_month.get(c, 0.0) - limit, 2),
            }
            for c, limit in cat_budgets.items()
            if cats_month.get(c, 0.0) > limit
        ]

        recurring_out: dict[str, Any] = {}
        for k, v in self.ctx["recurring_bills"].items():
            cur_list = v.get("current_month") or []
            last_list = v.get("last_month") or []
            latest: Expense | None = v.get("latest")
            recurring_out[k] = {
                "label": v["label"],
                "this_month": round(sum(float(e.amount) for e in cur_list), 2),
                "last_month": round(sum(float(e.amount) for e in last_list), 2),
                "avg_amount": round(float(v.get("avg_amount") or 0.0), 2),
                "is_pending_this_month": not bool(v.get("paid_this_month")),
                "next_due_date": v["next_due_date"].isoformat() if v.get("next_due_date") else None,
                "last_payer": (latest.payer.full_name if latest and latest.payer else None),
            }

        return {
            "today": self.today.isoformat(),
            "days_elapsed": days_elapsed,
            "days_remaining": self.ctx["days_remaining"],
            "monthly_budget": monthly_budget,
            "suggested_budget": self.ctx["suggested_budget"],
            "budget_used_percent": (
                round((month_total / monthly_budget) * 100.0, 1)
                if monthly_budget and monthly_budget > 0
                else None
            ),
            "remaining_budget": (
                round(monthly_budget - month_total, 2)
                if monthly_budget is not None
                else None
            ),
            "category_budgets": cat_budgets,
            "exceeded_categories": exceeded_cats,
            "this_month_total": month_total,
            "last_month_total": last_month_total,
            "month_over_month_delta": round(month_total - last_month_total, 2),
            "today_total": round(float(self.ctx["today_total"]), 2),
            "yesterday_total": round(float(self.ctx["yesterday_total"]), 2),
            "last_7_days_total": round(float(self.ctx["week_total"]), 2),
            "prev_7_days_total": round(float(self.ctx["prev_week_total"]), 2),
            "daily_average_this_month": daily_avg,
            "projected_month_end_total": projected_month,
            "this_month_categories": {k: round(v, 2) for k, v in cats_month.items()},
            "last_month_categories": {
                k: round(v, 2) for k, v in (self.ctx["cats_last_month"] or {}).items()
            },
            "months_6_series": self.ctx["months_6"],
            "recurring_bills": recurring_out,
        }

    def _tool_run_room_diagnostics(self, _args: dict[str, Any]) -> dict[str, Any]:
        dups = [
            {
                "title": a.title,
                "amount": round(float(a.amount), 2),
                "date_1": a.expense_date.isoformat(),
                "date_2": b.expense_date.isoformat(),
            }
            for a, b in self.ctx["duplicates"][:8]
        ]
        anomalies = [
            {
                "id": item["expense"].id,
                "title": item["expense"].title,
                "category": item["expense"].category,
                "amount": round(float(item["expense"].amount), 2),
                "date": item["expense"].expense_date.isoformat(),
                "reason": item.get("reason", ""),
            }
            for item in self.ctx["anomalies"][:8]
        ]
        pending_settle = [
            {
                "settlement_id": s.id,
                "payer": s.payer.full_name if s.payer else str(s.payer_id),
                "receiver": s.receiver.full_name if s.receiver else str(s.receiver_id),
                "amount": round(float(s.amount), 2),
                "payment_mode": getattr(s, "payment_mode", None),
                "settled_at": s.settled_at.isoformat() if s.settled_at else None,
            }
            for s in self.ctx["pending_settlements"]
        ]
        denied_settle = [
            {
                "settlement_id": s.id,
                "payer": s.payer.full_name if s.payer else str(s.payer_id),
                "receiver": s.receiver.full_name if s.receiver else str(s.receiver_id),
                "amount": round(float(s.amount), 2),
                "reason": getattr(s, "denied_reason", None),
            }
            for s in self.ctx.get("denied_settlements", [])
        ]
        return {
            "duplicate_candidates": dups,
            "spending_outliers": anomalies,
            "pending_settlements_awaiting_verification": pending_settle,
            "denied_settlements": denied_settle,
            "expense_count_by_member": self.ctx["paid_counts"],
        }

    def _tool_calculate_and_simulate(self, args: dict[str, Any]) -> dict[str, Any]:
        mode = str(args.get("mode") or "equal_split").strip().lower()
        amt = float(args.get("amount") or 0.0)
        name_map = {m["id"]: m["name"] for m in self.member_rows}
        base_net = {mb.user_id: float(mb.net_balance) for mb in self.balances.member_balances}

        if mode == "equal_split":
            included = self.member_rows
            if args.get("include_names"):
                targets = [self._find_member(n) for n in args["include_names"]]
                included = [t for t in targets if t is not None] or included
            elif args.get("exclude_names"):
                excl = {
                    t["id"]
                    for t in (self._find_member(n) for n in args["exclude_names"])
                    if t is not None
                }
                included = [m for m in included if m["id"] not in excl] or included
            cnt = int(args.get("people_count") or len(included) or 1)
            per = round(amt / max(1, cnt), 2)
            return {
                "mode": mode,
                "total": amt,
                "people_count": cnt,
                "per_person": per,
                "participants": [m["name"] for m in included],
            }

        if mode == "weighted_split":
            weights = [float(w) for w in (args.get("weights") or [2, 1, 1, 1])]
            total_w = sum(weights) or 1.0
            return {
                "mode": mode,
                "total": amt,
                "weights": weights,
                "shares": [round(amt * w / total_w, 2) for w in weights],
            }

        if mode == "percentage_split":
            pcts = [float(p) for p in (args.get("percentages") or [])]
            return {
                "mode": mode,
                "total": amt,
                "percentages": pcts,
                "sum_percent": round(sum(pcts), 2),
                "shares": [round(amt * p / 100.0, 2) for p in pcts],
            }

        if mode == "what_if_pay":
            target = self._find_member(args.get("target_member_name"))
            if not target:
                return {"error": "Target roommate not found for what_if_pay."}
            sim = dict(base_net)
            sim[self.current_user.id] = round(sim.get(self.current_user.id, 0.0) + amt, 2)
            sim[target["id"]] = round(sim.get(target["id"], 0.0) - amt, 2)
            return {
                "mode": mode,
                "paid_by": self.current_user.full_name,
                "paid_to": target["name"],
                "payment_amount": amt,
                "new_user_net_balance": sim[self.current_user.id],
                "new_target_net_balance": sim[target["id"]],
                "updated_settlement_plan": _simplify_debts(sim, name_map),
            }

        if mode == "rent_hike":
            rent_info = self.ctx["recurring_bills"].get("rent")
            cur_rent = 0.0
            if rent_info:
                cur_list = rent_info.get("current_month") or []
                last_list = rent_info.get("last_month") or []
                if cur_list:
                    cur_rent = sum(float(e.amount) for e in cur_list)
                elif last_list:
                    cur_rent = sum(float(e.amount) for e in last_list)
                elif rent_info.get("latest") is not None:
                    cur_rent = float(rent_info["latest"].amount)
            n = max(1, len(self.member_rows))
            new_rent = cur_rent + amt
            return {
                "mode": mode,
                "current_rent": round(cur_rent, 2),
                "rent_increase": round(amt, 2),
                "new_rent": round(new_rent, 2),
                "old_per_person": round(cur_rent / n, 2),
                "new_per_person": round(new_rent / n, 2),
                "extra_per_person": round(amt / n, 2),
                "member_count": n,
            }

        if mode == "simulate_leave":
            leaving = self._find_member(args.get("target_member_name"))
            rem = max(1, len(self.member_rows) - (1 if leaving else 0))
            base_m = float(self.ctx["month_total"] or self.ctx["last_month_total"] or 0.0)
            old_n = max(1, len(self.member_rows))
            return {
                "mode": mode,
                "leaving_member": leaving["name"] if leaving else args.get("target_member_name"),
                "current_member_count": old_n,
                "new_member_count": rem,
                "monthly_room_spend_baseline": round(base_m, 2),
                "old_per_person_monthly": round(base_m / old_n, 2),
                "new_per_person_monthly": round(base_m / rem, 2),
                "net_balance_to_settle_before_exit": (
                    round(base_net.get(leaving["id"], 0.0), 2) if leaving else None
                ),
            }

        if mode == "simulate_join":
            extra = int(args.get("people_count") or 1)
            old_n = max(1, len(self.member_rows))
            new_n = old_n + extra
            base_m = float(self.ctx["month_total"] or self.ctx["last_month_total"] or 0.0)
            return {
                "mode": mode,
                "old_member_count": old_n,
                "new_member_count": new_n,
                "old_per_person_monthly": round(base_m / old_n, 2),
                "new_per_person_monthly": round(base_m / new_n, 2),
            }

        if mode == "daily_projection":
            days = max(1, int(args.get("days") or 30))
            return {
                "mode": mode,
                "daily_amount": round(amt, 2),
                "days": days,
                "projected_total": round(amt * days, 2),
                "monthly_30d": round(amt * 30, 2),
                "yearly_365d": round(amt * 365, 2),
            }

        if mode == "balance_on_date":
            t_date = self._parse_iso_date(args.get("target_date")) or self.today
            exps_until = [e for e in self.all_expenses if e.expense_date <= t_date]
            paid_map = {m["id"]: 0.0 for m in self.member_rows}
            share_map = {m["id"]: 0.0 for m in self.member_rows}
            for e in exps_until:
                if e.paid_by_id in paid_map:
                    paid_map[e.paid_by_id] += float(e.amount)
                for s in e.splits:
                    if s.user_id in share_map:
                        share_map[s.user_id] += float(s.share_amount)
            for st in self.ctx["verified_settlements"]:
                if st.settled_at and st.settled_at.date() <= t_date:
                    paid_map[st.payer_id] = paid_map.get(st.payer_id, 0.0) + float(st.amount)
                    share_map[st.receiver_id] = share_map.get(st.receiver_id, 0.0) + float(st.amount)
            net_on_date = {uid: round(paid_map[uid] - share_map[uid], 2) for uid in paid_map}
            return {
                "mode": mode,
                "target_date": t_date.isoformat(),
                "balances": [
                    {"name": name_map[uid], "net_balance": val}
                    for uid, val in net_on_date.items()
                ],
                "suggested_settlements": _simplify_debts(net_on_date, name_map),
            }

        if mode == "expense_detail":
            eid = args.get("expense_id")
            kw = str(args.get("expense_keyword") or "").strip().lower()
            target_exp = next((e for e in self.all_expenses if eid and e.id == int(eid)), None)
            if not target_exp and kw:
                target_exp = next((e for e in self.all_expenses if kw in e.title.lower()), None)
            if not target_exp and self.all_expenses:
                target_exp = self.all_expenses[0]
            if not target_exp:
                return {"error": "No expenses found."}
            return {
                "mode": mode,
                "id": target_exp.id,
                "title": target_exp.title,
                "amount": round(float(target_exp.amount), 2),
                "category": target_exp.category,
                "date": target_exp.expense_date.isoformat(),
                "paid_by": target_exp.payer.full_name if target_exp.payer else str(target_exp.paid_by_id),
                "splits": [
                    {
                        "name": s.user.full_name if s.user else str(s.user_id),
                        "share_amount": round(float(s.share_amount), 2),
                    }
                    for s in target_exp.splits
                ],
            }

        return {"error": f"Unsupported calculation mode: {mode}"}

    def _tool_prepare_expense_draft(self, args: dict[str, Any]) -> dict[str, Any]:
        title = str(args.get("title") or "").strip()[:120]
        raw_amount = args.get("amount")
        amount = float(raw_amount) if raw_amount is not None else None
        if amount is not None and amount <= 0:
            amount = None
        category = self._normalize_category(args.get("category"))
        exp_date = self._parse_iso_date(args.get("expense_date")) or self.today

        payer_member = self._find_member(args.get("paid_by_name")) or self._find_member("me")
        payer_id = payer_member["id"] if payer_member else self.current_user.id
        payer_name = payer_member["name"] if payer_member else self.current_user.full_name

        split_ids: list[int] = []
        split_names: list[str] = []
        excluded = {
            m["id"]
            for m in (self._find_member(n) for n in (args.get("excluded_names") or []))
            if m is not None
        }
        if excluded:
            for m in self.member_rows:
                if m["id"] not in excluded:
                    split_ids.append(m["id"])
                    split_names.append(m["name"])
        elif args.get("split_with_names"):
            for raw_n in args["split_with_names"]:
                m = self._find_member(str(raw_n))
                if m and m["id"] not in split_ids:
                    split_ids.append(m["id"])
                    split_names.append(m["name"])

        draft = AiExpenseDraft(
            title=title or None,
            amount=round(amount, 2) if amount else None,
            category=category,
            expense_date=exp_date,
            description=(str(args.get("description") or "").strip()[:300] or None),
            paid_by_id=payer_id,
            paid_by_name=payer_name,
            split_user_ids=split_ids,
            split_with_names=split_names,
        )
        missing: list[str] = []
        if not draft.title:
            missing.append("title")
        if draft.amount is None or draft.amount <= 0:
            missing.append("amount")

        self.draft = draft
        self.missing_fields = missing
        if missing:
            self.intent = "needs_details"
            return {"status": "needs_details", "missing_fields": missing, "draft": draft.model_dump(mode="json")}

        norm_title = re.sub(r"[^a-z0-9]+", " ", (draft.title or "").lower()).strip()
        dup = None
        for e in self.all_expenses:
            if (
                abs(float(e.amount) - (draft.amount or 0.0)) <= 0.01
                and abs((e.expense_date - exp_date).days) <= 1
            ):
                e_title = re.sub(r"[^a-z0-9]+", " ", (e.title or "").lower()).strip()
                if not norm_title or norm_title in e_title or e_title in norm_title:
                    dup = e
                    break
        if dup is not None:
            self.intent = "duplicate_warning"
            self.duplicate_expense_id = dup.id
            self.duplicate_message = f"Similar expense '{dup.title}' (₹{dup.amount:.2f}) already exists on {dup.expense_date.isoformat()}."
            return {"status": "duplicate_warning", "duplicate_expense_id": dup.id, "duplicate_message": self.duplicate_message}

        self.intent = "create_expense"
        return {
            "status": "draft_ready_for_user_confirmation",
            "draft": draft.model_dump(mode="json"),
            "note": "Tell the user the draft is ready on screen and ask them to tap Add to save it.",
        }

    def _tool_prepare_room_action(self, args: dict[str, Any]) -> dict[str, Any]:
        action_type = str(args.get("action_type") or "").strip().lower()

        if action_type == "delete_expense":
            if not self.all_expenses:
                return {"error": "No expenses exist in this room."}
            eid = args.get("expense_id")
            if eid is not None:
                target = next((e for e in self.all_expenses if e.id == int(eid)), None)
                if target is None:
                    return {"error": f"Expense id={eid} not found in this room."}
            else:
                target = self.all_expenses[0]
            if target.paid_by_id != self.current_user.id:
                return {
                    "error": f"Only the payer ({target.payer.full_name if target.payer else target.paid_by_id}) can delete '{target.title}'."
                }
            summary = f"Delete '{target.title}' (₹{target.amount:.2f}, {target.category})"
            self.pending_action = AiPendingAction(
                action_type="delete_expense",
                target_id=target.id,
                summary=summary,
                payload={"expense_id": target.id, "title": target.title, "amount": float(target.amount)},
            )
            self.intent = "confirm_action"
            return {"status": "awaiting_user_confirmation", "summary": summary}

        if action_type == "update_expense":
            if not self.all_expenses:
                return {"error": "No expenses exist to update."}
            eid = args.get("expense_id")
            amt = float(args["amount"]) if args.get("amount") is not None else None
            candidates = self.all_expenses
            if eid is not None:
                target = next((e for e in candidates if e.id == int(eid)), None)
                if target is None:
                    return {"error": f"Expense id={eid} not found in this room."}
            else:
                target = (
                    next((e for e in candidates if abs(float(e.amount) - amt) <= 1.0), None)
                    if amt is not None
                    else None
                ) or candidates[0]

            is_creator = room_creator_id(target) == self.current_user.id
            if target.paid_by_id != self.current_user.id and not is_creator:
                return {
                    "error": f"Only the payer or room creator can edit '{target.title}'."
                }
            new_cat = self._normalize_category(args.get("category")) if args.get("category") else target.category
            new_title = str(args.get("title") or target.title).strip()
            summary = f"Update '{target.title}' → category={new_cat}"
            self.pending_action = AiPendingAction(
                action_type="update_expense",
                target_id=target.id,
                summary=summary,
                payload={"expense_id": target.id, "category": new_cat, "title": new_title},
            )
            self.intent = "confirm_action"
            return {"status": "awaiting_user_confirmation", "summary": summary}

        if action_type == "set_budget":
            mb = args.get("monthly_budget")
            cb = args.get("category_budgets") if isinstance(args.get("category_budgets"), dict) else None
            cat = args.get("category")
            amt = args.get("amount")
            payload: dict[str, Any] = {}
            if cb:
                payload["category_budgets"] = {self._normalize_category(k): round(float(v), 2) for k, v in cb.items()}
                summary = f"Set category budget: {payload['category_budgets']}"
            elif cat and amt:
                canon = self._normalize_category(str(cat))
                payload["category_budgets"] = {canon: round(float(amt), 2)}
                summary = f"Set {canon} budget to ₹{float(amt):,.0f}/month"
            elif mb or amt:
                val = round(float(mb or amt), 2)
                payload["monthly_budget"] = val
                summary = f"Set monthly room budget to ₹{val:,.0f}"
            else:
                return {"error": "Missing budget amount."}
            self.pending_action = AiPendingAction(
                action_type="set_budget",
                summary=summary,
                payload=payload,
            )
            self.intent = "confirm_action"
            return {"status": "awaiting_user_confirmation", "summary": summary}

        if action_type == "record_settlement":
            rec = self._find_member(args.get("receiver_name"))
            if not rec or rec["id"] == self.current_user.id:
                return {"error": "Specify a valid roommate receiver_name."}
            amt = float(args.get("amount") or 0.0)
            if amt <= 0:
                return {"error": "Specify positive settlement amount."}
            mode = str(args.get("payment_mode") or "OFFLINE_CASH").upper()
            if mode not in {"ONLINE_UPI", "OFFLINE_CASH"}:
                mode = "OFFLINE_CASH"
            summary = f"Record ₹{amt:.2f} settlement payment to {rec['name']} ({mode})"
            self.pending_action = AiPendingAction(
                action_type="record_settlement",
                target_id=rec["id"],
                summary=summary,
                payload={
                    "receiver_id": rec["id"],
                    "receiver_name": rec["name"],
                    "amount": round(amt, 2),
                    "payment_mode": mode,
                    "notes": args.get("notes") or "Recorded via AI Chat",
                },
            )
            self.intent = "confirm_action"
            return {"status": "awaiting_user_confirmation", "summary": summary}

        if action_type in {"verify_settlement", "deny_settlement"}:
            sid = args.get("settlement_id")
            pending_for_me = [
                s
                for s in self.ctx["pending_settlements"]
                if s.receiver_id == self.current_user.id
            ]
            target_s = next((s for s in pending_for_me if sid and s.id == int(sid)), None)
            if not target_s and sid is None and pending_for_me:
                target_s = pending_for_me[0]
            if not target_s:
                return {"error": "No pending settlement waiting for your approval."}
            verb = "Approve" if action_type == "verify_settlement" else "Deny"
            summary = f"{verb} ₹{target_s.amount:.2f} settlement from {target_s.payer.full_name}"
            self.pending_action = AiPendingAction(
                action_type=action_type,
                target_id=target_s.id,
                summary=summary,
                payload={"settlement_id": target_s.id, "reason": args.get("notes")},
            )
            self.intent = "confirm_action"
            return {"status": "awaiting_user_confirmation", "summary": summary}

        return {"error": f"Unsupported action_type: {action_type}"}

    def _tool_generate_export_and_reminder(self, args: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if args.get("include_csv"):
            d_from = self._parse_iso_date(args.get("date_from"))
            d_to = self._parse_iso_date(args.get("date_to"))
            cat = self._normalize_category(args["category"]) if args.get("category") else None
            exps = [
                e
                for e in self.all_expenses
                if (not d_from or e.expense_date >= d_from)
                and (not d_to or e.expense_date <= d_to)
                and (not cat or e.category == cat)
            ]
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["ID", "Date", "Title", "Category", "Amount", "Paid By"])
            for e in exps:
                w.writerow([
                    e.id,
                    e.expense_date.isoformat(),
                    e.title,
                    e.category,
                    f"{e.amount:.2f}",
                    e.payer.full_name if e.payer else e.paid_by_id,
                ])
            self.export_data = buf.getvalue()
            out["export_row_count"] = len(exps)
            out["export_ready"] = True

        rem_name = args.get("reminder_for_name")
        if rem_name is not None or not args.get("include_csv"):
            target = self._find_member(str(rem_name)) if rem_name else None
            lines: list[str] = []
            for s in self.balances.suggested_settlements:
                if target and s.from_user.id != target["id"]:
                    continue
                if s.to_user.id == self.current_user.id or target is not None:
                    upi_note = f" (UPI: {s.to_user.upi_id})" if getattr(s.to_user, "upi_id", None) else ""
                    lines.append(
                        f"Hi {s.from_user.full_name}, friendly reminder for your pending RoomieSplit balance of ₹{s.amount:.2f} to {s.to_user.full_name}{upi_note}."
                    )
            if lines:
                self.share_text = "\n".join(lines)
                out["reminder_text"] = self.share_text
            else:
                out["reminder_text"] = "No pending dues found for reminder."
        return out


def run_gemini_agent(
    *,
    request: AiChatRequest,
    db: Session,
    ctx: dict[str, Any],
) -> AiChatResponse | None:
    """Analyze ANY user query via Gemini, execute needed tools, and return Markdown AiChatResponse."""
    is_hi = prefers_hindi(request.message, request.language)
    cur_user: User = ctx["current_user"]
    member_list = ", ".join(
        f"{m['name']} (@{m['username']}, id={m['id']})" for m in ctx["member_rows"]
    )

    draft_note = ""
    if request.draft is not None:
        draft_note = (
            f"\nCurrently open pending expense draft: title={request.draft.title}, "
            f"amount={request.draft.amount}, category={request.draft.category}, "
            f"date={request.draft.expense_date}, paid_by={request.draft.paid_by_name}, "
            f"split_with={request.draft.split_with_names or 'Everyone'}. "
            "If the user modifies it, call prepare_expense_draft with updated fields.\n"
        )

    system_instruction = (
        "You are RoomieSplit's intelligent multilingual AI agent for shared roommate finances.\n"
        "PROCESS FOR EVERY MESSAGE:\n"
        "1. Understand the user's true intent even from casual Hindi, Hinglish, English, slang, or typos.\n"
        "2. Translate/normalize their goal into concrete actions and ALWAYS call the provided tools "
        "to inspect room expenses, balances, settlements, budgets, diagnostics, calculators/simulations, "
        "exports/reminders, OR prepare safe expense drafts / room actions.\n"
        "3. Never guess or fabricate room numbers, member balances, or transaction lists — always fetch via tools.\n"
        "4. You may call multiple tools in sequence when a question combines multiple aspects.\n"
        "5. Respond cleanly in the user's language/script style (Hindi/Hinglish when they speak Hindi/Hinglish, else English).\n"
        "MARKDOWN FORMATTING RULE (the mobile app renders your response as rich Markdown):\n"
        "- Choose the best visual structure for the content: `###` headings, `**bold**` figures, "
        "GFM tables (`| Col | Col |`), fenced code blocks (```` ``` ````) for ASCII bar charts, "
        "bullet lists, and `>` blockquotes for highlights or tips.\n"
        "- Never claim a draft or pending action was already saved; clearly tell the user to tap the confirmation button.\n\n"
        f"Today's date: {ctx['today'].isoformat()}\n"
        f"Requested language code: {request.language}\n"
        f"Current user: {cur_user.full_name} (@{cur_user.username}, id={cur_user.id})\n"
        f"Room members: {member_list}\n"
        f"{draft_note}"
    )

    contents: list[dict[str, Any]] = []
    for item in request.history[-10:]:
        role = "model" if item.role == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": item.content[:600]}]})
    contents.append({"role": "user", "parts": [{"text": request.message}]})

    toolkit = GeminiRoomToolkit(request=request, db=db, ctx=ctx, is_hindi=is_hi)
    reply_text = gemini_tool_chat(
        system_instruction=system_instruction,
        contents=contents,
        tools=GEMINI_TOOL_DECLARATIONS,
        tool_executor=toolkit.execute,
    )
    if not reply_text:
        return None

    return AiChatResponse(
        reply=reply_text,
        intent=toolkit.intent,
        missing_fields=toolkit.missing_fields,
        draft=toolkit.draft,
        pending_action=toolkit.pending_action,
        export_data=toolkit.export_data,
        share_text=toolkit.share_text,
        duplicate_expense_id=toolkit.duplicate_expense_id,
        duplicate_message=toolkit.duplicate_message,
        provider="gemini",
    )
