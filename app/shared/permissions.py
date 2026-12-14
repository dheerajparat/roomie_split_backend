"""Centralized authentication, role-based access control, and room membership permissions."""

from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session, aliased

from app.core.config import settings
from app.core.constants import MembershipStatus, UserRole
from app.core.exceptions import AuthenticationError, AuthorizationError, NotFoundError
from app.core.security import decode_access_token
from app.db.session import get_db
from app.modules.rooms.models import Room, RoomMembership
from app.modules.users.models import User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_STR}/auth/login")


def get_current_user(
    db: Session = Depends(get_db),
    token: str = Depends(oauth2_scheme),
) -> User:
    """Validate Bearer JWT access token, token_version, and active account status."""
    payload = decode_access_token(token)
    if payload is None:
        raise AuthenticationError("Could not validate credentials")

    raw_sub = payload.get("sub")
    try:
        user_id = int(raw_sub)
    except (TypeError, ValueError) as exc:
        raise AuthenticationError("Could not validate credentials") from exc

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise AuthenticationError("Could not validate credentials")

    if not user.is_active:
        raise AuthenticationError("User account is deactivated")

    raw_ver = payload.get("ver")
    try:
        token_ver = 0 if raw_ver is None else int(raw_ver)
    except (TypeError, ValueError) as exc:
        raise AuthenticationError("Could not validate credentials") from exc
    if token_ver != int(user.token_version or 0):
        raise AuthenticationError("Session has expired or been revoked")

    return user


def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    if not current_user.is_active:
        raise AuthenticationError("User account is deactivated")
    return current_user


def require_admin(
    current_user: User = Depends(get_current_user),
) -> User:
    """Ensure the authenticated caller holds the admin role."""
    is_env_admin = (
        bool(settings.admin_emails_list)
        and current_user.email.strip().lower() in settings.admin_emails_list
    )
    if current_user.role != UserRole.ADMIN.value and not is_env_admin:
        raise AuthorizationError("Administrator privileges required")
    return current_user


def get_active_membership(
    db: Session,
    room_id: int,
    user_id: int,
) -> RoomMembership | None:
    return (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == user_id,
            RoomMembership.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )


def require_active_room_member(
    db: Session,
    room_id: int,
    user_id: int,
    detail: str = "You are not an active member of this room",
) -> RoomMembership:
    membership = get_active_membership(db, room_id, user_id)
    if membership is None:
        raise AuthorizationError(detail)
    return membership


def require_room_member(
    db: Session,
    room_id: int,
    user_id: int,
) -> RoomMembership:
    membership = (
        db.query(RoomMembership)
        .filter(
            RoomMembership.room_id == room_id,
            RoomMembership.user_id == user_id,
        )
        .first()
    )
    if membership is None:
        raise AuthorizationError("You are not a member of this room")
    return membership


def require_room_creator(
    db: Session,
    room_id: int,
    user_id: int,
) -> Room:
    room = db.query(Room).filter(Room.id == room_id).first()
    if room is None:
        raise NotFoundError("Room not found")
    if room.created_by_id != user_id:
        raise AuthorizationError("Only the room creator can perform this action")
    return room


def users_share_active_room(
    db: Session,
    user_a_id: int,
    user_b_id: int,
) -> bool:
    """Return True if two users share at least one ACCEPTED room membership."""
    if user_a_id == user_b_id:
        return True
    m1 = aliased(RoomMembership)
    m2 = aliased(RoomMembership)
    shared = (
        db.query(m1.id)
        .join(m2, m1.room_id == m2.room_id)
        .filter(
            m1.user_id == user_a_id,
            m1.status == MembershipStatus.ACCEPTED.value,
            m2.user_id == user_b_id,
            m2.status == MembershipStatus.ACCEPTED.value,
        )
        .first()
    )
    return shared is not None
