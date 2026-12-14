"""Append-only AuditLog service."""

import json
from typing import Any

from sqlalchemy.orm import Session

from app.modules.audit.models import AuditLog


class AuditService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def record(
        self,
        *,
        action: str,
        entity_type: str,
        entity_id: str | int | None = None,
        actor_user_id: int | None = None,
        room_id: int | None = None,
        details: dict[str, Any] | None = None,
        ip_address: str | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            actor_user_id=actor_user_id,
            room_id=room_id,
            action=action[:100],
            entity_type=entity_type[:50],
            entity_id=str(entity_id)[:64] if entity_id is not None else None,
            details_json=json.dumps(details, default=str) if details else None,
            ip_address=(ip_address or "")[:64] or None,
        )
        self.db.add(entry)
        return entry

    def list_room_logs(
        self, room_id: int, *, limit: int = 50, offset: int = 0
    ) -> list[AuditLog]:
        return (
            self.db.query(AuditLog)
            .filter(AuditLog.room_id == room_id)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(min(200, max(1, limit)))
            .all()
        )

    def list_admin_logs(self, *, limit: int = 50, offset: int = 0) -> list[AuditLog]:
        return (
            self.db.query(AuditLog)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .offset(offset)
            .limit(min(200, max(1, limit)))
            .all()
        )
