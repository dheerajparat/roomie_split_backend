"""Data access repository for expenses, payers, splits, comments, attachments, history, disputes, templates, and recurring jobs."""

from datetime import date
from decimal import Decimal

from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload, selectinload

from app.modules.expenses.models import (
    Expense,
    ExpenseAttachment,
    ExpenseComment,
    ExpenseDispute,
    ExpenseHistory,
    ExpensePayer,
    ExpenseSplit,
    RecurringExpense,
    SplitTemplate,
)


class ExpenseRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id_in_room(self, expense_id: int, room_id: int) -> Expense | None:
        return (
            self.db.query(Expense)
            .options(
                joinedload(Expense.payer),
                joinedload(Expense.room),
                selectinload(Expense.splits).joinedload(ExpenseSplit.user),
                selectinload(Expense.payers).joinedload(ExpensePayer.user),
            )
            .filter(Expense.id == expense_id, Expense.room_id == room_id)
            .first()
        )

    def list_by_room(
        self,
        room_id: int,
        *,
        category: str | None = None,
        search: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        paid_by_id: int | None = None,
        sort_by: str = "date_desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Expense]:
        q = (
            self.db.query(Expense)
            .options(
                joinedload(Expense.payer),
                selectinload(Expense.splits).joinedload(ExpenseSplit.user),
                selectinload(Expense.payers).joinedload(ExpensePayer.user),
            )
            .filter(Expense.room_id == room_id)
        )
        if category:
            q = q.filter(Expense.category == category)
        if paid_by_id:
            q = q.filter(Expense.paid_by_id == paid_by_id)
        if date_from:
            q = q.filter(Expense.expense_date >= date_from)
        if date_to:
            q = q.filter(Expense.expense_date <= date_to)
        if search and search.strip():
            pat = f"%{search.strip()}%"
            q = q.filter(or_(Expense.title.ilike(pat), Expense.description.ilike(pat)))

        if sort_by == "amount_desc":
            q = q.order_by(Expense.amount.desc(), Expense.id.desc())
        elif sort_by == "amount_asc":
            q = q.order_by(Expense.amount.asc(), Expense.id.asc())
        elif sort_by == "date_asc":
            q = q.order_by(Expense.expense_date.asc(), Expense.created_at.asc())
        else:
            q = q.order_by(Expense.expense_date.desc(), Expense.created_at.desc())

        if offset:
            q = q.offset(offset)
        if limit is not None:
            q = q.limit(limit)
        return q.all()

    def create(self, expense: Expense) -> Expense:
        self.db.add(expense)
        self.db.flush()
        return expense

    def replace_splits(
        self,
        expense_id: int,
        shares: list[tuple[int, Decimal, Decimal | None, Decimal | None]],
    ) -> None:
        self.db.query(ExpenseSplit).filter(
            ExpenseSplit.expense_id == expense_id
        ).delete(synchronize_session=False)
        for uid, share_amount, percentage, weight in shares:
            self.db.add(
                ExpenseSplit(
                    expense_id=expense_id,
                    user_id=uid,
                    share_amount=share_amount,
                    percentage=percentage,
                    weight=weight,
                )
            )

    def replace_payers(
        self,
        expense_id: int,
        payers: list[tuple[int, Decimal]],
    ) -> None:
        self.db.query(ExpensePayer).filter(
            ExpensePayer.expense_id == expense_id
        ).delete(synchronize_session=False)
        for uid, paid_amount in payers:
            self.db.add(
                ExpensePayer(
                    expense_id=expense_id,
                    user_id=uid,
                    paid_amount=paid_amount,
                )
            )

    def add_history(self, history: ExpenseHistory) -> None:
        self.db.add(history)

    def list_history(self, expense_id: int) -> list[ExpenseHistory]:
        return (
            self.db.query(ExpenseHistory)
            .filter(ExpenseHistory.expense_id == expense_id)
            .order_by(ExpenseHistory.created_at.desc(), ExpenseHistory.id.desc())
            .all()
        )

    def add_comment(self, comment: ExpenseComment) -> ExpenseComment:
        self.db.add(comment)
        self.db.flush()
        return comment

    def list_comments(self, expense_id: int) -> list[ExpenseComment]:
        return (
            self.db.query(ExpenseComment)
            .options(joinedload(ExpenseComment.user))
            .filter(ExpenseComment.expense_id == expense_id)
            .order_by(ExpenseComment.created_at.asc())
            .all()
        )

    def add_attachment(self, attachment: ExpenseAttachment) -> ExpenseAttachment:
        self.db.add(attachment)
        self.db.flush()
        return attachment

    def list_attachments(self, expense_id: int) -> list[ExpenseAttachment]:
        return (
            self.db.query(ExpenseAttachment)
            .filter(ExpenseAttachment.expense_id == expense_id)
            .order_by(ExpenseAttachment.created_at.desc())
            .all()
        )

    def find_attachment_by_hash_in_room(self, room_id: int, sha256_hash: str) -> ExpenseAttachment | None:
        return (
            self.db.query(ExpenseAttachment)
            .join(Expense, Expense.id == ExpenseAttachment.expense_id)
            .filter(Expense.room_id == room_id, ExpenseAttachment.sha256_hash == sha256_hash)
            .first()
        )

    def add_dispute(self, dispute: ExpenseDispute) -> ExpenseDispute:
        self.db.add(dispute)
        self.db.flush()
        return dispute

    def get_dispute(self, dispute_id: int, expense_id: int) -> ExpenseDispute | None:
        return (
            self.db.query(ExpenseDispute)
            .filter(ExpenseDispute.id == dispute_id, ExpenseDispute.expense_id == expense_id)
            .first()
        )

    def list_disputes(self, expense_id: int) -> list[ExpenseDispute]:
        return (
            self.db.query(ExpenseDispute)
            .filter(ExpenseDispute.expense_id == expense_id)
            .order_by(ExpenseDispute.created_at.desc())
            .all()
        )

    def list_templates(self, room_id: int) -> list[SplitTemplate]:
        return (
            self.db.query(SplitTemplate)
            .filter(SplitTemplate.room_id == room_id)
            .order_by(SplitTemplate.created_at.desc())
            .all()
        )

    def list_recurring(self, room_id: int) -> list[RecurringExpense]:
        return (
            self.db.query(RecurringExpense)
            .filter(RecurringExpense.room_id == room_id)
            .order_by(RecurringExpense.next_run_date.asc())
            .all()
        )

    def get_recurring(self, recurring_id: int, room_id: int) -> RecurringExpense | None:
        return (
            self.db.query(RecurringExpense)
            .filter(RecurringExpense.id == recurring_id, RecurringExpense.room_id == room_id)
            .first()
        )
