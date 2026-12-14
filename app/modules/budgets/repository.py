"""Data access repository for room budgets and budget history."""

from datetime import date

from sqlalchemy.orm import Session, selectinload

from app.core.constants import ExpenseApprovalStatus
from app.modules.budgets.models import BudgetHistory
from app.modules.expenses.models import Expense
from app.modules.rooms.models import Room


class BudgetRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_room(self, room_id: int) -> Room | None:
        return self.db.query(Room).filter(Room.id == room_id).first()

    def add_history(self, entry: BudgetHistory) -> None:
        self.db.add(entry)

    def list_history(self, room_id: int) -> list[BudgetHistory]:
        return (
            self.db.query(BudgetHistory)
            .filter(BudgetHistory.room_id == room_id)
            .order_by(BudgetHistory.created_at.desc())
            .limit(50)
            .all()
        )

    def list_expenses_between(
        self, room_id: int, date_from: date, date_to: date
    ) -> list[Expense]:
        return (
            self.db.query(Expense)
            .options(selectinload(Expense.splits))
            .filter(
                Expense.room_id == room_id,
                Expense.approval_status == ExpenseApprovalStatus.APPROVED.value,
                Expense.expense_date >= date_from,
                Expense.expense_date <= date_to,
            )
            .all()
        )
