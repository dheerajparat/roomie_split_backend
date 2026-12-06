from datetime import datetime, timedelta, timezone
from html import escape
import logging
import secrets
from typing import List
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from sqlalchemy import or_
from app.core.config import settings

logger = logging.getLogger(__name__)
from app.db.session import get_db
from app.models.user import User
from app.schemas.user import (
    DirectResetPasswordRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    MessageResponse,
    ResetPasswordRequest,
    UpiLookupResponse,
    UpiProfileUpdate,
    UpiVerifyRequest,
    UpiVerifyResponse,
    UserCreate,
    UserLogin,
    UserOut,
    Token,
)
from app.services.upi import normalize_phone_number, validate_upi_id
from app.core.security import (
    create_access_token,
    create_password_reset_token,
    get_password_hash,
    get_password_reset_token_hash,
    verify_password,
)
from app.routers.deps import get_current_user
from app.services.email import is_email_configured, send_password_reset_email

router = APIRouter(prefix="/auth", tags=["auth"])

RESET_REQUEST_MESSAGE = "If this email exists, a password reset link has been sent."

@router.post("/register", response_model=Token, status_code=status.HTTP_201_CREATED)
def register(user_in: UserCreate, db: Session = Depends(get_db)):
    normalized_email = str(user_in.email).strip().lower()
    normalized_username = user_in.username.strip()
    normalized_name = user_in.full_name.strip()

    if not normalized_username or not normalized_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Username and full name cannot be empty.",
        )

    # Check if user already exists (case-insensitive)
    existing = db.query(User).filter(
        or_(
            User.email.ilike(normalized_email),
            User.username.ilike(normalized_username),
        )
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user with this email or username already exists.",
        )

    db_user = User(
        email=normalized_email,
        username=normalized_username,
        full_name=normalized_name,
        hashed_password=get_password_hash(user_in.password),
    )
    db.add(db_user)
    db.commit()
    db.refresh(db_user)

    access_token = create_access_token(subject=db_user.id)
    return Token(
        access_token=access_token,
        token_type="bearer",
        user=UserOut.model_validate(db_user),
    )

@router.post("/login", response_model=Token)
def login(login_data: UserLogin, db: Session = Depends(get_db)):
    identifier = login_data.username_or_email.strip()
    user = db.query(User).filter(
        or_(
            User.email.ilike(identifier),
            User.username.ilike(identifier),
        )
    ).first()
    if not user or not verify_password(login_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email/username or password",
        )

    access_token = create_access_token(subject=user.id)
    return Token(
        access_token=access_token,
        token_type="bearer",
        user=UserOut.model_validate(user),
    )

@router.post("/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(
    reset_request: ForgotPasswordRequest,
    db: Session = Depends(get_db),
):
    req_email = str(reset_request.email).strip().lower()

    user = db.query(User).filter(
        User.email.ilike(req_email)
    ).first()

    # Don't reveal whether the email exists
    if not user:
        return ForgotPasswordResponse(
            message="If this email exists, a password reset link has been sent."
        )

    # Generate random reset token
    token = create_password_reset_token()

    # Store only the hash in database
    token_hash = get_password_reset_token_hash(token)

    # Token valid for 10 minutes
    expires_at = datetime.now(timezone.utc) + timedelta(
        minutes=settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES
    )

    # URL that will be sent through email
    reset_url = (
        f"{settings.PASSWORD_RESET_WEB_URL}"
        f"?token={quote(token, safe='')}"
    )

    # Save reset information
    user.reset_password_token_hash = token_hash
    user.reset_password_expires_at = expires_at

    db.add(user)
    db.commit()

    # Send email
    if not send_password_reset_email(user.email, reset_url):
        logger.error(
            "Failed to send password reset email to %s",
            user.email,
        )

    return ForgotPasswordResponse(
        message="If this email exists, a password reset link has been sent."
    )

@router.post("/direct-reset-password", response_model=MessageResponse)
def direct_reset_password(
    reset_data: DirectResetPasswordRequest,
    db: Session = Depends(get_db),
):
    if not settings.DIRECT_RESET_PASSWORD:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Direct password reset is not configured on this server.",
        )
    if not secrets.compare_digest(
        reset_data.master_password, settings.DIRECT_RESET_PASSWORD
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid master password.",
        )
    identifier = reset_data.username_or_email.strip().lower()
    user = db.query(User).filter(
        or_(
            User.email.ilike(identifier),
            User.username.ilike(identifier),
        )
    ).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found with this username or email.",
        )

    user.hashed_password = get_password_hash(reset_data.new_password)
    user.reset_password_token_hash = None
    user.reset_password_expires_at = None
    db.add(user)
    db.commit()

    print(f"\n🔑 [DIRECT RESET] Password updated for {user.username} ({user.email})\n", flush=True)

    return MessageResponse(
        message=f"Password for '{user.username}' reset successfully! You can now log in."
    )

@router.post("/reset-password", response_model=MessageResponse)
def reset_password(
    reset_data: ResetPasswordRequest,
    db: Session = Depends(get_db),
):
    token_hash = get_password_reset_token_hash(reset_data.token)
    user = (
        db.query(User)
        .filter(User.reset_password_token_hash == token_hash)
        .first()
    )

    now = datetime.now(timezone.utc)
    expires_at = user.reset_password_expires_at if user else None
    if expires_at is not None:
        expires_at = (
            expires_at.replace(tzinfo=timezone.utc)
            if expires_at.tzinfo is None
            else expires_at.astimezone(timezone.utc)
        )
    if not user or not expires_at or expires_at < now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token.",
        )

    user.hashed_password = get_password_hash(reset_data.new_password)
    user.reset_password_token_hash = None
    user.reset_password_expires_at = None
    db.add(user)
    db.commit()

    return MessageResponse(message="Password reset successfully.")

@router.get("/me", response_model=UserOut)
def read_current_user(current_user: User = Depends(get_current_user)):
    return UserOut.model_validate(current_user)

@router.get("/users/search", response_model=List[UserOut])
def search_users(
    q: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if len(q.strip()) < 2:
        return []
    query = f"%{q.strip().lower()}%"
    users = (
        db.query(User)
        .filter(
            User.id != current_user.id,
            or_(
                User.username.ilike(query),
                User.email.ilike(query),
                User.full_name.ilike(query),
            ),
        )
        .limit(10)
        .all()
    )
    return [UserOut.model_validate(u) for u in users]
@router.get("/forgetpassword", response_class=HTMLResponse)
def forget_password_page(token: str = ""):
    if not token.strip():
        return HTMLResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content="""
<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Invalid Reset Link - RoomieSplit</title></head>
<body style="font-family:Arial,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;background:#f5f7fb;margin:0">
  <div style="background:#fff;padding:30px;border-radius:16px;max-width:420px;width:92%;box-shadow:0 10px 35px rgba(0,0,0,0.1)">
    <h2 style="margin-top:0;color:#dc2626">Invalid Reset Link</h2>
    <p style="color:#555">This password reset link is missing a token. Please request a new password reset link from the RoomieSplit app.</p>
  </div>
</body>
</html>
""",
        )
    safe_token = escape(token, quote=True)

    return HTMLResponse(
        content=f"""
<!DOCTYPE html>
<html lang="en">

<head>
    <meta charset="UTF-8">

    <meta
        name="viewport"
        content="width=device-width, initial-scale=1.0"
    >

    <title>Reset Password - RoomieSplit</title>

    <style>
        * {{
            box-sizing: border-box;
        }}

        body {{
            margin: 0;
            min-height: 100vh;

            display: flex;
            align-items: center;
            justify-content: center;

            font-family: Arial, sans-serif;

            background: #f5f7fb;
        }}

        .card {{
            width: min(420px, 92%);

            padding: 30px;

            background: white;

            border-radius: 16px;

            box-shadow:
                0 10px 35px rgba(0, 0, 0, 0.10);
        }}

        h2 {{
            margin-top: 0;
            margin-bottom: 8px;
        }}

        .subtitle {{
            color: #666;
            font-size: 14px;
            margin-bottom: 24px;
        }}

        label {{
            display: block;

            margin-top: 16px;
            margin-bottom: 7px;

            font-weight: 600;
        }}

        input {{
            width: 100%;

            padding: 13px;

            border: 1px solid #d1d5db;
            border-radius: 9px;

            font-size: 16px;

            outline: none;
        }}

        input:focus {{
            border-color: #2563eb;
        }}

        button {{
            width: 100%;

            margin-top: 22px;

            padding: 13px;

            border: none;
            border-radius: 9px;

            background: #2563eb;
            color: white;

            font-size: 16px;
            font-weight: 600;

            cursor: pointer;
        }}

        button:disabled {{
            opacity: 0.6;
            cursor: not-allowed;
        }}

        #message {{
            margin-top: 16px;
            font-size: 14px;
        }}

        .success {{
            color: #15803d;
        }}

        .error {{
            color: #dc2626;
        }}
    </style>
</head>

<body>

<div class="card">

    <h2>Reset Password</h2>

    <div class="subtitle">
        Create a new password for your RoomieSplit account.
        This link is valid for 10 minutes.
    </div>

    <form id="resetForm">

        <label for="password">
            New Password
        </label>

        <input
            id="password"
            type="password"
            required
            autocomplete="new-password"
        >

        <label for="confirmPassword">
            Confirm Password
        </label>

        <input
            id="confirmPassword"
            type="password"
            required
            autocomplete="new-password"
        >

        <input
            type="hidden"
            id="token"
            value="{safe_token}"
        >

        <button
            id="submitButton"
            type="submit"
        >
            Reset Password
        </button>

    </form>

    <div id="message"></div>

</div>

<script>

const form = document.getElementById("resetForm");
const message = document.getElementById("message");
const button = document.getElementById("submitButton");

form.addEventListener("submit", async function(event) {{

    event.preventDefault();

    const password =
        document.getElementById("password").value;

    const confirmPassword =
        document.getElementById("confirmPassword").value;

    const token =
        document.getElementById("token").value;

    message.className = "";

    if (password !== confirmPassword) {{

        message.textContent =
            "Passwords do not match.";

        message.className = "error";

        return;
    }}

    button.disabled = true;
    button.textContent = "Resetting...";

    try {{

        const response = await fetch(
            "/api/auth/reset-password",
            {{
                method: "POST",

                headers: {{
                    "Content-Type": "application/json"
                }},

                body: JSON.stringify({{
                    token: token,
                    new_password: password
                }})
            }}
        );

        const data = await response.json();

        if (!response.ok) {{

            message.textContent =
                data.detail ||
                "Invalid or expired reset link.";

            message.className = "error";

            button.disabled = false;
            button.textContent = "Reset Password";

            return;
        }}

        message.textContent =
            data.message ||
            "Password reset successfully.";

        message.className = "success";

        form.reset();

        button.disabled = true;
        button.textContent = "Password Reset";

    }} catch (error) {{

        message.textContent =
            "Unable to connect to the server.";

        message.className = "error";

        button.disabled = false;
        button.textContent = "Reset Password";
    }}

}});

</script>

</body>

</html>
"""
    )


@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user)):
    return UserOut.model_validate(current_user)


@router.put("/me/upi", response_model=UserOut)
def update_my_upi_profile(
    payload: UpiProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if payload.upi_id is not None:
        cleaned_upi = payload.upi_id.strip().lower()
        if cleaned_upi == "":
            current_user.upi_id = None
            current_user.upi_verified = False
        else:
            check = validate_upi_id(cleaned_upi)
            if not check.valid:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=check.message,
                )
            current_user.upi_id = check.normalized
            current_user.upi_verified = check.verified

    if payload.phone_number is not None:
        raw_phone = payload.phone_number.strip()
        if raw_phone == "":
            current_user.phone_number = None
        else:
            normalized_phone = normalize_phone_number(raw_phone)
            if not normalized_phone:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Please enter a valid 10-digit mobile number.",
                )
            current_user.phone_number = normalized_phone

    db.commit()
    db.refresh(current_user)
    return UserOut.model_validate(current_user)


@router.post("/verify-upi", response_model=UpiVerifyResponse)
def verify_upi(
    payload: UpiVerifyRequest,
    current_user: User = Depends(get_current_user),
):
    del current_user
    check = validate_upi_id(payload.upi_id)
    return UpiVerifyResponse(
        valid=check.valid,
        verified=check.verified,
        upi_id=check.normalized,
        psp_name=check.psp_name,
        message=check.message,
    )


@router.get("/upi-lookup", response_model=UpiLookupResponse)
def lookup_upi(
    phone: str | None = None,
    user_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    del current_user
    target: User | None = None
    if user_id is not None:
        target = db.query(User).filter(User.id == user_id).first()
    elif phone:
        norm = normalize_phone_number(phone)
        if not norm:
            return UpiLookupResponse(
                found=False,
                message="Enter a valid 10-digit phone number to look up saved UPI ID.",
            )
        target = db.query(User).filter(User.phone_number == norm).first()

    if target and target.upi_id:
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
        full_name=target.full_name if target else None,
        message=(
            "No saved UPI ID found for this user. Enter their UPI ID manually (or ask them to save it in Settings)."
        ),
    )
