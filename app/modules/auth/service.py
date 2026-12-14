"""Authentication, session lifecycle, password reset, email verification, and admin auth workflows."""

from datetime import timedelta
import logging
from urllib.parse import quote
import uuid

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.constants import UserRole
from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    RateLimitExceededError,
    ValidationError,
)
from app.core.logging import mask_email, mask_identifier
from app.core.security import (
    brute_force_protector,
    create_access_token,
    create_email_verification_token,
    create_password_reset_token,
    create_refresh_token,
    get_email_verification_token_hash,
    get_password_hash,
    get_password_reset_token_hash,
    get_refresh_token_hash,
    needs_password_rehash,
    verify_password,
)
from app.modules.auth.models import RefreshToken
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import (
    AdminResetPasswordRequest,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    Token,
    UserCreate,
    UserLogin,
)
from app.modules.users.models import User
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import UserOut
from app.services.email import send_password_reset_email, send_verification_email
from app.shared.utils import ensure_utc, utc_now

logger = logging.getLogger(__name__)


class AuthService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.user_repo = UserRepository(db)
        self.auth_repo = AuthRepository(db)

    def _issue_session_tokens(
        self,
        user: User,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
        family_id: str | None = None,
    ) -> tuple[str, str, RefreshToken]:
        access_token = create_access_token(
            subject=user.id,
            token_version=int(user.token_version or 0),
            role=user.role,
        )
        raw_refresh = create_refresh_token()
        refresh_row = RefreshToken(
            user_id=user.id,
            token_hash=get_refresh_token_hash(raw_refresh),
            family_id=family_id or uuid.uuid4().hex,
            expires_at=utc_now() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            user_agent=(user_agent or "")[:255] or None,
            ip_address=(ip_address or "")[:64] or None,
        )
        self.auth_repo.create_refresh_token(refresh_row)
        return access_token, raw_refresh, refresh_row

    def register(
        self,
        user_in: UserCreate,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> Token:
        existing = self.user_repo.get_by_email_or_username(
            user_in.email, user_in.username
        )
        if existing is not None:
            raise ConflictError("A user with this email or username already exists.")

        role = (
            UserRole.ADMIN.value
            if user_in.email in settings.admin_emails_list
            else UserRole.USER.value
        )
        db_user = User(
            email=user_in.email,
            username=user_in.username,
            full_name=user_in.full_name,
            hashed_password=get_password_hash(user_in.password),
            role=role,
            is_active=True,
            email_verified=False,
            token_version=0,
        )
        self.user_repo.create(db_user)
        access_token, raw_refresh, _ = self._issue_session_tokens(
            db_user, user_agent=user_agent, ip_address=ip_address
        )
        self.db.commit()
        self.db.refresh(db_user)

        return Token(
            access_token=access_token,
            refresh_token=raw_refresh,
            token_type="bearer",
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=UserOut.model_validate(db_user),
        )

    def login(
        self,
        login_data: UserLogin,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> Token:
        identifier = login_data.username_or_email.strip()
        bf_key = f"{identifier.lower()}:{ip_address or 'unknown'}"
        locked, retry_after = brute_force_protector.is_locked(bf_key)
        if locked:
            raise RateLimitExceededError(
                "Too many failed login attempts. Please try again later.",
                retry_after=retry_after,
            )

        user = self.user_repo.get_by_identifier(identifier)
        if not user or not verify_password(login_data.password, user.hashed_password):
            now_locked, lock_secs = brute_force_protector.record_failure(bf_key)
            logger.warning("Failed login attempt for identifier=%s", mask_identifier(identifier))
            if now_locked:
                raise RateLimitExceededError(
                    "Too many failed login attempts. Account temporarily locked.",
                    retry_after=lock_secs,
                )
            raise AuthenticationError("Invalid email/username or password")

        if not user.is_active:
            raise AuthenticationError("User account is deactivated")

        brute_force_protector.record_success(bf_key)

        # Transparently upgrade legacy bcrypt hashes to Argon2id on successful login
        if needs_password_rehash(user.hashed_password):
            user.hashed_password = get_password_hash(login_data.password)
            user.updated_at = utc_now()

        access_token, raw_refresh, _ = self._issue_session_tokens(
            user, user_agent=user_agent, ip_address=ip_address
        )
        self.db.commit()
        self.db.refresh(user)

        return Token(
            access_token=access_token,
            refresh_token=raw_refresh,
            token_type="bearer",
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=UserOut.model_validate(user),
        )

    def refresh_session(
        self,
        raw_refresh_token: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> Token:
        token_hash = get_refresh_token_hash(raw_refresh_token.strip())
        stored = self.auth_repo.get_refresh_token_by_hash(token_hash)
        if stored is None:
            raise AuthenticationError("Invalid refresh token")

        now = utc_now()
        expires_at = ensure_utc(stored.expires_at)

        # Reuse detection: if an already-revoked token is replayed, revoke entire family
        if stored.revoked_at is not None:
            self.auth_repo.revoke_family(stored.family_id)
            self.db.commit()
            logger.warning("Refresh token reuse detected for user_id=%s", stored.user_id)
            raise AuthenticationError("Refresh token has been revoked")

        if expires_at is None or expires_at <= now:
            stored.revoked_at = now
            self.db.commit()
            raise AuthenticationError("Refresh token has expired")

        user = self.user_repo.get_by_id(stored.user_id)
        if user is None or not user.is_active:
            self.auth_repo.revoke_family(stored.family_id)
            self.db.commit()
            raise AuthenticationError("User account is inactive or missing")

        # Rotate refresh token atomically
        access_token, new_raw_refresh, new_row = self._issue_session_tokens(
            user,
            user_agent=user_agent,
            ip_address=ip_address,
            family_id=stored.family_id,
        )
        self.db.flush()
        rotated = self.auth_repo.mark_rotated_atomically(stored.id, new_row.id, now)
        if not rotated:
            self.db.rollback()
            self.auth_repo.revoke_family(stored.family_id)
            self.db.commit()
            raise AuthenticationError("Refresh token has already been rotated or revoked")
        self.db.commit()

        return Token(
            access_token=access_token,
            refresh_token=new_raw_refresh,
            token_type="bearer",
            expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=UserOut.model_validate(user),
        )

    def logout(self, current_user: User, refresh_token: str | None = None) -> None:
        if refresh_token:
            token_hash = get_refresh_token_hash(refresh_token.strip())
            stored = self.auth_repo.get_refresh_token_by_hash(token_hash)
            if stored is not None and stored.user_id == current_user.id and stored.revoked_at is None:
                stored.revoked_at = utc_now()
        else:
            # Without a specific refresh token, invalidate current session version
            current_user.token_version = int(current_user.token_version or 0) + 1
            self.auth_repo.revoke_all_user_tokens(current_user.id)
        self.db.commit()

    def logout_all(self, current_user: User) -> None:
        current_user.token_version = int(current_user.token_version or 0) + 1
        current_user.updated_at = utc_now()
        self.auth_repo.revoke_all_user_tokens(current_user.id)
        self.db.commit()

    def change_password(self, current_user: User, payload: ChangePasswordRequest) -> None:
        if not verify_password(payload.current_password, current_user.hashed_password):
            raise AuthenticationError("Current password is incorrect")
        if payload.current_password == payload.new_password:
            raise ValidationError("New password must differ from current password")

        current_user.hashed_password = get_password_hash(payload.new_password)
        current_user.token_version = int(current_user.token_version or 0) + 1
        current_user.updated_at = utc_now()
        self.auth_repo.revoke_all_user_tokens(current_user.id)
        self.db.commit()

    def request_password_reset(self, reset_request: ForgotPasswordRequest) -> None:
        req_email = str(reset_request.email).strip().lower()
        user = self.user_repo.get_by_email(req_email)
        if not user or not user.is_active:
            return

        token = create_password_reset_token()
        token_hash = get_password_reset_token_hash(token)
        expires_at = utc_now() + timedelta(minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES)
        reset_url = f"{settings.PASSWORD_RESET_WEB_URL}?token={quote(token, safe='')}"

        user.reset_password_token_hash = token_hash
        user.reset_password_expires_at = expires_at
        user.updated_at = utc_now()
        self.db.commit()

        if not send_password_reset_email(user.email, reset_url):
            logger.error("Failed to deliver password reset email to %s", mask_email(user.email))

    def reset_password(self, reset_data: ResetPasswordRequest) -> None:
        token_hash = get_password_reset_token_hash(reset_data.token)
        user = self.user_repo.get_by_reset_token_hash(token_hash)

        now = utc_now()
        expires_at = ensure_utc(user.reset_password_expires_at) if user else None
        if not user or not user.is_active or not expires_at or expires_at < now:
            raise ValidationError("Invalid or expired reset token.")

        user.hashed_password = get_password_hash(reset_data.new_password)
        user.reset_password_token_hash = None
        user.reset_password_expires_at = None
        user.token_version = int(user.token_version or 0) + 1
        user.updated_at = utc_now()
        self.auth_repo.revoke_all_user_tokens(user.id)
        self.db.commit()

    def admin_reset_password(self, admin_user: User, payload: AdminResetPasswordRequest) -> User:
        target = self.user_repo.get_by_identifier(payload.username_or_email)
        if target is None:
            raise NotFoundError("Target user not found.")

        target.hashed_password = get_password_hash(payload.new_password)
        target.reset_password_token_hash = None
        target.reset_password_expires_at = None
        target.token_version = int(target.token_version or 0) + 1
        target.updated_at = utc_now()
        self.auth_repo.revoke_all_user_tokens(target.id)
        self.db.commit()
        logger.info(
            "Admin user_id=%s reset password for target user_id=%s",
            admin_user.id,
            target.id,
        )
        return target

    def request_email_verification(self, current_user: User) -> None:
        if current_user.email_verified:
            return
        token = create_email_verification_token()
        current_user.email_verification_token_hash = get_email_verification_token_hash(token)
        current_user.email_verification_expires_at = utc_now() + timedelta(
            hours=settings.EMAIL_VERIFICATION_TOKEN_EXPIRE_HOURS
        )
        current_user.updated_at = utc_now()
        self.db.commit()

        base_url = settings.EMAIL_VERIFICATION_WEB_URL or (
            settings.PASSWORD_RESET_WEB_URL.rsplit("/", 1)[0] + "/verify-email"
        )
        verify_url = f"{base_url}?token={quote(token, safe='')}"
        send_verification_email(current_user.email, verify_url)

    def verify_email(self, token: str) -> UserOut:
        token_hash = get_email_verification_token_hash(token)
        user = self.user_repo.get_by_verification_token_hash(token_hash)
        now = utc_now()
        expires_at = ensure_utc(user.email_verification_expires_at) if user else None
        if not user or not user.is_active or not expires_at or expires_at < now:
            raise ValidationError("Invalid or expired verification token.")

        user.email_verified = True
        user.email_verified_at = now
        user.email_verification_token_hash = None
        user.email_verification_expires_at = None
        user.updated_at = now
        self.db.commit()
        self.db.refresh(user)
        return UserOut.model_validate(user)
