"""Settlements HTTP router."""

from typing import List, Optional

from fastapi import APIRouter, Body, Depends, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.settlements.schemas import (
    SettlementCreate,
    SettlementDenyIn,
    SettlementOut,
    SettlementVerifyOut,
)
from app.modules.settlements.service import SettlementService
from app.modules.users.models import User
from app.shared.pagination import PaginationParams
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/rooms", tags=["settlements"])


@router.post("/{room_id}/settle", response_model=SettlementOut, status_code=status.HTTP_201_CREATED)
def record_settlement(
    room_id: int,
    settle_in: SettlementCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return SettlementService(db).record_settlement(room_id, settle_in, current_user)


@router.get("/{room_id}/settlements", response_model=List[SettlementOut])
def list_settlements(
    room_id: int,
    pagination: PaginationParams = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return SettlementService(db).list_settlements(
        room_id,
        current_user,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.post("/{room_id}/settlements/{settlement_id}/verify", response_model=SettlementVerifyOut)
def verify_settlement(
    room_id: int,
    settlement_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return SettlementService(db).verify_settlement(room_id, settlement_id, current_user)


@router.post("/{room_id}/settlements/{settlement_id}/deny", response_model=SettlementVerifyOut)
def deny_settlement(
    room_id: int,
    settlement_id: int,
    deny_in: Optional[SettlementDenyIn] = Body(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return SettlementService(db).deny_settlement(
        room_id, settlement_id, deny_in, current_user
    )


@router.post("/{room_id}/settlements/{settlement_id}/cancel", response_model=SettlementOut)
def cancel_settlement(
    room_id: int,
    settlement_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return SettlementService(db).cancel_settlement(room_id, settlement_id, current_user)
