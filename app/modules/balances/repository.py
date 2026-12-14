"""Data access repository for room balance computations (eager-loaded with multi-payer & approval support)."""

from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.constants import ExpenseApprovalStatus, MembershipStatus, SettlementStatus
from app.modules.expenses.models import Expense, ExpensePayer, ExpenseSplit
from app.modules.rooms.models import Room, RoomMembership
from app.modules.settlements.models import Settlement


class BalanceRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_active_memberships(self, room_id: int) -> list[RoomMembership]:
        return (
            self.db.query(RoomMembership)
            .options(joinedload(RoomMembership.user))
            .filter(
                RoomMembership.room_id == room_id,
                RoomMembership.status == MembershipStatus.ACCEPTED.value,
            )
            .all()
        )

    def get_room_with_creator(self, room_id: int) -> Room | None:
        return (
            self.db.query(Room)
            .options(joinedload(Room.creator))
            .filter(Room.id == room_id)
            .first()
        )

    def get_room_expenses(self, room_id: int) -> list[Expense]:
        return (
            self.db.query(Expense)
            .options(
                joinedload(Expense.payer),
                selectinload(Expense.splits).joinedload(ExpenseSplit.user),
                selectinload(Expense.payers).joinedload(ExpensePayer.user),
            )
            .filter(
                Expense.room_id == room_id,
                Expense.approval_status == ExpenseApprovalStatus.APPROVED.value,
            )
            .all()
        )

    def get_verified_settlements(self, room_id: int) -> list[Settlement]:
        return (
            self.db.query(Settlement)
            .filter(
                Settlement.room_id == room_id,
                Settlement.is_verified.is_(True),
                Settlement.status == SettlementStatus.APPROVED.value,
            )
            .all()
        )
