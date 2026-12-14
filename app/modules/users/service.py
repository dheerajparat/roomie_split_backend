"""Business logic for user profile, UPI management, search, and account lifecycle."""

from sqlalchemy.orm import Session

from app.core.exceptions import AuthenticationError, AuthorizationError, NotFoundError, ValidationError
from app.core.security import verify_password
from app.modules.auth.repository import AuthRepository
from app.modules.users.models import User
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import (
    UpiLookupResponse,
    UpiProfileUpdate,
    UpiVerifyResponse,
    UserOut,
    UserProfileUpdate,
)
from app.services.upi import normalize_phone_number, validate_upi_id
from app.shared.permissions import users_share_active_room
from app.shared.utils import utc_now


class UserService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = UserRepository(db)
        self.auth_repo = AuthRepository(db)

    def search_users(self, query: str, current_user: User) -> list[UserOut]:
        cleaned = query.strip()
        if len(cleaned) < 2:
            return []
        users = self.repo.search_active_users(cleaned, exclude_user_id=current_user.id, limit=10)
        results: list[UserOut] = []
        for u in users:
            out = UserOut.model_validate(u)
            if not users_share_active_room(self.db, current_user.id, u.id):
                out = out.model_copy(
                    update={"upi_id": None, "phone_number": None, "upi_verified": False}
                )
            results.append(out)
        return results

    def update_profile(self, current_user: User, payload: UserProfileUpdate) -> UserOut:
        if payload.full_name is not None:
            current_user.full_name = payload.full_name
        current_user.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(current_user)
        return UserOut.model_validate(current_user)

    def update_upi_profile(self, current_user: User, payload: UpiProfileUpdate) -> UserOut:
        if payload.upi_id is not None:
            cleaned_upi = payload.upi_id.strip().lower()
            if cleaned_upi == "":
                current_user.upi_id = None
                current_user.upi_verified = False
            else:
                check = validate_upi_id(cleaned_upi)
                if not check.valid:
                    raise ValidationError(check.message)
                current_user.upi_id = check.normalized
                current_user.upi_verified = check.verified

        if payload.phone_number is not None:
            raw_phone = payload.phone_number.strip()
            if raw_phone == "":
                current_user.phone_number = None
            else:
                normalized_phone = normalize_phone_number(raw_phone)
                if not normalized_phone:
                    raise ValidationError("Please enter a valid 10-digit mobile number.")
                current_user.phone_number = normalized_phone

        current_user.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(current_user)
        return UserOut.model_validate(current_user)

    @staticmethod
    def verify_upi(upi_id: str) -> UpiVerifyResponse:
        check = validate_upi_id(upi_id)
        return UpiVerifyResponse(
            valid=check.valid,
            verified=check.verified,
            upi_id=check.normalized,
            psp_name=check.psp_name,
            message=check.message,
        )

    def lookup_upi(
        self,
        *,
        current_user: User,
        phone: str | None = None,
        user_id: int | None = None,
    ) -> UpiLookupResponse:
        target: User | None = None
        if user_id is not None:
            target = self.repo.get_by_id(user_id)
            if target is not None and not target.is_active:
                target = None
        elif phone:
            norm = normalize_phone_number(phone)
            if not norm:
                return UpiLookupResponse(
                    found=False,
                    message="Enter a valid 10-digit phone number to look up saved UPI ID.",
                )
            target = self.repo.get_by_phone(norm)

        if target is None:
            return UpiLookupResponse(
                found=False,
                message=(
                    "No saved UPI ID found for this user. Enter their UPI ID manually (or ask them to save it in Settings)."
                ),
            )

        if not users_share_active_room(self.db, current_user.id, target.id):
            raise AuthorizationError("You can only look up UPI details for active roommates.")

        if target.upi_id:
            check = validate_upi_id(target.upi_id)
            return UpiLookupResponse(
                found=True,
                upi_id=target.upi_id,
                upi_verified=bool(target.upi_verified or check.verified),
                full_name=target.full_name,
                psp_name=check.psp_name,
                message=f"Found saved UPI ID for {target.full_name}.",
            )

        return UpiLookupResponse(
            found=False,
            full_name=target.full_name,
            message=(
                "No saved UPI ID found for this user. Enter their UPI ID manually (or ask them to save it in Settings)."
            ),
        )

    def deactivate_account(self, user: User) -> UserOut:
        user.is_active = False
        user.token_version = int(user.token_version or 0) + 1
        user.updated_at = utc_now()
        self.auth_repo.revoke_all_user_tokens(user.id)
        self.db.commit()
        self.db.refresh(user)
        return UserOut.model_validate(user)

    def set_user_active_status(self, target_user_id: int, *, active: bool) -> UserOut:
        target = self.repo.get_by_id(target_user_id)
        if target is None:
            raise NotFoundError("User not found")
        target.is_active = active
        if not active:
            target.token_version = int(target.token_version or 0) + 1
            self.auth_repo.revoke_all_user_tokens(target.id)
        target.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(target)
        return UserOut.model_validate(target)

    def delete_own_account(self, current_user: User, password: str) -> None:
        if not verify_password(password, current_user.hashed_password):
            raise AuthenticationError("Invalid password")
        # Anonymize PII & deactivate so historical room balances/splits remain consistent
        suffix = f"deleted_{current_user.id}"
        current_user.is_active = False
        current_user.token_version = int(current_user.token_version or 0) + 1
        current_user.email = f"{suffix}@deleted.local"
        current_user.username = suffix
        current_user.full_name = "Deleted User"
        current_user.upi_id = None
        current_user.phone_number = None
        current_user.upi_verified = False
        current_user.reset_password_token_hash = None
        current_user.reset_password_expires_at = None
        current_user.email_verification_token_hash = None
        current_user.email_verification_expires_at = None
        current_user.updated_at = utc_now()
        self.auth_repo.revoke_all_user_tokens(current_user.id)
        self.db.commit()
