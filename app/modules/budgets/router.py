"""Budgets HTTP router."""

from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.budgets.schemas import (
    BudgetHistoryOut,
    BudgetUtilizationOut,
    MemberBudgetUpdate,
    RoomBudgetOut,
    RoomBudgetUpdate,
)
from app.modules.budgets.service import BudgetService
from app.modules.users.models import User
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/rooms", tags=["budgets"])


@router.get("/{room_id}/budget", response_model=RoomBudgetOut)
def get_room_budget(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return BudgetService(db).get_budget(room_id, current_user.id)


@router.put("/{room_id}/budget", response_model=RoomBudgetOut)
def update_room_budget(
    room_id: int,
    budget_in: RoomBudgetUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return BudgetService(db).update_budget(room_id, current_user.id, budget_in)


@router.put("/{room_id}/budget/member")
def update_member_budget(
    room_id: int,
    payload: MemberBudgetUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return BudgetService(db).update_member_budget(
        room_id, current_user.id, payload.member_budget
    )


@router.get("/{room_id}/budget/history", response_model=List[BudgetHistoryOut])
def get_budget_history(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return BudgetService(db).list_history(room_id, current_user.id)


@router.get("/{room_id}/budget/utilization", response_model=BudgetUtilizationOut)
def get_budget_utilization(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return BudgetService(db).get_utilization(room_id, current_user.id)
