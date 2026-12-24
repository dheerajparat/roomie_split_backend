"""Data access repository for Settlement entities (eager-loaded + atomic state transitions)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.constants import SettlementStatus
from app.modules.settlements.models import Settlement


class SettlementRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(self, settlement: Settlement) -> Settlement:
        self.db.add(settlement)
        self.db.flush()
        return settlement

    def get_by_id_in_room(
        self, settlement_id: int, room_id: int, *, for_update: bool = False
    ) -> Settlement | None:
        q = self.db.query(Settlement)
        if not for_update:
            # Avoid LEFT OUTER JOIN with FOR UPDATE, which PostgreSQL rejects.
            q = q.options(joinedload(Settlement.payer), joinedload(Settlement.receiver))
        q = q.filter(Settlement.id == settlement_id, Settlement.room_id == room_id)
        if for_update:
            q = q.with_for_update()
        return q.first()

    def sum_pending_for_payer(self, room_id: int, payer_id: int) -> Decimal:
        total = (
            self.db.query(func.coalesce(func.sum(Settlement.amount), 0))
            .filter(
                Settlement.room_id == room_id,
                Settlement.payer_id == payer_id,
                Settlement.status == SettlementStatus.PENDING.value,
            )
            .scalar()
        )
        return Decimal(str(total or "0.00"))

    def transition_pending_status(
        self,
        *,
        settlement_id: int,
        room_id: int,
        new_status: str,
        is_verified: bool,
        verified_by_id: int | None,
        verified_at: datetime | None,
        denied_reason: str | None = None,
    ) -> bool:
        """Atomically transition PENDING -> target status; returns False on race/conflict."""
        updated = (
            self.db.query(Settlement)
            .filter(
                Settlement.id == settlement_id,
                Settlement.room_id == room_id,
                Settlement.status == SettlementStatus.PENDING.value,
            )
            .update(
                {
                    "status": new_status,
                    "is_verified": is_verified,
                    "verified_by_id": verified_by_id,
                    "verified_at": verified_at,
                    "denied_reason": denied_reason,
                },
                synchronize_session=False,
            )
        )
        return updated == 1

    def list_by_room(
        self, room_id: int, *, limit: int | None = None, offset: int = 0
    ) -> list[Settlement]:
        q = (
            self.db.query(Settlement)
            .options(joinedload(Settlement.payer), joinedload(Settlement.receiver))
            .filter(Settlement.room_id == room_id)
            .order_by(Settlement.settled_at.desc())
        )
        if offset:
            q = q.offset(offset)
        if limit is not None:
            q = q.limit(limit)
        return q.all()
