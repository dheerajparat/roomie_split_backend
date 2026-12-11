from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models.membership import RoomMembership, MembershipStatus
from app.models.settlement import Settlement
from app.models.user import User
from app.schemas.balance import (
    BalanceSummary,
    SettlementCreate,
    SettlementDenyIn,
    SettlementNotificationOut,
    SettlementOut,
    SettlementVerifyOut,
)
from app.schemas.user import UserOut
from app.services.calculation import compute_room_balances
from app.routers.deps import get_current_user

router = APIRouter(prefix="/rooms", tags=["balances"])


def _to_settlement_out(s: Settlement) -> SettlementOut:
    derived_status = s.status or ("APPROVED" if s.is_verified else "PENDING")
    return SettlementOut(
        id=s.id,
        room_id=s.room_id,
        payer_id=s.payer_id,
        payer=UserOut.model_validate(s.payer),
        receiver_id=s.receiver_id,
        receiver=UserOut.model_validate(s.receiver),
        amount=s.amount,
        settled_at=s.settled_at,
        notes=s.notes,
        status=derived_status,
        payment_mode=s.payment_mode,
        denied_reason=s.denied_reason,
        is_verified=s.is_verified,
        verified_by_id=s.verified_by_id,
        verified_at=s.verified_at,
    )


def _to_notification_out(s: Settlement) -> SettlementNotificationOut:
    return SettlementNotificationOut(
        settlement_id=s.id,
        room_id=s.room_id,
        room_name=s.room.name,
        payer=UserOut.model_validate(s.payer),
        receiver=UserOut.model_validate(s.receiver) if s.receiver else None,
        amount=s.amount,
        settled_at=s.settled_at,
        notes=s.notes,
        status=s.status or ("APPROVED" if s.is_verified else "PENDING"),
        payment_mode=s.payment_mode,
        denied_reason=s.denied_reason,
    )


@router.get("/settlements/pending", response_model=List[SettlementNotificationOut])
def list_pending_settlement_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return pending settlement approvals waiting for the current receiver."""
    settlements = (
        db.query(Settlement)
        .filter(
            Settlement.receiver_id == current_user.id,
            Settlement.is_verified.is_(False),
            Settlement.status == "PENDING",
        )
        .order_by(Settlement.settled_at.desc())
        .all()
    )
    return [_to_notification_out(settlement) for settlement in settlements]


@router.get("/settlements/denied", response_model=List[SettlementNotificationOut])
def list_denied_settlement_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return denied settlements so the payer gets notified."""
    settlements = (
        db.query(Settlement)
        .filter(
            Settlement.payer_id == current_user.id,
            Settlement.status == "DENIED",
        )
        .order_by(Settlement.settled_at.desc())
        .limit(20)
        .all()
    )
    return [_to_notification_out(settlement) for settlement in settlements]

@router.get("/{room_id}/balances", response_model=BalanceSummary)
def get_balances(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Calculate and return net balances and simplified who-owes-whom suggestions."""
    # Verify user is an active member
    mem = (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == current_user.id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )
    if not mem:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not an active member of this room",
        )

    return compute_room_balances(db, room_id)

@router.post("/{room_id}/settle", response_model=SettlementOut, status_code=status.HTTP_201_CREATED)
def record_settlement(
    room_id: int,
    settle_in: SettlementCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Record a debt settlement payment from current user to receiver."""
    sender_mem = (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == current_user.id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )
    if not sender_mem:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not an active member of this room",
        )

    if settle_in.receiver_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot record a settlement to yourself",
        )

    # Verify receiver exists and is in room
    rec_mem = (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == settle_in.receiver_id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )
    if not rec_mem:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Receiver is not an active member of this room",
        )

    raw_mode = (settle_in.payment_mode or "").strip().upper()
    payment_mode = raw_mode if raw_mode in {"ONLINE_UPI", "OFFLINE_CASH"} else None
    notes = (settle_in.notes or "").strip() or (
        "Paid via Online UPI"
        if payment_mode == "ONLINE_UPI"
        else "Paid via Offline / Cash"
        if payment_mode == "OFFLINE_CASH"
        else "Debt settlement"
    )

    settlement = Settlement(
        room_id=room_id,
        payer_id=current_user.id,
        receiver_id=settle_in.receiver_id,
        amount=round(settle_in.amount, 2),
        notes=notes[:255],
        status="PENDING",
        payment_mode=payment_mode,
    )
    db.add(settlement)
    db.commit()
    db.refresh(settlement)

    return _to_settlement_out(settlement)

@router.get("/{room_id}/settlements", response_model=List[SettlementOut])
def list_settlements(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all settlements for the room."""
    # Verify user is an active member
    mem = (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == current_user.id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )
    if not mem:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not an active member of this room",
        )

    settlements = (
        db.query(Settlement)
        .filter(Settlement.room_id == room_id)
        .order_by(Settlement.settled_at.desc())
        .all()
    )
    return [_to_settlement_out(s) for s in settlements]

@router.post(
    "/{room_id}/settlements/{settlement_id}/verify",
    response_model=SettlementVerifyOut,
)
def verify_settlement(
    room_id: int,
    settlement_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Verify/confirm a settlement. Only the receiver of the settlement can verify it,
    confirming they actually received the money.
    """
    settlement = (
        db.query(Settlement)
        .filter(Settlement.id == settlement_id, Settlement.room_id == room_id)
        .first()
    )
    if not settlement:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Settlement not found",
        )

    # Only the receiver can verify they received the money
    if settlement.receiver_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the receiver of the payment can verify this settlement",
        )

    if settlement.is_verified or settlement.status == "APPROVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Settlement is already verified",
        )

    if settlement.status == "DENIED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Settlement was already denied; ask the payer to submit a new payment",
        )

    settlement.is_verified = True
    settlement.status = "APPROVED"
    settlement.denied_reason = None
    settlement.verified_by_id = current_user.id
    settlement.verified_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(settlement)

    return SettlementVerifyOut(
        id=settlement.id,
        status=settlement.status,
        is_verified=settlement.is_verified,
        verified_by_id=settlement.verified_by_id,
        verified_at=settlement.verified_at,
        denied_reason=settlement.denied_reason,
    )


@router.post(
    "/{room_id}/settlements/{settlement_id}/deny",
    response_model=SettlementVerifyOut,
)
def deny_settlement(
    room_id: int,
    settlement_id: int,
    deny_in: Optional[SettlementDenyIn] = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Deny/reject a pending settlement when the receiver has not received the money."""
    settlement = (
        db.query(Settlement)
        .filter(Settlement.id == settlement_id, Settlement.room_id == room_id)
        .first()
    )
    if not settlement:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Settlement not found",
        )

    if settlement.receiver_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the receiver of the payment can deny this settlement",
        )

    if settlement.is_verified or settlement.status == "APPROVED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Settlement is already approved and cannot be denied",
        )

    if settlement.status == "DENIED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Settlement is already denied",
        )

    reason = (
        (deny_in.reason or "").strip()[:255]
        if deny_in and deny_in.reason
        else "Payment not received"
    )
    settlement.is_verified = False
    settlement.status = "DENIED"
    settlement.denied_reason = reason
    settlement.verified_by_id = current_user.id
    settlement.verified_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(settlement)

    return SettlementVerifyOut(
        id=settlement.id,
        status=settlement.status,
        is_verified=settlement.is_verified,
        verified_by_id=settlement.verified_by_id,
        verified_at=settlement.verified_at,
        denied_reason=settlement.denied_reason,
    )
