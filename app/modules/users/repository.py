"""Data access repository for User entities."""

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.modules.users.models import User


class UserRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, user_id: int) -> User | None:
        return self.db.query(User).filter(User.id == user_id).first()

    def get_by_email(self, email: str) -> User | None:
        return self.db.query(User).filter(User.email.ilike(email.strip().lower())).first()

    def get_by_identifier(self, identifier: str) -> User | None:
        cleaned = identifier.strip()
        return (
            self.db.query(User)
            .filter(or_(User.email.ilike(cleaned), User.username.ilike(cleaned)))
            .first()
        )

    def get_by_email_or_username(self, email: str, username: str) -> User | None:
        return (
            self.db.query(User)
            .filter(or_(User.email.ilike(email), User.username.ilike(username)))
            .first()
        )

    def get_by_phone(self, normalized_phone: str) -> User | None:
        return (
            self.db.query(User)
            .filter(User.phone_number == normalized_phone, User.is_active.is_(True))
            .first()
        )

    def get_by_reset_token_hash(self, token_hash: str) -> User | None:
        return (
            self.db.query(User)
            .filter(User.reset_password_token_hash == token_hash)
            .first()
        )

    def get_by_verification_token_hash(self, token_hash: str) -> User | None:
        return (
            self.db.query(User)
            .filter(User.email_verification_token_hash == token_hash)
            .first()
        )

    def search_active_users(self, query: str, exclude_user_id: int, limit: int = 10) -> list[User]:
        pattern = f"%{query.strip().lower()}%"
        return (
            self.db.query(User)
            .filter(
                User.id != exclude_user_id,
                User.is_active.is_(True),
                or_(
                    User.username.ilike(pattern),
                    User.email.ilike(pattern),
                    User.full_name.ilike(pattern),
                ),
            )
            .limit(limit)
            .all()
        )

    def create(self, user: User) -> User:
        self.db.add(user)
        self.db.flush()
        return user
