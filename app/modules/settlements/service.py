"""Business logic for settlement state machine, over-settlement protection, and audit trail."""

from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.constants import MembershipStatus, PaymentMode, SettlementStatus
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.modules.audit.service import AuditService
from app.modules.balances.service import BalanceService
from app.modules.rooms.repository import RoomRepository
from app.modules.settlements.models import Settlement
from app.modules.settlements.repository import SettlementRepository
from app.modules.settlements.schemas import (
    SettlementCreate,
    SettlementDenyIn,
    SettlementOut,
    SettlementVerifyOut,
)
from app.modules.users.models import User
from app.modules.users.schemas import UserOut
from app.shared.permissions import require_active_room_member
from app.shared.utils import to_decimal, utc_now


class SettlementService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = SettlementRepository(db)
        self.room_repo = RoomRepository(db)
        self.audit = AuditService(db)

    @staticmethod
    def to_settlement_out(s: Settlement) -> SettlementOut:
        derived_status = s.status or (
            SettlementStatus.APPROVED.value if s.is_verified else SettlementStatus.PENDING.value
        )
        return SettlementOut(
            id=s.id,
            room_id=s.room_id,
            payer_id=s.payer_id,
            payer=UserOut.model_validate(s.payer),
            receiver_id=s.receiver_id,
            receiver=UserOut.model_validate(s.receiver),
            amount=float(to_decimal(s.amount)),
            settled_at=s.settled_at,
            notes=s.notes,
            status=derived_status,
            payment_mode=s.payment_mode,
            payment_reference_id=getattr(s, "payment_reference_id", None),
            receipt_url=getattr(s, "receipt_url", None),
            denied_reason=s.denied_reason,
            is_verified=s.is_verified,
            verified_by_id=s.verified_by_id,
            verified_at=s.verified_at,
        )

    def record_settlement(
        self, room_id: int, settle_in: SettlementCreate, current_user: User
    ) -> SettlementOut:
        require_active_room_member(self.db, room_id, current_user.id)

        if settle_in.receiver_id == current_user.id:
            raise ValidationError("You cannot record a settlement to yourself")

        rec_mem = self.room_repo.get_membership(room_id, settle_in.receiver_id)
        if rec_mem is None or rec_mem.status != MembershipStatus.ACCEPTED.value:
            raise ValidationError("Receiver is not an active member of this room")

        amount_dec = to_decimal(settle_in.amount)
        if amount_dec <= Decimal("0.00"):
            raise ValidationError("Settlement amount must be at least 0.01")

        # Prevent over-settlement: verify payer actually owes >= pending + new amount
        balances = BalanceService(self.db).compute_room_balances(room_id)
        payer_bal = next(
            (m for m in balances.member_balances if m.user_id == current_user.id),
            None,
        )
        payer_net = to_decimal(payer_bal.net_balance) if payer_bal else Decimal("0.00")
        if payer_net >= Decimal("0.00"):
            raise ValidationError("You do not have an outstanding debt in this room.")

        pending_sum = to_decimal(self.repo.sum_pending_for_payer(room_id, current_user.id))
        max_owed = -payer_net
        if pending_sum + amount_dec > max_owed + Decimal("0.01"):
            raise ValidationError(
                f"Settlement amount ({amount_dec}) plus pending settlements ({pending_sum}) exceeds your outstanding balance ({max_owed})."
            )

        payment_mode = settle_in.payment_mode
        notes = (settle_in.notes or "").strip() or (
            "Paid via Online UPI"
            if payment_mode == PaymentMode.ONLINE_UPI.value
            else "Paid via Offline / Cash"
            if payment_mode == PaymentMode.OFFLINE_CASH.value
            else "Debt settlement"
        )

        # UPI ID or receipt upload NEVER auto-verifies a payment.
        settlement = Settlement(
            room_id=room_id,
            payer_id=current_user.id,
            receiver_id=settle_in.receiver_id,
            amount=amount_dec,
            notes=notes[:255],
            status=SettlementStatus.PENDING.value,
            payment_mode=payment_mode,
            payment_reference_id=(settle_in.payment_reference_id or "").strip()[:100] or None,
            receipt_url=(settle_in.receipt_url or "").strip()[:500] or None,
            is_verified=False,
        )
        self.repo.create(settlement)
        self.audit.record(
            action="SETTLEMENT_CREATED",
            entity_type="settlement",
            entity_id=settlement.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"receiver_id": settle_in.receiver_id, "amount": str(amount_dec)},
        )
        self.db.commit()
        created = self.repo.get_by_id_in_room(settlement.id, room_id)
        assert created is not None
        return self.to_settlement_out(created)

    def list_settlements(
        self,
        room_id: int,
        current_user: User,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[SettlementOut]:
        require_active_room_member(self.db, room_id, current_user.id)
        settlements = self.repo.list_by_room(room_id, limit=limit, offset=offset)
        return [self.to_settlement_out(s) for s in settlements]

    def verify_settlement(
        self, room_id: int, settlement_id: int, current_user: User
    ) -> SettlementVerifyOut:
        require_active_room_member(self.db, room_id, current_user.id)
        settlement = self.repo.get_by_id_in_room(
            settlement_id, room_id, for_update=True
        )
        if settlement is None:
            raise NotFoundError("Settlement not found")

        if settlement.receiver_id != current_user.id:
            raise AuthorizationError(
                "Only the receiver of the payment can verify this settlement"
            )

        if settlement.is_verified or settlement.status == SettlementStatus.APPROVED.value:
            raise ConflictError("Settlement is already verified")
        if settlement.status == SettlementStatus.DENIED.value:
            raise ConflictError(
                "Settlement was already denied; ask the payer to submit a new payment"
            )
        if settlement.status == SettlementStatus.CANCELLED.value:
            raise ConflictError("Settlement was cancelled by the payer")

        now = utc_now()
        ok = self.repo.transition_pending_status(
            settlement_id=settlement.id,
            room_id=room_id,
            new_status=SettlementStatus.APPROVED.value,
            is_verified=True,
            verified_by_id=current_user.id,
            verified_at=now,
            denied_reason=None,
        )
        if not ok:
            raise ConflictError("Settlement state changed concurrently; please refresh")

        self.audit.record(
            action="SETTLEMENT_APPROVED",
            entity_type="settlement",
            entity_id=settlement.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"amount": str(to_decimal(settlement.amount))},
        )
        self.db.commit()
        self.db.expire_all()
        updated = self.repo.get_by_id_in_room(settlement.id, room_id)
        assert updated is not None
        return SettlementVerifyOut(
            id=updated.id,
            status=updated.status,
            is_verified=updated.is_verified,
            verified_by_id=updated.verified_by_id,
            verified_at=updated.verified_at,
            denied_reason=updated.denied_reason,
        )

    def deny_settlement(
        self,
        room_id: int,
        settlement_id: int,
        deny_in: SettlementDenyIn | None,
        current_user: User,
    ) -> SettlementVerifyOut:
        require_active_room_member(self.db, room_id, current_user.id)
        settlement = self.repo.get_by_id_in_room(
            settlement_id, room_id, for_update=True
        )
        if settlement is None:
            raise NotFoundError("Settlement not found")

        if settlement.receiver_id != current_user.id:
            raise AuthorizationError(
                "Only the receiver of the payment can deny this settlement"
            )

        if settlement.is_verified or settlement.status == SettlementStatus.APPROVED.value:
            raise ConflictError("Settlement is already approved and cannot be denied")
        if settlement.status == SettlementStatus.DENIED.value:
            raise ConflictError("Settlement is already denied")
        if settlement.status == SettlementStatus.CANCELLED.value:
            raise ConflictError("Settlement was already cancelled")

        reason = (
            (deny_in.reason or "").strip()[:255]
            if deny_in and deny_in.reason
            else "Payment not received"
        )
        now = utc_now()
        ok = self.repo.transition_pending_status(
            settlement_id=settlement.id,
            room_id=room_id,
            new_status=SettlementStatus.DENIED.value,
            is_verified=False,
            verified_by_id=current_user.id,
            verified_at=now,
            denied_reason=reason,
        )
        if not ok:
            raise ConflictError("Settlement state changed concurrently; please refresh")

        self.audit.record(
            action="SETTLEMENT_DENIED",
            entity_type="settlement",
            entity_id=settlement.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"reason": reason},
        )
        self.db.commit()
        self.db.expire_all()
        updated = self.repo.get_by_id_in_room(settlement.id, room_id)
        assert updated is not None
        return SettlementVerifyOut(
            id=updated.id,
            status=updated.status,
            is_verified=updated.is_verified,
            verified_by_id=updated.verified_by_id,
            verified_at=updated.verified_at,
            denied_reason=updated.denied_reason,
        )

    def cancel_settlement(
        self, room_id: int, settlement_id: int, current_user: User
    ) -> SettlementOut:
        require_active_room_member(self.db, room_id, current_user.id)
        settlement = self.repo.get_by_id_in_room(
            settlement_id, room_id, for_update=True
        )
        if settlement is None:
            raise NotFoundError("Settlement not found")

        if settlement.payer_id != current_user.id:
            raise AuthorizationError("Only the payer can cancel a pending settlement")

        if settlement.status != SettlementStatus.PENDING.value or settlement.is_verified:
            raise ConflictError("Only pending settlements can be cancelled")

        now = utc_now()
        ok = self.repo.transition_pending_status(
            settlement_id=settlement.id,
            room_id=room_id,
            new_status=SettlementStatus.CANCELLED.value,
            is_verified=False,
            verified_by_id=None,
            verified_at=now,
            denied_reason=None,
        )
        if not ok:
            raise ConflictError("Settlement state changed concurrently; please refresh")

        self.audit.record(
            action="SETTLEMENT_CANCELLED",
            entity_type="settlement",
            entity_id=settlement.id,
            actor_user_id=current_user.id,
            room_id=room_id,
        )
        self.db.commit()
        self.db.expire_all()
        updated = self.repo.get_by_id_in_room(settlement.id, room_id)
        assert updated is not None
        return self.to_settlement_out(updated)
