"""Data access repository for notifications, preferences, and device tokens."""

from sqlalchemy.orm import Session, joinedload

from app.core.constants import SettlementStatus
from app.modules.notifications.models import (
    DeviceToken,
    Notification,
    NotificationPreference,
)
from app.modules.settlements.models import Settlement
from app.shared.utils import utc_now


class NotificationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_pending_settlements_for_receiver(self, user_id: int) -> list[Settlement]:
        return (
            self.db.query(Settlement)
            .options(
                joinedload(Settlement.room),
                joinedload(Settlement.payer),
                joinedload(Settlement.receiver),
            )
            .filter(
                Settlement.receiver_id == user_id,
                Settlement.is_verified.is_(False),
                Settlement.status == SettlementStatus.PENDING.value,
            )
            .order_by(Settlement.settled_at.desc())
            .all()
        )

    def get_denied_settlements_for_payer(
        self, user_id: int, *, limit: int = 20
    ) -> list[Settlement]:
        return (
            self.db.query(Settlement)
            .options(
                joinedload(Settlement.room),
                joinedload(Settlement.payer),
                joinedload(Settlement.receiver),
            )
            .filter(
                Settlement.payer_id == user_id,
                Settlement.status == SettlementStatus.DENIED.value,
            )
            .order_by(Settlement.settled_at.desc())
            .limit(limit)
            .all()
        )

    def list_user_notifications(
        self, user_id: int, *, unread_only: bool = False, limit: int = 50
    ) -> list[Notification]:
        q = self.db.query(Notification).filter(Notification.user_id == user_id)
        if unread_only:
            q = q.filter(Notification.is_read.is_(False))
        return q.order_by(Notification.created_at.desc()).limit(limit).all()

    def get_notification(self, notification_id: int, user_id: int) -> Notification | None:
        return (
            self.db.query(Notification)
            .filter(Notification.id == notification_id, Notification.user_id == user_id)
            .first()
        )

    def mark_all_read(self, user_id: int) -> int:
        now = utc_now()
        return (
            self.db.query(Notification)
            .filter(Notification.user_id == user_id, Notification.is_read.is_(False))
            .update({"is_read": True, "read_at": now}, synchronize_session=False)
        )

    def get_or_create_preferences(self, user_id: int) -> NotificationPreference:
        pref = (
            self.db.query(NotificationPreference)
            .filter(NotificationPreference.user_id == user_id)
            .first()
        )
        if pref is None:
            pref = NotificationPreference(user_id=user_id)
            self.db.add(pref)
            self.db.flush()
        return pref

    def get_device_token(self, token: str) -> DeviceToken | None:
        return self.db.query(DeviceToken).filter(DeviceToken.token == token).first()

    def list_active_device_tokens(self, user_id: int) -> list[DeviceToken]:
        return (
            self.db.query(DeviceToken)
            .filter(DeviceToken.user_id == user_id, DeviceToken.is_active.is_(True))
            .all()
        )
