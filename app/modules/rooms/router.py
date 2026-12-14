"""Rooms HTTP router (CRUD, invitations, roles, settings, ownership transfer, archive, join requests)."""

from typing import List

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.rooms.schemas import (
    InvitationResponse,
    OwnershipTransferRequest,
    RoomCreate,
    RoomDetailOut,
    RoomInvitationOut,
    RoomInviteRequest,
    RoomJoinByCodeRequest,
    RoomJoinRequestOut,
    RoomMembershipOut,
    RoomOut,
    RoomRoleUpdate,
    RoomSettingsUpdate,
)
from app.modules.rooms.service import RoomService
from app.modules.users.models import User
from app.shared.pagination import PaginationParams
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/rooms", tags=["rooms"])


@router.post("", response_model=RoomDetailOut, status_code=status.HTTP_201_CREATED)
def create_room(
    room_in: RoomCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).create_room(room_in, current_user)


@router.get("", response_model=List[RoomOut])
def list_user_rooms(
    include_archived: bool = False,
    pagination: PaginationParams = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).list_user_rooms(
        current_user,
        include_archived=include_archived,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.get("/invitations/pending", response_model=List[RoomInvitationOut])
def get_pending_invitations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).get_pending_invitations(current_user)


@router.post("/invitations/{membership_id}/respond")
def respond_to_invitation(
    membership_id: int,
    resp: InvitationResponse,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).respond_to_invitation(membership_id, resp, current_user)


@router.post("/join", response_model=RoomJoinRequestOut, status_code=status.HTTP_201_CREATED)
def request_join_room(
    payload: RoomJoinByCodeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).request_join_by_code(payload, current_user)


@router.get("/{room_id}", response_model=RoomDetailOut)
def get_room_details(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).get_room_details(room_id, current_user)


@router.patch("/{room_id}/settings", response_model=RoomDetailOut)
def update_room_settings(
    room_id: int,
    payload: RoomSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).update_settings(room_id, payload, current_user)


@router.post("/{room_id}/invite", response_model=RoomMembershipOut)
def invite_user_to_room(
    room_id: int,
    req: RoomInviteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).invite_user(room_id, req, current_user)


@router.put("/{room_id}/members/{user_id}/role", response_model=RoomMembershipOut)
def update_member_role(
    room_id: int,
    user_id: int,
    payload: RoomRoleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).update_member_role(room_id, user_id, payload.role, current_user)


@router.post("/{room_id}/transfer-ownership", response_model=RoomDetailOut)
def transfer_room_ownership(
    room_id: int,
    payload: OwnershipTransferRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).transfer_ownership(room_id, payload.new_owner_id, current_user)


@router.post("/{room_id}/archive", response_model=RoomDetailOut)
def archive_room(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).set_archived(room_id, archived=True, current_user=current_user)


@router.post("/{room_id}/unarchive", response_model=RoomDetailOut)
def unarchive_room(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).set_archived(room_id, archived=False, current_user=current_user)


@router.get("/{room_id}/join-requests", response_model=List[RoomJoinRequestOut])
def list_room_join_requests(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).list_join_requests(room_id, current_user)


@router.post("/{room_id}/join-requests/{request_id}/respond", response_model=RoomJoinRequestOut)
def respond_room_join_request(
    room_id: int,
    request_id: int,
    resp: InvitationResponse,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return RoomService(db).respond_join_request(room_id, request_id, resp.action, current_user)


@router.delete("/{room_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_room(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    RoomService(db).delete_room(room_id, current_user)
    return None


@router.delete("/{room_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_room_member(
    room_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    RoomService(db).remove_member(room_id, user_id, current_user)
    return None
