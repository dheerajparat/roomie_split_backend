"""Notifications HTTP router."""

from typing import List

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.auth.schemas import MessageResponse
from app.modules.notifications.schemas import (
    DeviceTokenOut,
    DeviceTokenRegister,
    InAppNotificationOut,
    NotificationPreferenceOut,
    NotificationPreferenceUpdate,
    NotificationsFeedOut,
    SettlementNotificationOut,
)
from app.modules.notifications.service import NotificationService
from app.modules.users.models import User
from app.shared.permissions import get_current_user

router = APIRouter(tags=["notifications"])


@router.get("/rooms/settlements/pending", response_model=List[SettlementNotificationOut])
def list_pending_settlement_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).list_pending_settlements(current_user)


@router.get("/rooms/settlements/denied", response_model=List[SettlementNotificationOut])
def list_denied_settlement_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).list_denied_settlements(current_user)


@router.get("/notifications", response_model=NotificationsFeedOut)
def get_notifications_feed(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).get_notifications_feed(current_user)


@router.get("/notifications/inbox", response_model=List[InAppNotificationOut])
def list_in_app_notifications(
    unread_only: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).list_in_app(current_user, unread_only=unread_only)


@router.post("/notifications/{notification_id}/read", response_model=InAppNotificationOut)
def mark_notification_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).mark_read(notification_id, current_user)


@router.post("/notifications/read-all", response_model=MessageResponse)
def mark_all_notifications_read(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    count = NotificationService(db).mark_all_read(current_user)
    return MessageResponse(message=f"Marked {count} notification(s) as read.")


@router.get("/notifications/preferences", response_model=NotificationPreferenceOut)
def get_notification_preferences(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).get_preferences(current_user)


@router.put("/notifications/preferences", response_model=NotificationPreferenceOut)
def update_notification_preferences(
    payload: NotificationPreferenceUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).update_preferences(payload, current_user)


@router.post("/notifications/device-tokens", response_model=DeviceTokenOut, status_code=status.HTTP_201_CREATED)
def register_device_token(
    payload: DeviceTokenRegister,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return NotificationService(db).register_device_token(payload, current_user)


@router.delete("/notifications/device-tokens", response_model=MessageResponse)
def unregister_device_token(
    token: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    NotificationService(db).unregister_device_token(token, current_user)
    return MessageResponse(message="Device token unregistered.")
