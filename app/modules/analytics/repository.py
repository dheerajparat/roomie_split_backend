"""Data access repository for room analytics and report exports."""

from datetime import date

from sqlalchemy.orm import Session, joinedload

from app.core.constants import ExpenseApprovalStatus
from app.modules.expenses.models import Expense
from app.modules.rooms.models import Room


class AnalyticsRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_room(self, room_id: int) -> Room | None:
        return self.db.query(Room).filter(Room.id == room_id).first()

    def get_room_expenses(
        self,
        room_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> list[Expense]:
        q = (
            self.db.query(Expense)
            .options(joinedload(Expense.payer))
            .filter(
                Expense.room_id == room_id,
                Expense.approval_status == ExpenseApprovalStatus.APPROVED.value,
            )
        )
        if date_from:
            q = q.filter(Expense.expense_date >= date_from)
        if date_to:
            q = q.filter(Expense.expense_date <= date_to)
        return q.order_by(Expense.expense_date.desc()).all()
