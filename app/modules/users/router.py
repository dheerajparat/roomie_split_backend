"""Users HTTP router for profile, deactivation, deletion, and admin status management."""

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.auth.schemas import MessageResponse
from app.modules.users.models import User
from app.modules.users.schemas import AccountDeleteRequest, UserOut, UserProfileUpdate
from app.modules.users.service import UserService
from app.shared.permissions import get_current_user, require_admin

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserOut)
def get_my_profile(current_user: User = Depends(get_current_user)):
    return UserOut.model_validate(current_user)


@router.patch("/me", response_model=UserOut)
def update_my_profile(
    payload: UserProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return UserService(db).update_profile(current_user, payload)


@router.post("/me/deactivate", response_model=UserOut)
def deactivate_my_account(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return UserService(db).deactivate_account(current_user)


@router.delete("/me", response_model=MessageResponse)
def delete_my_account(
    payload: AccountDeleteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    UserService(db).delete_own_account(current_user, payload.password)
    return MessageResponse(message="Account deleted and active sessions revoked.")


@router.post("/{user_id}/activate", response_model=UserOut)
def admin_activate_user(
    user_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    return UserService(db).set_user_active_status(user_id, active=True)


@router.post("/{user_id}/deactivate", response_model=UserOut)
def admin_deactivate_user(
    user_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    return UserService(db).set_user_active_status(user_id, active=False)
