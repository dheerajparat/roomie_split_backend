"""Data access repository for Room, RoomMembership, and RoomJoinRequest queries (eager-loaded)."""

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.constants import MembershipStatus
from app.modules.rooms.models import Room, RoomJoinRequest, RoomMembership


class RoomRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, room_id: int) -> Room | None:
        return self.db.query(Room).filter(Room.id == room_id).first()

    def get_by_code(self, room_code: str) -> Room | None:
        return self.db.query(Room).filter(Room.room_code == room_code.strip().upper()).first()

    def create_room(self, room: Room) -> Room:
        self.db.add(room)
        self.db.flush()
        return room

    def create_membership(self, membership: RoomMembership) -> RoomMembership:
        self.db.add(membership)
        self.db.flush()
        return membership

    def get_membership(self, room_id: int, user_id: int) -> RoomMembership | None:
        return (
            self.db.query(RoomMembership)
            .filter(
                RoomMembership.room_id == room_id,
                RoomMembership.user_id == user_id,
            )
            .first()
        )

    def get_membership_by_id_for_user(
        self, membership_id: int, user_id: int
    ) -> RoomMembership | None:
        return (
            self.db.query(RoomMembership)
            .filter(
                RoomMembership.id == membership_id,
                RoomMembership.user_id == user_id,
            )
            .first()
        )

    def get_user_accepted_memberships(
        self,
        user_id: int,
        *,
        include_archived: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[RoomMembership]:
        q = (
            self.db.query(RoomMembership)
            .join(Room, Room.id == RoomMembership.room_id)
            .options(joinedload(RoomMembership.room))
            .filter(
                RoomMembership.user_id == user_id,
                RoomMembership.status == MembershipStatus.ACCEPTED.value,
            )
        )
        if not include_archived:
            q = q.filter(Room.is_archived.is_(False))
        q = q.order_by(RoomMembership.id.desc())
        if offset:
            q = q.offset(offset)
        if limit is not None:
            q = q.limit(limit)
        return q.all()

    def count_accepted_members_by_rooms(self, room_ids: list[int]) -> dict[int, int]:
        if not room_ids:
            return {}
        rows = (
            self.db.query(RoomMembership.room_id, func.count(RoomMembership.id))
            .filter(
                RoomMembership.room_id.in_(room_ids),
                RoomMembership.status == MembershipStatus.ACCEPTED.value,
            )
            .group_by(RoomMembership.room_id)
            .all()
        )
        return {room_id: int(cnt) for room_id, cnt in rows}

    def get_pending_invitations_for_user(self, user_id: int) -> list[RoomMembership]:
        return (
            self.db.query(RoomMembership)
            .options(
                joinedload(RoomMembership.inviter),
                joinedload(RoomMembership.room).joinedload(Room.creator),
            )
            .filter(
                RoomMembership.user_id == user_id,
                RoomMembership.status == MembershipStatus.PENDING.value,
            )
            .order_by(RoomMembership.created_at.desc())
            .all()
        )

    def get_room_memberships_with_users(self, room_id: int) -> list[RoomMembership]:
        return (
            self.db.query(RoomMembership)
            .options(joinedload(RoomMembership.user))
            .filter(RoomMembership.room_id == room_id)
            .all()
        )

    def get_active_memberships_with_users(self, room_id: int) -> list[RoomMembership]:
        return (
            self.db.query(RoomMembership)
            .options(joinedload(RoomMembership.user))
            .filter(
                RoomMembership.room_id == room_id,
                RoomMembership.status == MembershipStatus.ACCEPTED.value,
            )
            .all()
        )

    def list_join_requests(self, room_id: int) -> list[RoomJoinRequest]:
        return (
            self.db.query(RoomJoinRequest)
            .options(joinedload(RoomJoinRequest.user))
            .filter(RoomJoinRequest.room_id == room_id)
            .order_by(RoomJoinRequest.created_at.desc())
            .all()
        )

    def get_join_request(self, request_id: int, room_id: int) -> RoomJoinRequest | None:
        return (
            self.db.query(RoomJoinRequest)
            .options(joinedload(RoomJoinRequest.user))
            .filter(RoomJoinRequest.id == request_id, RoomJoinRequest.room_id == room_id)
            .first()
        )
