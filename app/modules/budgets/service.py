"""Business logic for room/member budgets, utilization tracking, alerts, and history."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
import json

from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.modules.audit.service import AuditService
from app.modules.budgets.models import BudgetHistory
from app.modules.budgets.repository import BudgetRepository
from app.modules.budgets.schemas import (
    BudgetHistoryOut,
    BudgetUtilizationOut,
    CategoryBudgetStatus,
    RoomBudgetOut,
    RoomBudgetUpdate,
)
from app.shared.permissions import require_active_room_member
from app.shared.utils import parse_category_budgets, to_decimal


class BudgetService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = BudgetRepository(db)
        self.audit = AuditService(db)

    def get_budget(self, room_id: int, user_id: int) -> RoomBudgetOut:
        require_active_room_member(self.db, room_id, user_id)
        room = self.repo.get_room(room_id)
        if room is None:
            raise NotFoundError("Room not found")
        return RoomBudgetOut(
            room_id=room.id,
            monthly_budget=(
                float(to_decimal(room.monthly_budget))
                if room.monthly_budget is not None
                else None
            ),
            category_budgets=parse_category_budgets(room.category_budgets_json),
        )

    def update_budget(
        self, room_id: int, user_id: int, budget_in: RoomBudgetUpdate
    ) -> RoomBudgetOut:
        require_active_room_member(self.db, room_id, user_id)
        room = self.repo.get_room(room_id)
        if room is None:
            raise NotFoundError("Room not found")

        if budget_in.monthly_budget is not None:
            room.monthly_budget = to_decimal(budget_in.monthly_budget)
        if budget_in.category_budgets is not None:
            existing = parse_category_budgets(room.category_budgets_json)
            for k, v in budget_in.category_budgets.items():
                if v is not None and v >= 0:
                    existing[str(k)] = float(to_decimal(v))
            room.category_budgets_json = json.dumps(existing)

        self.repo.add_history(
            BudgetHistory(
                room_id=room.id,
                changed_by_id=user_id,
                monthly_budget=room.monthly_budget,
                category_budgets_json=room.category_budgets_json,
            )
        )
        self.audit.record(
            action="BUDGET_UPDATED",
            entity_type="room",
            entity_id=room.id,
            actor_user_id=user_id,
            room_id=room.id,
            details={
                "monthly_budget": str(room.monthly_budget) if room.monthly_budget is not None else None,
            },
        )
        self.db.commit()
        self.db.refresh(room)
        return RoomBudgetOut(
            room_id=room.id,
            monthly_budget=(
                float(to_decimal(room.monthly_budget))
                if room.monthly_budget is not None
                else None
            ),
            category_budgets=parse_category_budgets(room.category_budgets_json),
        )

    def update_member_budget(
        self, room_id: int, user_id: int, member_budget: float
    ) -> dict:
        mem = require_active_room_member(self.db, room_id, user_id)
        mem.member_budget = to_decimal(member_budget)
        self.db.commit()
        return {"room_id": room_id, "user_id": user_id, "member_budget": float(to_decimal(mem.member_budget))}

    def list_history(self, room_id: int, user_id: int) -> list[BudgetHistoryOut]:
        require_active_room_member(self.db, room_id, user_id)
        return [BudgetHistoryOut.model_validate(h) for h in self.repo.list_history(room_id)]

    def get_utilization(self, room_id: int, user_id: int) -> BudgetUtilizationOut:
        mem = require_active_room_member(self.db, room_id, user_id)
        room = self.repo.get_room(room_id)
        if room is None:
            raise NotFoundError("Room not found")

        today = date.today()
        cur_start = today.replace(day=1)
        prev_year = today.year - 1 if today.month == 1 else today.year
        prev_month = 12 if today.month == 1 else today.month - 1
        prev_start = date(prev_year, prev_month, 1)

        exps = self.repo.list_expenses_between(room_id, prev_start, today)
        cur_total = Decimal("0.00")
        prev_total = Decimal("0.00")
        member_share = Decimal("0.00")
        cat_spent: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))

        for e in exps:
            amt = to_decimal(e.base_amount or e.amount)
            if e.expense_date >= cur_start:
                cur_total += amt
                cat_spent[e.category] += amt
                for s in e.splits:
                    if s.user_id == user_id:
                        member_share += to_decimal(s.share_amount)
            else:
                prev_total += amt

        monthly_budget_dec = (
            to_decimal(room.monthly_budget) if room.monthly_budget is not None else None
        )
        remaining: float | None = None
        used_pct: float | None = None
        exceeded = False
        alerts: list[str] = []

        if monthly_budget_dec is not None and monthly_budget_dec > Decimal("0.00"):
            remaining = float(monthly_budget_dec - cur_total)
            used_pct = round(float(cur_total / monthly_budget_dec * Decimal("100")), 1)
            exceeded = cur_total > monthly_budget_dec
            if exceeded:
                alerts.append(f"Room monthly budget exceeded ({used_pct}% used).")
            elif used_pct >= 85.0:
                alerts.append(f"Room monthly budget at {used_pct}% utilization.")

        cat_budgets = parse_category_budgets(room.category_budgets_json)
        cat_statuses: list[CategoryBudgetStatus] = []
        for cat, b_val in cat_budgets.items():
            b_dec = to_decimal(b_val)
            s_dec = cat_spent.get(cat, Decimal("0.00"))
            pct = round(float(s_dec / b_dec * Decimal("100")), 1) if b_dec > Decimal("0.00") else 0.0
            cat_exc = b_dec > Decimal("0.00") and s_dec > b_dec
            if cat_exc:
                alerts.append(f"Category '{cat}' exceeded budget ({pct}% used).")
            cat_statuses.append(
                CategoryBudgetStatus(
                    category=cat,
                    budget=float(b_dec),
                    spent=float(s_dec),
                    remaining=float(b_dec - s_dec),
                    used_percent=pct,
                    exceeded=cat_exc,
                )
            )

        mem_budget_val = (
            float(to_decimal(mem.member_budget))
            if getattr(mem, "member_budget", None) is not None
            else None
        )
        if mem_budget_val and float(member_share) > mem_budget_val:
            alerts.append("Your personal room share exceeded your member budget.")

        return BudgetUtilizationOut(
            room_id=room_id,
            month=today.strftime("%Y-%m"),
            monthly_budget=float(monthly_budget_dec) if monthly_budget_dec is not None else None,
            spent_this_month=float(cur_total),
            spent_last_month=float(prev_total),
            remaining=remaining,
            used_percent=used_pct,
            exceeded=exceeded,
            member_budget=mem_budget_val,
            member_share_this_month=float(member_share),
            categories=cat_statuses,
            alerts=alerts,
        )
