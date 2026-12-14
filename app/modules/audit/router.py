"""Audit log HTTP router (room activity logs & admin system logs)."""

from typing import List

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.audit.schemas import AuditLogOut
from app.modules.audit.service import AuditService
from app.modules.users.models import User
from app.shared.permissions import get_current_user, require_active_room_member, require_admin

router = APIRouter(tags=["audit"])


@router.get("/rooms/{room_id}/activity", response_model=List[AuditLogOut])
def get_room_activity_logs(
    room_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_active_room_member(db, room_id, current_user.id)
    return AuditService(db).list_room_logs(room_id, limit=limit, offset=offset)


@router.get("/admin/audit-logs", response_model=List[AuditLogOut])
def get_admin_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    return AuditService(db).list_admin_logs(limit=limit, offset=offset)
