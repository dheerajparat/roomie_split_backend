"""Business logic for rooms, roles, invitations, join requests, archive, ownership transfer, and settings."""

from datetime import timedelta
import secrets

from sqlalchemy.orm import Session

from app.core.constants import JoinRequestStatus, MembershipStatus, RoomRole
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.modules.audit.service import AuditService
from app.modules.rooms.models import Room, RoomJoinRequest, RoomMembership
from app.modules.rooms.repository import RoomRepository
from app.modules.rooms.schemas import (
    InvitationResponse,
    RoomCreate,
    RoomDetailOut,
    RoomInvitationOut,
    RoomInviteRequest,
    RoomJoinByCodeRequest,
    RoomJoinRequestOut,
    RoomMembershipOut,
    RoomOut,
    RoomSettingsUpdate,
)
from app.modules.users.models import User
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import UserOut
from app.shared.permissions import (
    require_active_room_member,
    require_room_creator,
    require_room_member,
)
from app.shared.utils import ensure_utc, parse_category_budgets, to_decimal, utc_now


class RoomService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = RoomRepository(db)
        self.user_repo = UserRepository(db)
        self.audit = AuditService(db)

    @staticmethod
    def _require_room_admin(room: Room, mem: RoomMembership, user_id: int) -> None:
        if room.created_by_id != user_id and mem.role != RoomRole.ADMIN.value:
            raise AuthorizationError("Room admin privileges required")

    @staticmethod
    def _to_membership_out(m: RoomMembership) -> RoomMembershipOut:
        return RoomMembershipOut(
            id=m.id,
            user_id=m.user.id,
            user=UserOut.model_validate(m.user),
            status=m.status,
            role=getattr(m, "role", RoomRole.MEMBER.value) or RoomRole.MEMBER.value,
            member_budget=(
                float(to_decimal(m.member_budget))
                if getattr(m, "member_budget", None) is not None
                else None
            ),
            created_at=m.created_at,
            responded_at=m.responded_at,
        )

    def create_room(self, room_in: RoomCreate, current_user: User) -> RoomDetailOut:
        code = secrets.token_hex(4).upper()
        db_room = Room(
            name=room_in.name,
            description=room_in.description,
            room_code=code,
            created_by_id=current_user.id,
            monthly_budget=(
                to_decimal(room_in.monthly_budget)
                if room_in.monthly_budget is not None
                else None
            ),
            currency=room_in.currency.strip().upper(),
        )
        self.repo.create_room(db_room)

        now = utc_now()
        membership = RoomMembership(
            room_id=db_room.id,
            user_id=current_user.id,
            status=MembershipStatus.ACCEPTED.value,
            role=RoomRole.ADMIN.value,
            invited_by_id=current_user.id,
            responded_at=now,
        )
        self.repo.create_membership(membership)
        self.audit.record(
            action="ROOM_CREATED",
            entity_type="room",
            entity_id=db_room.id,
            actor_user_id=current_user.id,
            room_id=db_room.id,
            details={"name": db_room.name},
        )
        self.db.commit()
        self.db.refresh(db_room)
        self.db.refresh(membership)

        memberships_out = [
            RoomMembershipOut(
                id=membership.id,
                user_id=current_user.id,
                user=UserOut.model_validate(current_user),
                status=membership.status,
                role=membership.role,
                member_budget=None,
                created_at=membership.created_at,
                responded_at=membership.responded_at,
            )
        ]

        return RoomDetailOut(
            id=db_room.id,
            name=db_room.name,
            description=db_room.description,
            room_code=db_room.room_code,
            created_by_id=db_room.created_by_id,
            created_at=db_room.created_at,
            total_members=1,
            my_status=MembershipStatus.ACCEPTED.value,
            my_role=RoomRole.ADMIN.value,
            is_archived=db_room.is_archived,
            currency=db_room.currency,
            default_split_mode=db_room.default_split_mode,
            allow_member_invites=db_room.allow_member_invites,
            require_expense_approval=db_room.require_expense_approval,
            monthly_budget=(
                float(to_decimal(db_room.monthly_budget))
                if db_room.monthly_budget is not None
                else None
            ),
            category_budgets=parse_category_budgets(db_room.category_budgets_json),
            memberships=memberships_out,
        )

    def list_user_rooms(
        self,
        current_user: User,
        *,
        include_archived: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[RoomOut]:
        memberships = self.repo.get_user_accepted_memberships(
            current_user.id,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )
        room_ids = [m.room_id for m in memberships if m.room is not None]
        counts = self.repo.count_accepted_members_by_rooms(room_ids)

        results: list[RoomOut] = []
        for m in memberships:
            r = m.room
            if r is None:
                continue
            results.append(
                RoomOut(
                    id=r.id,
                    name=r.name,
                    description=r.description,
                    room_code=r.room_code,
                    created_by_id=r.created_by_id,
                    created_at=r.created_at,
                    total_members=counts.get(r.id, 0),
                    my_status=m.status,
                    my_role=m.role,
                    is_archived=bool(getattr(r, "is_archived", False)),
                    currency=getattr(r, "currency", "INR") or "INR",
                    default_split_mode=getattr(r, "default_split_mode", "EQUAL") or "EQUAL",
                    allow_member_invites=bool(getattr(r, "allow_member_invites", True)),
                    require_expense_approval=bool(getattr(r, "require_expense_approval", False)),
                    monthly_budget=(
                        float(to_decimal(r.monthly_budget))
                        if r.monthly_budget is not None
                        else None
                    ),
                    category_budgets=parse_category_budgets(r.category_budgets_json),
                )
            )
        return results

    def get_pending_invitations(self, current_user: User) -> list[RoomInvitationOut]:
        pending = self.repo.get_pending_invitations_for_user(current_user.id)
        now = utc_now()
        results: list[RoomInvitationOut] = []
        for m in pending:
            exp = ensure_utc(getattr(m, "expires_at", None))
            if exp is not None and exp < now:
                continue
            inviter = m.inviter or m.room.creator
            results.append(
                RoomInvitationOut(
                    membership_id=m.id,
                    room_id=m.room_id,
                    room_name=m.room.name,
                    room_description=m.room.description,
                    invited_by=UserOut.model_validate(inviter),
                    expires_at=m.expires_at,
                    created_at=m.created_at,
                )
            )
        return results

    def respond_to_invitation(
        self, membership_id: int, resp: InvitationResponse, current_user: User
    ) -> dict[str, object]:
        membership = self.repo.get_membership_by_id_for_user(
            membership_id, current_user.id
        )
        if membership is None:
            raise NotFoundError("Invitation not found")

        if membership.status != MembershipStatus.PENDING.value:
            raise ConflictError(f"Invitation already responded: {membership.status}")

        exp = ensure_utc(getattr(membership, "expires_at", None))
        if exp is not None and exp < utc_now():
            raise ValidationError("This room invitation has expired.")

        action_upper = resp.action.strip().upper()
        if action_upper in {"ACCEPT", "APPROVE"}:
            membership.status = MembershipStatus.ACCEPTED.value
        elif action_upper in {"REJECT", "DECLINE"}:
            membership.status = MembershipStatus.REJECTED.value
        else:
            raise ValidationError("Action must be ACCEPT or REJECT")

        membership.responded_at = utc_now()
        self.audit.record(
            action="ROOM_INVITATION_RESPONDED",
            entity_type="room_membership",
            entity_id=membership.id,
            actor_user_id=current_user.id,
            room_id=membership.room_id,
            details={"new_status": membership.status},
        )
        self.db.commit()
        return {
            "status": "success",
            "new_status": membership.status,
            "room_id": membership.room_id,
        }

    def get_room_details(self, room_id: int, current_user: User) -> RoomDetailOut:
        user_mem = require_room_member(self.db, room_id, current_user.id)
        room = self.repo.get_by_id(room_id)
        if room is None:
            raise NotFoundError("Room not found")

        memberships = self.repo.get_room_memberships_with_users(room_id)
        active_count = sum(
            1 for m in memberships if m.status == MembershipStatus.ACCEPTED.value
        )

        return RoomDetailOut(
            id=room.id,
            name=room.name,
            description=room.description,
            room_code=room.room_code,
            created_by_id=room.created_by_id,
            created_at=room.created_at,
            total_members=active_count,
            my_status=user_mem.status,
            my_role=user_mem.role,
            is_archived=bool(getattr(room, "is_archived", False)),
            currency=getattr(room, "currency", "INR") or "INR",
            default_split_mode=getattr(room, "default_split_mode", "EQUAL") or "EQUAL",
            allow_member_invites=bool(getattr(room, "allow_member_invites", True)),
            require_expense_approval=bool(getattr(room, "require_expense_approval", False)),
            monthly_budget=(
                float(to_decimal(room.monthly_budget))
                if room.monthly_budget is not None
                else None
            ),
            category_budgets=parse_category_budgets(room.category_budgets_json),
            memberships=[self._to_membership_out(m) for m in memberships],
        )

    def invite_user(
        self, room_id: int, req: RoomInviteRequest, current_user: User
    ) -> RoomMembershipOut:
        sender_mem = require_active_room_member(
            self.db,
            room_id,
            current_user.id,
            detail="Only active room members can invite roommates",
        )
        room = sender_mem.room or self.repo.get_by_id(room_id)
        if room and not room.allow_member_invites and room.created_by_id != current_user.id and sender_mem.role != RoomRole.ADMIN.value:
            raise AuthorizationError("Only room admins can invite members in this room")

        query_str = req.username_or_email.strip()
        target_user = self.user_repo.get_by_identifier(query_str)
        if target_user is None or not target_user.is_active:
            raise NotFoundError(
                f"User '{query_str}' not found. Ask them to register first."
            )

        expires_at = utc_now() + timedelta(days=14)
        existing_mem = self.repo.get_membership(room_id, target_user.id)
        if existing_mem is not None:
            if existing_mem.status == MembershipStatus.ACCEPTED.value:
                raise ConflictError(
                    f"{target_user.full_name} is already an active member of this room."
                )
            if existing_mem.status == MembershipStatus.PENDING.value:
                raise ConflictError(
                    f"An invitation for {target_user.full_name} is already pending approval."
                )
            existing_mem.status = MembershipStatus.PENDING.value
            existing_mem.role = RoomRole.MEMBER.value
            existing_mem.invited_by_id = current_user.id
            existing_mem.created_at = utc_now()
            existing_mem.expires_at = expires_at
            existing_mem.responded_at = None
            self.db.commit()
            self.db.refresh(existing_mem)
            return RoomMembershipOut(
                id=existing_mem.id,
                user_id=target_user.id,
                user=UserOut.model_validate(target_user),
                status=existing_mem.status,
                role=existing_mem.role,
                created_at=existing_mem.created_at,
                responded_at=existing_mem.responded_at,
            )

        new_mem = RoomMembership(
            room_id=room_id,
            user_id=target_user.id,
            status=MembershipStatus.PENDING.value,
            role=RoomRole.MEMBER.value,
            invited_by_id=current_user.id,
            expires_at=expires_at,
        )
        self.repo.create_membership(new_mem)
        self.audit.record(
            action="ROOM_MEMBER_INVITED",
            entity_type="room_membership",
            entity_id=new_mem.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"invited_user_id": target_user.id},
        )
        self.db.commit()
        self.db.refresh(new_mem)

        return RoomMembershipOut(
            id=new_mem.id,
            user_id=target_user.id,
            user=UserOut.model_validate(target_user),
            status=new_mem.status,
            role=new_mem.role,
            created_at=new_mem.created_at,
            responded_at=new_mem.responded_at,
        )

    def delete_room(self, room_id: int, current_user: User) -> None:
        room = require_room_creator(self.db, room_id, current_user.id)
        self.audit.record(
            action="ROOM_DELETED",
            entity_type="room",
            entity_id=room.id,
            actor_user_id=current_user.id,
            room_id=None,
            details={"room_id": room.id, "name": room.name},
        )
        self.db.delete(room)
        self.db.commit()

    def remove_member(self, room_id: int, user_id: int, current_user: User) -> None:
        room = self.repo.get_by_id(room_id)
        if room is None:
            raise NotFoundError("Room not found")

        requester_mem = require_active_room_member(self.db, room_id, current_user.id)

        is_admin = room.created_by_id == current_user.id or requester_mem.role == RoomRole.ADMIN.value
        is_self_leave = user_id == current_user.id
        if not is_admin and not is_self_leave:
            raise AuthorizationError("Only the room creator can remove other members")

        if user_id == room.created_by_id:
            raise ValidationError(
                "Cannot remove the room creator. Creator should delete the room instead."
            )

        target_mem = self.repo.get_membership(room_id, user_id)
        if target_mem is None or target_mem.status != MembershipStatus.ACCEPTED.value:
            raise NotFoundError("Member not found in this room")

        self.audit.record(
            action="ROOM_MEMBER_REMOVED" if not is_self_leave else "ROOM_MEMBER_LEFT",
            entity_type="room_membership",
            entity_id=target_mem.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"target_user_id": user_id},
        )
        self.db.delete(target_mem)
        self.db.commit()

    def update_settings(
        self, room_id: int, payload: RoomSettingsUpdate, current_user: User
    ) -> RoomDetailOut:
        mem = require_active_room_member(self.db, room_id, current_user.id)
        room = self.repo.get_by_id(room_id)
        if room is None:
            raise NotFoundError("Room not found")
        self._require_room_admin(room, mem, current_user.id)

        if payload.name is not None:
            room.name = payload.name.strip()
        if payload.description is not None:
            room.description = payload.description
        if payload.currency is not None:
            room.currency = payload.currency.strip().upper()
        if payload.default_split_mode is not None:
            room.default_split_mode = payload.default_split_mode
        if payload.allow_member_invites is not None:
            room.allow_member_invites = payload.allow_member_invites
        if payload.require_expense_approval is not None:
            room.require_expense_approval = payload.require_expense_approval
        room.updated_at = utc_now()

        self.audit.record(
            action="ROOM_SETTINGS_UPDATED",
            entity_type="room",
            entity_id=room.id,
            actor_user_id=current_user.id,
            room_id=room_id,
        )
        self.db.commit()
        return self.get_room_details(room_id, current_user)

    def update_member_role(
        self, room_id: int, target_user_id: int, role: str, current_user: User
    ) -> RoomMembershipOut:
        mem = require_active_room_member(self.db, room_id, current_user.id)
        room = self.repo.get_by_id(room_id)
        if room is None:
            raise NotFoundError("Room not found")
        self._require_room_admin(room, mem, current_user.id)
        if target_user_id == room.created_by_id and role != RoomRole.ADMIN.value:
            raise ValidationError("Cannot demote the room creator.")

        target_mem = self.repo.get_membership(room_id, target_user_id)
        if target_mem is None or target_mem.status != MembershipStatus.ACCEPTED.value:
            raise NotFoundError("Active member not found")
        target_mem.role = role
        target_mem.updated_at = utc_now()
        self.audit.record(
            action="ROOM_ROLE_UPDATED",
            entity_type="room_membership",
            entity_id=target_mem.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"target_user_id": target_user_id, "role": role},
        )
        self.db.commit()
        self.db.refresh(target_mem)
        return self._to_membership_out(target_mem)

    def transfer_ownership(
        self, room_id: int, new_owner_id: int, current_user: User
    ) -> RoomDetailOut:
        room = require_room_creator(self.db, room_id, current_user.id)
        target_mem = self.repo.get_membership(room_id, new_owner_id)
        if target_mem is None or target_mem.status != MembershipStatus.ACCEPTED.value:
            raise ValidationError("New owner must be an active member of the room")
        room.created_by_id = new_owner_id
        target_mem.role = RoomRole.ADMIN.value
        room.updated_at = utc_now()
        self.audit.record(
            action="ROOM_OWNERSHIP_TRANSFERRED",
            entity_type="room",
            entity_id=room.id,
            actor_user_id=current_user.id,
            room_id=room_id,
            details={"new_owner_id": new_owner_id},
        )
        self.db.commit()
        return self.get_room_details(room_id, current_user)

    def set_archived(
        self, room_id: int, *, archived: bool, current_user: User
    ) -> RoomDetailOut:
        mem = require_active_room_member(self.db, room_id, current_user.id)
        room = self.repo.get_by_id(room_id)
        if room is None:
            raise NotFoundError("Room not found")
        self._require_room_admin(room, mem, current_user.id)
        room.is_archived = archived
        room.archived_at = utc_now() if archived else None
        room.updated_at = utc_now()
        self.audit.record(
            action="ROOM_ARCHIVED" if archived else "ROOM_UNARCHIVED",
            entity_type="room",
            entity_id=room.id,
            actor_user_id=current_user.id,
            room_id=room_id,
        )
        self.db.commit()
        return self.get_room_details(room_id, current_user)

    def request_join_by_code(
        self, payload: RoomJoinByCodeRequest, current_user: User
    ) -> RoomJoinRequestOut:
        room = self.repo.get_by_code(payload.room_code)
        if room is None or room.is_archived:
            raise NotFoundError("Room code not found")
        existing = self.repo.get_membership(room.id, current_user.id)
        if existing and existing.status == MembershipStatus.ACCEPTED.value:
            raise ConflictError("You are already an active member of this room")
        jr = RoomJoinRequest(
            room_id=room.id,
            user_id=current_user.id,
            status=JoinRequestStatus.PENDING.value,
            message=(payload.message or "").strip()[:255] or None,
        )
        self.db.add(jr)
        self.db.commit()
        self.db.refresh(jr)
        return RoomJoinRequestOut(
            id=jr.id,
            room_id=jr.room_id,
            user_id=jr.user_id,
            user=UserOut.model_validate(current_user),
            status=jr.status,
            message=jr.message,
            created_at=jr.created_at,
            reviewed_at=jr.reviewed_at,
        )

    def list_join_requests(self, room_id: int, current_user: User) -> list[RoomJoinRequestOut]:
        mem = require_active_room_member(self.db, room_id, current_user.id)
        room = self.repo.get_by_id(room_id)
        if room is None:
            raise NotFoundError("Room not found")
        self._require_room_admin(room, mem, current_user.id)
        return [
            RoomJoinRequestOut(
                id=jr.id,
                room_id=jr.room_id,
                user_id=jr.user_id,
                user=UserOut.model_validate(jr.user),
                status=jr.status,
                message=jr.message,
                created_at=jr.created_at,
                reviewed_at=jr.reviewed_at,
            )
            for jr in self.repo.list_join_requests(room_id)
        ]

    def respond_join_request(
        self, room_id: int, request_id: int, action: str, current_user: User
    ) -> RoomJoinRequestOut:
        mem = require_active_room_member(self.db, room_id, current_user.id)
        room = self.repo.get_by_id(room_id)
        if room is None:
            raise NotFoundError("Room not found")
        self._require_room_admin(room, mem, current_user.id)

        jr = self.repo.get_join_request(request_id, room_id)
        if jr is None:
            raise NotFoundError("Join request not found")
        if jr.status != JoinRequestStatus.PENDING.value:
            raise ConflictError("Join request already processed")

        act = action.strip().upper()
        if act in {"ACCEPT", "APPROVE"}:
            jr.status = JoinRequestStatus.APPROVED.value
            existing_mem = self.repo.get_membership(room_id, jr.user_id)
            if existing_mem is None:
                self.repo.create_membership(
                    RoomMembership(
                        room_id=room_id,
                        user_id=jr.user_id,
                        status=MembershipStatus.ACCEPTED.value,
                        role=RoomRole.MEMBER.value,
                        invited_by_id=current_user.id,
                        responded_at=utc_now(),
                    )
                )
            else:
                existing_mem.status = MembershipStatus.ACCEPTED.value
                existing_mem.responded_at = utc_now()
        elif act in {"REJECT", "DECLINE"}:
            jr.status = JoinRequestStatus.REJECTED.value
        else:
            raise ValidationError("Action must be APPROVE or REJECT")

        jr.reviewed_by_id = current_user.id
        jr.reviewed_at = utc_now()
        self.db.commit()
        self.db.refresh(jr)
        return RoomJoinRequestOut(
            id=jr.id,
            room_id=jr.room_id,
            user_id=jr.user_id,
            user=UserOut.model_validate(jr.user),
            status=jr.status,
            message=jr.message,
            created_at=jr.created_at,
            reviewed_at=jr.reviewed_at,
        )
