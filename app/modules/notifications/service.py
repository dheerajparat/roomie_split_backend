"""Business logic for notifications, preferences, device tokens, and async FCM dispatch."""

import json
import logging

from sqlalchemy.orm import Session

from app.core.constants import SettlementStatus
from app.core.exceptions import NotFoundError
from app.modules.notifications.models import DeviceToken, Notification
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.schemas import (
    DeviceTokenOut,
    DeviceTokenRegister,
    InAppNotificationOut,
    NotificationPreferenceOut,
    NotificationPreferenceUpdate,
    NotificationsFeedOut,
    SettlementNotificationOut,
)
from app.modules.rooms.service import RoomService
from app.modules.settlements.models import Settlement
from app.modules.users.models import User
from app.modules.users.schemas import UserOut
from app.shared.utils import utc_now

logger = logging.getLogger(__name__)


class NotificationService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = NotificationRepository(db)

    @staticmethod
    def to_notification_out(s: Settlement) -> SettlementNotificationOut:
        return SettlementNotificationOut(
            settlement_id=s.id,
            room_id=s.room_id,
            room_name=s.room.name,
            payer=UserOut.model_validate(s.payer),
            receiver=UserOut.model_validate(s.receiver) if s.receiver else None,
            amount=float(s.amount),
            settled_at=s.settled_at,
            notes=s.notes,
            status=s.status
            or (
                SettlementStatus.APPROVED.value
                if s.is_verified
                else SettlementStatus.PENDING.value
            ),
            payment_mode=s.payment_mode,
            denied_reason=s.denied_reason,
        )

    def create_in_app_notification(
        self,
        *,
        user_id: int,
        category: str,
        title: str,
        body: str,
        room_id: int | None = None,
        payload: dict | None = None,
    ) -> Notification:
        notif = Notification(
            user_id=user_id,
            room_id=room_id,
            category=category,
            title=title[:200],
            body=body,
            payload_json=json.dumps(payload) if payload else None,
        )
        self.db.add(notif)
        self.db.flush()
        return notif

    def dispatch_fcm_push_safe(self, user_id: int, title: str, body: str) -> int:
        """Best-effort push dispatch stub (safe no-op when FCM credentials are not configured)."""
        pref = self.repo.get_or_create_preferences(user_id)
        if not pref.push_enabled:
            return 0
        tokens = self.repo.list_active_device_tokens(user_id)
        if not tokens:
            return 0
        logger.debug("Prepared FCM notification for user_id=%s (%d device(s)): %s", user_id, len(tokens), title)
        return len(tokens)

    def list_pending_settlements(
        self, current_user: User
    ) -> list[SettlementNotificationOut]:
        settlements = self.repo.get_pending_settlements_for_receiver(current_user.id)
        return [self.to_notification_out(s) for s in settlements]

    def list_denied_settlements(
        self, current_user: User
    ) -> list[SettlementNotificationOut]:
        settlements = self.repo.get_denied_settlements_for_payer(current_user.id)
        return [self.to_notification_out(s) for s in settlements]

    def list_in_app(
        self, current_user: User, *, unread_only: bool = False
    ) -> list[InAppNotificationOut]:
        rows = self.repo.list_user_notifications(current_user.id, unread_only=unread_only)
        return [InAppNotificationOut.model_validate(r) for r in rows]

    def mark_read(self, notification_id: int, current_user: User) -> InAppNotificationOut:
        notif = self.repo.get_notification(notification_id, current_user.id)
        if notif is None:
            raise NotFoundError("Notification not found")
        if not notif.is_read:
            notif.is_read = True
            notif.read_at = utc_now()
            self.db.commit()
            self.db.refresh(notif)
        return InAppNotificationOut.model_validate(notif)

    def mark_all_read(self, current_user: User) -> int:
        count = self.repo.mark_all_read(current_user.id)
        self.db.commit()
        return count

    def get_preferences(self, current_user: User) -> NotificationPreferenceOut:
        pref = self.repo.get_or_create_preferences(current_user.id)
        self.db.commit()
        return NotificationPreferenceOut.model_validate(pref)

    def update_preferences(
        self, payload: NotificationPreferenceUpdate, current_user: User
    ) -> NotificationPreferenceOut:
        pref = self.repo.get_or_create_preferences(current_user.id)
        for field in (
            "expense_alerts",
            "settlement_alerts",
            "budget_alerts",
            "invite_alerts",
            "push_enabled",
        ):
            val = getattr(payload, field)
            if val is not None:
                setattr(pref, field, val)
        pref.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(pref)
        return NotificationPreferenceOut.model_validate(pref)

    def register_device_token(
        self, payload: DeviceTokenRegister, current_user: User
    ) -> DeviceTokenOut:
        existing = self.repo.get_device_token(payload.token)
        if existing is not None:
            existing.user_id = current_user.id
            existing.platform = payload.platform
            existing.is_active = True
            existing.updated_at = utc_now()
            self.db.commit()
            self.db.refresh(existing)
            return DeviceTokenOut.model_validate(existing)
        dt = DeviceToken(
            user_id=current_user.id,
            token=payload.token,
            platform=payload.platform,
            is_active=True,
        )
        self.db.add(dt)
        self.db.commit()
        self.db.refresh(dt)
        return DeviceTokenOut.model_validate(dt)

    def unregister_device_token(self, token: str, current_user: User) -> None:
        existing = self.repo.get_device_token(token)
        if existing is not None and existing.user_id == current_user.id:
            existing.is_active = False
            existing.updated_at = utc_now()
            self.db.commit()

    def get_notifications_feed(self, current_user: User) -> NotificationsFeedOut:
        invites = RoomService(self.db).get_pending_invitations(current_user)
        pending = self.list_pending_settlements(current_user)
        denied = self.list_denied_settlements(current_user)
        in_app = self.list_in_app(current_user)
        unread_in_app = sum(1 for n in in_app if not n.is_read)
        return NotificationsFeedOut(
            pending_invitations=invites,
            pending_settlements=pending,
            denied_settlements=denied,
            in_app_notifications=in_app,
            total_unread=len(invites) + len(pending) + len(denied) + unread_in_app,
        )
