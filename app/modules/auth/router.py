"""Authentication HTTP router (thin controller delegating to AuthService and UserService)."""

from html import escape
from typing import List

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.core.middleware import auth_rate_limit, get_client_ip
from app.db.session import get_db
from app.modules.auth.schemas import (
    AdminResetPasswordRequest,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LogoutRequest,
    MessageResponse,
    RefreshTokenRequest,
    ResetPasswordRequest,
    Token,
    UserCreate,
    UserLogin,
    VerifyEmailRequest,
)
from app.modules.auth.service import AuthService
from app.modules.users.models import User
from app.modules.users.schemas import (
    UpiLookupResponse,
    UpiProfileUpdate,
    UpiVerifyRequest,
    UpiVerifyResponse,
    UserOut,
)
from app.modules.users.service import UserService
from app.shared.permissions import get_current_user, require_admin

router = APIRouter(prefix="/auth", tags=["auth"])

RESET_REQUEST_MESSAGE = "If this email exists, a password reset link has been sent."


@router.post(
    "/register",
    response_model=Token,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(auth_rate_limit)],
)
def register(
    user_in: UserCreate,
    request: Request,
    db: Session = Depends(get_db),
):
    return AuthService(db).register(
        user_in,
        user_agent=request.headers.get("User-Agent"),
        ip_address=get_client_ip(request),
    )


@router.post(
    "/login",
    response_model=Token,
    dependencies=[Depends(auth_rate_limit)],
)
def login(
    login_data: UserLogin,
    request: Request,
    db: Session = Depends(get_db),
):
    return AuthService(db).login(
        login_data,
        user_agent=request.headers.get("User-Agent"),
        ip_address=get_client_ip(request),
    )


@router.post(
    "/refresh",
    response_model=Token,
    dependencies=[Depends(auth_rate_limit)],
)
def refresh_access_token(
    payload: RefreshTokenRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    return AuthService(db).refresh_session(
        payload.refresh_token,
        user_agent=request.headers.get("User-Agent"),
        ip_address=get_client_ip(request),
    )


@router.post("/logout", response_model=MessageResponse)
def logout(
    payload: LogoutRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    AuthService(db).logout(
        current_user,
        refresh_token=payload.refresh_token if payload else None,
    )
    return MessageResponse(message="Logged out successfully.")


@router.post("/logout-all", response_model=MessageResponse)
def logout_all_devices(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    AuthService(db).logout_all(current_user)
    return MessageResponse(message="Logged out from all devices.")


@router.post("/change-password", response_model=MessageResponse)
def change_password(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    AuthService(db).change_password(current_user, payload)
    return MessageResponse(message="Password changed and all existing sessions invalidated.")


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    dependencies=[Depends(auth_rate_limit)],
)
def forgot_password(
    reset_request: ForgotPasswordRequest,
    db: Session = Depends(get_db),
):
    AuthService(db).request_password_reset(reset_request)
    return ForgotPasswordResponse(message=RESET_REQUEST_MESSAGE)


@router.post(
    "/reset-password",
    response_model=MessageResponse,
    dependencies=[Depends(auth_rate_limit)],
)
def reset_password(
    reset_data: ResetPasswordRequest,
    db: Session = Depends(get_db),
):
    AuthService(db).reset_password(reset_data)
    return MessageResponse(message="Password reset successfully.")


@router.post(
    "/admin/reset-password",
    response_model=MessageResponse,
    dependencies=[Depends(auth_rate_limit)],
)
def admin_reset_password(
    payload: AdminResetPasswordRequest,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
):
    target = AuthService(db).admin_reset_password(admin_user, payload)
    return MessageResponse(
        message=f"Password for '{target.username}' reset by administrator and active sessions revoked."
    )


@router.post(
    "/verify-email/request",
    response_model=MessageResponse,
    dependencies=[Depends(auth_rate_limit)],
)
def request_email_verification(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    AuthService(db).request_email_verification(current_user)
    return MessageResponse(message="Verification email dispatched if account is unverified.")


@router.post(
    "/verify-email",
    response_model=UserOut,
    dependencies=[Depends(auth_rate_limit)],
)
def verify_email(
    payload: VerifyEmailRequest,
    db: Session = Depends(get_db),
):
    return AuthService(db).verify_email(payload.token)


@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user)):
    return UserOut.model_validate(current_user)


@router.get("/users/search", response_model=List[UserOut])
def search_users(
    q: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return UserService(db).search_users(q, current_user)


@router.put("/me/upi", response_model=UserOut)
def update_my_upi_profile(
    payload: UpiProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return UserService(db).update_upi_profile(current_user, payload)


@router.post("/verify-upi", response_model=UpiVerifyResponse)
def verify_upi(
    payload: UpiVerifyRequest,
    current_user: User = Depends(get_current_user),
):
    del current_user
    return UserService.verify_upi(payload.upi_id)


@router.get("/upi-lookup", response_model=UpiLookupResponse)
def lookup_upi(
    phone: str | None = None,
    user_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return UserService(db).lookup_upi(
        current_user=current_user,
        phone=phone,
        user_id=user_id,
    )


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
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Reset Password - RoomieSplit</title>
    <style>
        * {{ box-sizing: border-box; }}
        body {{ margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; font-family: Arial, sans-serif; background: #f5f7fb; }}
        .card {{ width: min(420px, 92%); padding: 30px; background: white; border-radius: 16px; box-shadow: 0 10px 35px rgba(0, 0, 0, 0.10); }}
        h2 {{ margin-top: 0; margin-bottom: 8px; }}
        .subtitle {{ color: #666; font-size: 14px; margin-bottom: 24px; }}
        label {{ display: block; margin-top: 16px; margin-bottom: 7px; font-weight: 600; }}
        input {{ width: 100%; padding: 13px; border: 1px solid #d1d5db; border-radius: 9px; font-size: 16px; outline: none; }}
        input:focus {{ border-color: #2563eb; }}
        button {{ width: 100%; margin-top: 22px; padding: 13px; border: none; border-radius: 9px; background: #2563eb; color: white; font-size: 16px; font-weight: 600; cursor: pointer; }}
        button:disabled {{ opacity: 0.6; cursor: not-allowed; }}
        #message {{ margin-top: 16px; font-size: 14px; }}
        .success {{ color: #15803d; }}
        .error {{ color: #dc2626; }}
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
        <label for="password">New Password</label>
        <input id="password" type="password" required minlength="8" autocomplete="new-password">
        <label for="confirmPassword">Confirm Password</label>
        <input id="confirmPassword" type="password" required minlength="8" autocomplete="new-password">
        <input type="hidden" id="token" value="{safe_token}">
        <button id="submitButton" type="submit">Reset Password</button>
    </form>
    <div id="message"></div>
</div>
<script>
const form = document.getElementById("resetForm");
const message = document.getElementById("message");
const button = document.getElementById("submitButton");
form.addEventListener("submit", async function(event) {{
    event.preventDefault();
    const password = document.getElementById("password").value;
    const confirmPassword = document.getElementById("confirmPassword").value;
    const token = document.getElementById("token").value;
    message.className = "";
    if (password !== confirmPassword) {{
        message.textContent = "Passwords do not match.";
        message.className = "error";
        return;
    }}
    button.disabled = true;
    button.textContent = "Resetting...";
    try {{
        const response = await fetch("/api/auth/reset-password", {{
            method: "POST",
            headers: {{ "Content-Type": "application/json" }},
            body: JSON.stringify({{ token: token, new_password: password }})
        }});
        const data = await response.json();
        if (!response.ok) {{
            message.textContent = data.detail || "Invalid or expired reset link.";
            message.className = "error";
            button.disabled = false;
            button.textContent = "Reset Password";
            return;
        }}
        message.textContent = data.message || "Password reset successfully.";
        message.className = "success";
        form.reset();
        button.disabled = true;
        button.textContent = "Password Reset";
    }} catch (error) {{
        message.textContent = "Unable to connect to the server.";
        message.className = "error";
        button.disabled = false;
        button.textContent = "Reset Password";
    }}
}});
</script>
</body>
</html>
""",
    )
