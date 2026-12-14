"""Data access repository for RefreshToken persistence and revocation."""

from datetime import datetime

from sqlalchemy.orm import Session

from app.modules.auth.models import RefreshToken
from app.shared.utils import utc_now


class AuthRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create_refresh_token(self, token: RefreshToken) -> RefreshToken:
        self.db.add(token)
        self.db.flush()
        return token

    def get_refresh_token_by_hash(self, token_hash: str) -> RefreshToken | None:
        return (
            self.db.query(RefreshToken)
            .filter(RefreshToken.token_hash == token_hash)
            .first()
        )

    def mark_rotated_atomically(
        self, token_id: int, replaced_by_id: int, revoked_at: datetime
    ) -> bool:
        updated = (
            self.db.query(RefreshToken)
            .filter(RefreshToken.id == token_id, RefreshToken.revoked_at.is_(None))
            .update(
                {"revoked_at": revoked_at, "replaced_by_id": replaced_by_id},
                synchronize_session=False,
            )
        )
        return updated == 1

    def revoke_family(self, family_id: str) -> int:
        now = utc_now()
        return (
            self.db.query(RefreshToken)
            .filter(
                RefreshToken.family_id == family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .update({"revoked_at": now}, synchronize_session=False)
        )

    def revoke_all_user_tokens(self, user_id: int) -> int:
        now = utc_now()
        return (
            self.db.query(RefreshToken)
            .filter(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .update({"revoked_at": now}, synchronize_session=False)
        )
