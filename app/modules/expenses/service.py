"""Business logic for Decimal financial engine, multi-payer/unequal splits, history, disputes, templates, and recurring expenses."""

import calendar
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json

from sqlalchemy.orm import Session

from app.core.constants import (
    DisputeStatus,
    ExpenseApprovalStatus,
    RecurringFrequency,
    RoomRole,
    SplitType,
)
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.modules.audit.service import AuditService
from app.modules.expenses.models import (
    Expense,
    ExpenseAttachment,
    ExpenseComment,
    ExpenseDispute,
    ExpenseHistory,
    RecurringExpense,
    SplitTemplate,
)
from app.modules.expenses.repository import ExpenseRepository
from app.modules.expenses.schemas import (
    ExpenseAttachmentOut,
    ExpenseCommentOut,
    ExpenseCreate,
    ExpenseDisputeOut,
    ExpenseDisputeResolve,
    ExpenseHistoryOut,
    ExpenseOut,
    ExpensePayerOut,
    ExpenseSplitOut,
    ExpenseUpdate,
    RecurringExpenseCreate,
    RecurringExpenseOut,
    SplitTemplateCreate,
    SplitTemplateOut,
)
from app.modules.rooms.repository import RoomRepository
from app.modules.users.models import User
from app.modules.users.schemas import UserOut
from app.shared.permissions import require_active_room_member
from app.shared.utils import (
    CENT,
    distribute_equal_shares_decimal,
    distribute_exact_shares_decimal,
    distribute_percentage_shares_decimal,
    distribute_weighted_shares_decimal,
    to_decimal,
    utc_now,
)
from app.shared.validators import normalize_category


def _advance_recurring_date(current: date, frequency: str, interval_days: int | None) -> date:
    if frequency == RecurringFrequency.DAILY.value:
        return current + timedelta(days=1)
    if frequency == RecurringFrequency.WEEKLY.value:
        return current + timedelta(days=7)
    if frequency == RecurringFrequency.MONTHLY.value:
        year = current.year + (1 if current.month == 12 else 0)
        month = 1 if current.month == 12 else current.month + 1
        day = min(current.day, calendar.monthrange(year, month)[1])
        return date(year, month, day)
    if frequency == RecurringFrequency.YEARLY.value:
        year = current.year + 1
        day = min(current.day, calendar.monthrange(year, current.month)[1])
        return date(year, current.month, day)
    return current + timedelta(days=max(1, interval_days or 30))


class ExpenseService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = ExpenseRepository(db)
        self.room_repo = RoomRepository(db)
        self.audit = AuditService(db)

    @staticmethod
    def to_expense_out(exp: Expense) -> ExpenseOut:
        splits_out = [
            ExpenseSplitOut(
                id=s.id,
                user_id=s.user_id,
                user=UserOut.model_validate(s.user),
                share_amount=float(to_decimal(s.share_amount)),
                percentage=float(s.percentage) if s.percentage is not None else None,
                weight=float(s.weight) if s.weight is not None else None,
            )
            for s in exp.splits
        ]
        payers_out = [
            ExpensePayerOut(
                id=p.id,
                user_id=p.user_id,
                user=UserOut.model_validate(p.user),
                paid_amount=float(to_decimal(p.paid_amount)),
            )
            for p in getattr(exp, "payers", []) or []
        ]
        return ExpenseOut(
            id=exp.id,
            room_id=exp.room_id,
            title=exp.title,
            description=exp.description,
            amount=float(to_decimal(exp.amount)),
            category=exp.category,
            expense_date=exp.expense_date,
            paid_by_id=exp.paid_by_id,
            paid_by=UserOut.model_validate(exp.payer),
            split_type=getattr(exp, "split_type", SplitType.EQUAL.value) or SplitType.EQUAL.value,
            currency=getattr(exp, "currency", "INR") or "INR",
            exchange_rate=float(exp.exchange_rate) if getattr(exp, "exchange_rate", None) is not None else 1.0,
            base_amount=float(to_decimal(exp.base_amount)) if getattr(exp, "base_amount", None) is not None else float(to_decimal(exp.amount)),
            approval_status=getattr(exp, "approval_status", ExpenseApprovalStatus.APPROVED.value) or ExpenseApprovalStatus.APPROVED.value,
            created_at=exp.created_at,
            splits=splits_out,
            payers=payers_out,
        )

    @staticmethod
    def _snapshot(exp: Expense) -> dict:
        return {
            "title": exp.title,
            "amount": str(to_decimal(exp.amount)),
            "base_amount": str(to_decimal(exp.base_amount or exp.amount)),
            "category": exp.category,
            "expense_date": exp.expense_date.isoformat(),
            "paid_by_id": exp.paid_by_id,
            "split_type": exp.split_type,
        }

    @staticmethod
    def _resolve_split_ids(
        split_user_ids: list[int] | None,
        excluded_user_ids: list[int] | None,
        active_member_ids: set[int],
    ) -> list[int]:
        if split_user_ids and len(split_user_ids) > 0:
            split_ids = list(dict.fromkeys(split_user_ids))
            for uid in split_ids:
                if uid not in active_member_ids:
                    raise ValidationError(
                        f"Split user (user_id={uid}) is not an active member of this room"
                    )
        else:
            split_ids = sorted(active_member_ids)

        if excluded_user_ids:
            excl = set(excluded_user_ids)
            split_ids = [uid for uid in split_ids if uid not in excl]

        if not split_ids:
            raise ValidationError(
                "At least one active member must be included in the split"
            )
        return split_ids

    @staticmethod
    def _compute_splits(
        *,
        total_amount: Decimal,
        split_type: str,
        active_member_ids: set[int],
        split_user_ids: list[int] | None,
        excluded_user_ids: list[int] | None,
        exact_splits: dict[int, float] | None,
        percentage_splits: dict[int, float] | None,
        weighted_splits: dict[int, float] | None,
    ) -> list[tuple[int, Decimal, Decimal | None, Decimal | None]]:
        try:
            if split_type in {SplitType.EXACT.value, SplitType.UNEQUAL.value}:
                if not exact_splits:
                    raise ValidationError("exact_splits is required for EXACT/UNEQUAL split_type.")
                for uid in exact_splits:
                    if uid not in active_member_ids:
                        raise ValidationError(f"Split user (user_id={uid}) is not an active member of this room")
                return distribute_exact_shares_decimal(
                    total_amount, {uid: to_decimal(amt) for uid, amt in exact_splits.items()}
                )

            if split_type == SplitType.PERCENTAGE.value:
                if not percentage_splits:
                    raise ValidationError("percentage_splits is required for PERCENTAGE split_type.")
                for uid in percentage_splits:
                    if uid not in active_member_ids:
                        raise ValidationError(f"Split user (user_id={uid}) is not an active member of this room")
                return distribute_percentage_shares_decimal(
                    total_amount, {uid: to_decimal(pct) for uid, pct in percentage_splits.items()}
                )

            if split_type == SplitType.WEIGHTED.value:
                if not weighted_splits:
                    raise ValidationError("weighted_splits is required for WEIGHTED split_type.")
                for uid in weighted_splits:
                    if uid not in active_member_ids:
                        raise ValidationError(f"Split user (user_id={uid}) is not an active member of this room")
                return distribute_weighted_shares_decimal(
                    total_amount, {uid: to_decimal(w) for uid, w in weighted_splits.items()}
                )

            split_ids = ExpenseService._resolve_split_ids(
                split_user_ids, excluded_user_ids, active_member_ids
            )
            return distribute_equal_shares_decimal(total_amount, split_ids)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    @staticmethod
    def _compute_payers(
        *,
        base_amount: Decimal,
        payers_in: list | None,
        paid_by_id: int | None,
        current_user_id: int,
        active_member_ids: set[int],
    ) -> tuple[int, list[tuple[int, Decimal]]]:
        if payers_in:
            seen: set[int] = set()
            payer_rows: list[tuple[int, Decimal]] = []
            running = Decimal("0.00")
            for p in payers_in:
                if p.user_id not in active_member_ids:
                    raise ValidationError(
                        f"Payer (user_id={p.user_id}) is not an active member of this room"
                    )
                if p.user_id in seen:
                    raise ValidationError(f"Duplicate payer user_id={p.user_id}.")
                amt = to_decimal(p.paid_amount)
                if amt <= Decimal("0.00"):
                    raise ValidationError("Payer paid_amount must be positive.")
                seen.add(p.user_id)
                payer_rows.append((p.user_id, amt))
                running += amt
            if running != base_amount:
                raise ValidationError(
                    f"Total payer contributions ({running}) must equal expense amount ({base_amount})."
                )
            primary_payer = max(payer_rows, key=lambda x: x[1])[0]
            return primary_payer, payer_rows

        pid = paid_by_id if paid_by_id is not None else current_user_id
        if pid not in active_member_ids:
            raise ValidationError(f"Payer (user_id={pid}) is not an active member of this room")
        return pid, [(pid, base_amount)]

    def create_expense(
        self, room_id: int, expense_in: ExpenseCreate, current_user: User
    ) -> ExpenseOut:
        mem = require_active_room_member(
            self.db,
            room_id,
            current_user.id,
            detail="Only active members of this room can add expenses",
        )
        room = mem.room or self.room_repo.get_by_id(room_id)

        active_memberships = self.room_repo.get_active_memberships_with_users(room_id)
        active_member_ids = {m.user_id for m in active_memberships}

        raw_amount = to_decimal(expense_in.amount)
        if raw_amount <= Decimal("0.00"):
            raise ValidationError("Expense amount must be at least 0.01")

        ex_rate = Decimal(str(expense_in.exchange_rate)).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )
        base_amount = (raw_amount * ex_rate).quantize(CENT, rounding=ROUND_HALF_UP)

        primary_payer_id, payer_rows = self._compute_payers(
            base_amount=base_amount,
            payers_in=expense_in.payers,
            paid_by_id=expense_in.paid_by_id,
            current_user_id=current_user.id,
            active_member_ids=active_member_ids,
        )

        shares = self._compute_splits(
            total_amount=base_amount,
            split_type=expense_in.split_type,
            active_member_ids=active_member_ids,
            split_user_ids=expense_in.split_user_ids,
            excluded_user_ids=expense_in.excluded_user_ids,
            exact_splits=expense_in.exact_splits,
            percentage_splits=expense_in.percentage_splits,
            weighted_splits=expense_in.weighted_splits,
        )

        exp_date = expense_in.expense_date or datetime.now(timezone.utc).date()
        needs_approval = bool(
            room and getattr(room, "require_expense_approval", False)
            and mem.role != RoomRole.ADMIN.value
            and room.created_by_id != current_user.id
        )
        approval_status = (
            ExpenseApprovalStatus.PENDING.value
            if needs_approval
            else ExpenseApprovalStatus.APPROVED.value
        )

        db_expense = Expense(
            room_id=room_id,
            title=expense_in.title.strip(),
            description=expense_in.description,
            amount=raw_amount,
            category=expense_in.category or "Groceries",
            expense_date=exp_date,
            paid_by_id=primary_payer_id,
            split_type=expense_in.split_type,
            currency=expense_in.currency,
            exchange_rate=ex_rate,
            base_amount=base_amount,
            approval_status=approval_status,
            approved_by_id=None if needs_approval else current_user.id,
            approved_at=None if needs_approval else utc_now(),
            receipt_hash=expense_in.receipt_hash,
        )
        self.repo.create(db_expense)
        db_expense_id = db_expense.id
        self.repo.replace_payers(db_expense_id, payer_rows)
        self.repo.replace_splits(db_expense_id, shares)
        self.repo.add_history(
            ExpenseHistory(
                expense_id=db_expense_id,
                changed_by_id=current_user.id,
                action="CREATED",
                new_data_json=json.dumps(self._snapshot(db_expense)),
            )
        )
        self.audit.record(
            action="EXPENSE_CREATED",
            entity_type="expense",
            entity_id=db_expense_id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"title": db_expense.title, "amount": str(base_amount)},
        )

        self.db.commit()
        created = self.repo.get_by_id_in_room(db_expense_id, room_id)
        assert created is not None
        return self.to_expense_out(created)

    def list_expenses(
        self,
        room_id: int,
        current_user: User,
        *,
        category: str | None = None,
        search: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        paid_by_id: int | None = None,
        sort_by: str = "date_desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[ExpenseOut]:
        require_active_room_member(
            self.db,
            room_id,
            current_user.id,
            detail="You are not an active member of this room",
        )
        expenses = self.repo.list_by_room(
            room_id,
            category=category,
            search=search,
            date_from=date_from,
            date_to=date_to,
            paid_by_id=paid_by_id,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )
        return [self.to_expense_out(exp) for exp in expenses]

    def update_expense(
        self,
        room_id: int,
        expense_id: int,
        expense_in: ExpenseUpdate,
        current_user: User,
    ) -> ExpenseOut:
        mem = require_active_room_member(
            self.db,
            room_id,
            current_user.id,
            detail="Only active members of this room can edit expenses",
        )
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")

        is_creator = mem.room is not None and mem.room.created_by_id == current_user.id
        is_room_admin = mem.role == RoomRole.ADMIN.value
        if exp.paid_by_id != current_user.id and not is_creator and not is_room_admin:
            raise AuthorizationError(
                "Only the payer or room creator can edit this expense"
            )

        prev_snap = self._snapshot(exp)
        active_memberships = self.room_repo.get_active_memberships_with_users(room_id)
        active_member_ids = {m.user_id for m in active_memberships}

        if expense_in.title is not None:
            cleaned_title = expense_in.title.strip()
            if not cleaned_title:
                raise ValidationError("Expense title cannot be empty")
            exp.title = cleaned_title
        if expense_in.description is not None:
            exp.description = expense_in.description
        if expense_in.amount is not None:
            amt_dec = to_decimal(expense_in.amount)
            if amt_dec <= Decimal("0.00"):
                raise ValidationError("Expense amount must be at least 0.01")
            exp.amount = amt_dec
        if expense_in.category is not None and expense_in.category.strip():
            exp.category = normalize_category(expense_in.category)
        if expense_in.expense_date is not None:
            exp.expense_date = expense_in.expense_date
        if expense_in.currency is not None:
            exp.currency = expense_in.currency.strip().upper()
        if expense_in.exchange_rate is not None:
            exp.exchange_rate = Decimal(str(expense_in.exchange_rate)).quantize(
                Decimal("0.000001"), rounding=ROUND_HALF_UP
            )
        if expense_in.split_type is not None:
            st_upper = expense_in.split_type.strip().upper()
            if st_upper not in {s.value for s in SplitType}:
                raise ValidationError("Invalid split_type")
            exp.split_type = st_upper

        ex_rate = Decimal(str(exp.exchange_rate or Decimal("1.000000")))
        exp.base_amount = (to_decimal(exp.amount) * ex_rate).quantize(
            CENT, rounding=ROUND_HALF_UP
        )

        if expense_in.payers is not None or expense_in.paid_by_id is not None or expense_in.amount is not None:
            primary_payer, payer_rows = self._compute_payers(
                base_amount=to_decimal(exp.base_amount),
                payers_in=expense_in.payers,
                paid_by_id=expense_in.paid_by_id if expense_in.paid_by_id is not None else exp.paid_by_id,
                current_user_id=current_user.id,
                active_member_ids=active_member_ids,
            )
            exp.paid_by_id = primary_payer
            self.repo.replace_payers(exp.id, payer_rows)

        if (
            expense_in.split_user_ids is not None
            or expense_in.excluded_user_ids is not None
            or expense_in.exact_splits is not None
            or expense_in.percentage_splits is not None
            or expense_in.weighted_splits is not None
            or expense_in.split_type is not None
        ):
            shares = self._compute_splits(
                total_amount=to_decimal(exp.base_amount),
                split_type=exp.split_type,
                active_member_ids=active_member_ids,
                split_user_ids=expense_in.split_user_ids,
                excluded_user_ids=expense_in.excluded_user_ids,
                exact_splits=expense_in.exact_splits,
                percentage_splits=expense_in.percentage_splits,
                weighted_splits=expense_in.weighted_splits,
            )
        else:
            existing_ids = [
                s.user_id for s in exp.splits if s.user_id in active_member_ids
            ]
            split_ids = existing_ids or sorted(active_member_ids)
            shares = distribute_equal_shares_decimal(to_decimal(exp.base_amount), split_ids)

        self.repo.replace_splits(exp.id, shares)
        self.repo.add_history(
            ExpenseHistory(
                expense_id=exp.id,
                changed_by_id=current_user.id,
                action="UPDATED",
                previous_data_json=json.dumps(prev_snap),
                new_data_json=json.dumps(self._snapshot(exp)),
            )
        )
        self.audit.record(
            action="EXPENSE_UPDATED",
            entity_type="expense",
            entity_id=exp.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"before": prev_snap, "after": self._snapshot(exp)},
        )
        self.db.commit()

        updated = self.repo.get_by_id_in_room(exp.id, room_id)
        assert updated is not None
        return self.to_expense_out(updated)

    def delete_expense(
        self, room_id: int, expense_id: int, current_user: User
    ) -> None:
        require_active_room_member(
            self.db,
            room_id,
            current_user.id,
            detail="Only active members of this room can delete expenses",
        )
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")

        if exp.paid_by_id != current_user.id:
            raise AuthorizationError(
                "Only the person who paid for this expense can delete it"
            )

        snap = self._snapshot(exp)
        self.audit.record(
            action="EXPENSE_DELETED",
            entity_type="expense",
            entity_id=exp.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details=snap,
        )
        self.db.delete(exp)
        self.db.commit()

    def duplicate_expense(
        self, room_id: int, expense_id: int, current_user: User
    ) -> ExpenseOut:
        require_active_room_member(self.db, room_id, current_user.id)
        orig = self.repo.get_by_id_in_room(expense_id, room_id)
        if orig is None:
            raise NotFoundError("Expense not found")

        split_ids = [s.user_id for s in orig.splits]
        return self.create_expense(
            room_id,
            ExpenseCreate(
                title=orig.title,
                description=orig.description,
                amount=float(to_decimal(orig.amount)),
                category=orig.category,
                expense_date=datetime.now(timezone.utc).date(),
                paid_by_id=current_user.id,
                split_user_ids=split_ids or None,
                currency=orig.currency,
                exchange_rate=float(orig.exchange_rate or 1.0),
            ),
            current_user,
        )

    def set_approval_status(
        self, room_id: int, expense_id: int, *, approved: bool, current_user: User
    ) -> ExpenseOut:
        mem = require_active_room_member(self.db, room_id, current_user.id)
        room = mem.room or self.room_repo.get_by_id(room_id)
        if mem.role != RoomRole.ADMIN.value and (not room or room.created_by_id != current_user.id):
            raise AuthorizationError("Only room admins can approve or reject expenses")
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        exp.approval_status = (
            ExpenseApprovalStatus.APPROVED.value
            if approved
            else ExpenseApprovalStatus.REJECTED.value
        )
        exp.approved_by_id = current_user.id
        exp.approved_at = utc_now()
        self.repo.add_history(
            ExpenseHistory(
                expense_id=exp.id,
                changed_by_id=current_user.id,
                action="APPROVED" if approved else "REJECTED",
            )
        )
        self.audit.record(
            action="EXPENSE_APPROVAL_CHANGED",
            entity_type="expense",
            entity_id=exp.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"status": exp.approval_status},
        )
        self.db.commit()
        refreshed = self.repo.get_by_id_in_room(exp.id, room_id)
        assert refreshed is not None
        return self.to_expense_out(refreshed)

    def get_history(self, room_id: int, expense_id: int, current_user: User) -> list[ExpenseHistoryOut]:
        require_active_room_member(self.db, room_id, current_user.id)
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        return [ExpenseHistoryOut.model_validate(h) for h in self.repo.list_history(expense_id)]

    def add_comment(
        self, room_id: int, expense_id: int, body: str, current_user: User
    ) -> ExpenseCommentOut:
        require_active_room_member(self.db, room_id, current_user.id)
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        comment = ExpenseComment(
            expense_id=expense_id, user_id=current_user.id, body=body.strip()
        )
        self.repo.add_comment(comment)
        self.db.commit()
        self.db.refresh(comment)
        return ExpenseCommentOut(
            id=comment.id,
            expense_id=comment.expense_id,
            user_id=comment.user_id,
            user=UserOut.model_validate(current_user),
            body=comment.body,
            created_at=comment.created_at,
        )

    def list_comments(self, room_id: int, expense_id: int, current_user: User) -> list[ExpenseCommentOut]:
        require_active_room_member(self.db, room_id, current_user.id)
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        return [
            ExpenseCommentOut(
                id=c.id,
                expense_id=c.expense_id,
                user_id=c.user_id,
                user=UserOut.model_validate(c.user),
                body=c.body,
                created_at=c.created_at,
            )
            for c in self.repo.list_comments(expense_id)
        ]

    def add_attachment(
        self,
        *,
        room_id: int,
        expense_id: int,
        filename: str,
        content_type: str,
        data: bytes,
        current_user: User,
    ) -> ExpenseAttachmentOut:
        require_active_room_member(self.db, room_id, current_user.id)
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        digest = hashlib.sha256(data).hexdigest()
        att = ExpenseAttachment(
            expense_id=expense_id,
            uploaded_by_id=current_user.id,
            filename=(filename or "attachment")[:255],
            content_type=(content_type or "application/octet-stream")[:100],
            file_size=len(data),
            sha256_hash=digest,
            storage_path=f"rooms/{room_id}/expenses/{expense_id}/{digest[:16]}",
        )
        exp.receipt_hash = digest
        self.repo.add_attachment(att)
        self.db.commit()
        self.db.refresh(att)
        return ExpenseAttachmentOut.model_validate(att)

    def list_attachments(self, room_id: int, expense_id: int, current_user: User) -> list[ExpenseAttachmentOut]:
        require_active_room_member(self.db, room_id, current_user.id)
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        return [ExpenseAttachmentOut.model_validate(a) for a in self.repo.list_attachments(expense_id)]

    def raise_dispute(
        self, room_id: int, expense_id: int, reason: str, current_user: User
    ) -> ExpenseDisputeOut:
        require_active_room_member(self.db, room_id, current_user.id)
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        dispute = ExpenseDispute(
            expense_id=expense_id,
            raised_by_id=current_user.id,
            reason=reason.strip(),
            status=DisputeStatus.OPEN.value,
        )
        self.repo.add_dispute(dispute)
        self.audit.record(
            action="EXPENSE_DISPUTED",
            entity_type="expense",
            entity_id=expense_id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"reason": reason.strip()[:200]},
        )
        self.db.commit()
        self.db.refresh(dispute)
        return ExpenseDisputeOut.model_validate(dispute)

    def resolve_dispute(
        self,
        room_id: int,
        expense_id: int,
        dispute_id: int,
        payload: ExpenseDisputeResolve,
        current_user: User,
    ) -> ExpenseDisputeOut:
        mem = require_active_room_member(self.db, room_id, current_user.id)
        exp = self.repo.get_by_id_in_room(expense_id, room_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        dispute = self.repo.get_dispute(dispute_id, expense_id)
        if dispute is None:
            raise NotFoundError("Dispute not found")
        if dispute.status != DisputeStatus.OPEN.value:
            raise ConflictError("Dispute is already closed")

        is_admin = mem.role == RoomRole.ADMIN.value or (mem.room and mem.room.created_by_id == current_user.id)
        if exp.paid_by_id != current_user.id and dispute.raised_by_id != current_user.id and not is_admin:
            raise AuthorizationError("Not authorized to resolve this dispute")

        dispute.status = payload.status
        dispute.resolution_notes = (payload.resolution_notes or "").strip() or None
        dispute.resolved_by_id = current_user.id
        dispute.resolved_at = utc_now()
        self.db.commit()
        self.db.refresh(dispute)
        return ExpenseDisputeOut.model_validate(dispute)

    def create_split_template(
        self, room_id: int, payload: SplitTemplateCreate, current_user: User
    ) -> SplitTemplateOut:
        require_active_room_member(self.db, room_id, current_user.id)
        tpl = SplitTemplate(
            room_id=room_id,
            created_by_id=current_user.id,
            name=payload.name.strip(),
            split_type=payload.split_type.strip().upper(),
            config_json=json.dumps(payload.config),
        )
        self.db.add(tpl)
        self.db.commit()
        self.db.refresh(tpl)
        return SplitTemplateOut.model_validate(tpl)

    def list_split_templates(self, room_id: int, current_user: User) -> list[SplitTemplateOut]:
        require_active_room_member(self.db, room_id, current_user.id)
        return [SplitTemplateOut.model_validate(t) for t in self.repo.list_templates(room_id)]

    def create_recurring_expense(
        self, room_id: int, payload: RecurringExpenseCreate, current_user: User
    ) -> RecurringExpenseOut:
        require_active_room_member(self.db, room_id, current_user.id)
        start = payload.start_date or datetime.now(timezone.utc).date()
        if payload.end_date and payload.end_date < start:
            raise ValidationError("end_date cannot be before start_date.")
        rec = RecurringExpense(
            room_id=room_id,
            created_by_id=current_user.id,
            paid_by_id=payload.paid_by_id or current_user.id,
            title=payload.title.strip(),
            description=payload.description,
            amount=to_decimal(payload.amount),
            category=normalize_category(payload.category, default="Utilities"),
            frequency=payload.frequency,
            interval_days=payload.interval_days,
            split_type=payload.split_type.upper(),
            split_config_json=json.dumps(payload.split_config) if payload.split_config else None,
            start_date=start,
            end_date=payload.end_date,
            next_run_date=start,
            is_paused=False,
            auto_create_mode=payload.auto_create_mode,
        )
        self.db.add(rec)
        self.db.commit()
        self.db.refresh(rec)
        return RecurringExpenseOut.model_validate(rec)

    def list_recurring_expenses(self, room_id: int, current_user: User) -> list[RecurringExpenseOut]:
        require_active_room_member(self.db, room_id, current_user.id)
        return [RecurringExpenseOut.model_validate(r) for r in self.repo.list_recurring(room_id)]

    def set_recurring_paused(
        self, room_id: int, recurring_id: int, *, paused: bool, current_user: User
    ) -> RecurringExpenseOut:
        require_active_room_member(self.db, room_id, current_user.id)
        rec = self.repo.get_recurring(recurring_id, room_id)
        if rec is None:
            raise NotFoundError("Recurring expense rule not found")
        rec.is_paused = paused
        self.db.commit()
        self.db.refresh(rec)
        return RecurringExpenseOut.model_validate(rec)

    def run_due_recurring_expenses(
        self, room_id: int, current_user: User, *, as_of: date | None = None
    ) -> list[ExpenseOut]:
        """Idempotently generate due expenses for a room up to as_of date."""
        require_active_room_member(self.db, room_id, current_user.id)
        today = as_of or datetime.now(timezone.utc).date()
        rules = self.repo.list_recurring(room_id)
        created_expenses: list[ExpenseOut] = []
        for rec in rules:
            if rec.is_paused:
                continue
            if rec.end_date and rec.next_run_date > rec.end_date:
                continue
            if rec.next_run_date > today:
                continue
            # Idempotency guard
            if rec.last_generated_for_date == rec.next_run_date:
                continue
            try:
                run_date = rec.next_run_date
                created = self.create_expense(
                    room_id,
                    ExpenseCreate(
                        title=rec.title,
                        description=rec.description,
                        amount=float(to_decimal(rec.amount)),
                        category=rec.category,
                        expense_date=run_date,
                        paid_by_id=rec.paid_by_id,
                        split_type=rec.split_type,
                    ),
                    current_user,
                )
                rec.last_generated_for_date = run_date
                rec.last_run_at = utc_now()
                rec.next_run_date = _advance_recurring_date(
                    run_date, rec.frequency, rec.interval_days
                )
                rec.last_error = None
                self.db.commit()
                created_expenses.append(created)
            except Exception as exc:
                self.db.rollback()
                rec_retry = self.repo.get_recurring(rec.id, room_id)
                if rec_retry is not None:
                    rec_retry.failure_count = int(rec_retry.failure_count or 0) + 1
                    rec_retry.last_error = str(exc)[:500]
                    self.db.commit()
        return created_expenses
