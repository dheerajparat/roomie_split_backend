"""Balances HTTP router."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.balances.schemas import BalanceSummary
from app.modules.balances.service import BalanceService
from app.modules.users.models import User
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/rooms", tags=["balances"])


@router.get("/{room_id}/balances", response_model=BalanceSummary)
def get_balances(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Calculate and return net balances and simplified who-owes-whom suggestions."""
    return BalanceService(db).get_room_balances(room_id, current_user.id)
