"""Security tests for refresh token rotation, reuse detection, logout-all, session invalidation, and RBAC."""

import bcrypt
from fastapi.testclient import TestClient

from app.core.constants import UserRole
from app.db.session import SessionLocal
from app.modules.users.models import User


def _register(client: TestClient, email: str, username: str, password: str = "RoomiePass1!"):
    resp = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "username": username,
            "full_name": username.title(),
            "password": password,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_refresh_token_rotation_and_reuse_detection(client: TestClient):
    auth = _register(client, "rot@example.com", "rot_user")
    rt1 = auth["refresh_token"]
    assert rt1

    # Rotate rt1 -> rt2
    r1 = client.post("/api/auth/refresh", json={"refresh_token": rt1})
    assert r1.status_code == 200
    rt2 = r1.json()["refresh_token"]
    assert rt2 and rt2 != rt1

    # Replaying already-rotated rt1 triggers family revocation
    replay = client.post("/api/auth/refresh", json={"refresh_token": rt1})
    assert replay.status_code == 401

    # Subsequent use of rt2 must also fail because entire family was revoked
    after_replay = client.post("/api/auth/refresh", json={"refresh_token": rt2})
    assert after_replay.status_code == 401


def test_logout_logout_all_and_change_password_invalidate_sessions(client: TestClient):
    auth = _register(client, "sess@example.com", "sess_user")
    headers1 = {"Authorization": f"Bearer {auth['access_token']}"}
    rt1 = auth["refresh_token"]

    # Second login creates another token in same account
    login2 = client.post(
        "/api/auth/login",
        json={"username_or_email": "sess_user", "password": "RoomiePass1!"},
    ).json()
    headers2 = {"Authorization": f"Bearer {login2['access_token']}"}
    rt2 = login2["refresh_token"]

    # Logout revokes rt1
    assert client.post("/api/auth/logout", json={"refresh_token": rt1}, headers=headers1).status_code == 200
    assert client.post("/api/auth/refresh", json={"refresh_token": rt1}).status_code == 401

    # Logout-all revokes all refresh tokens and invalidates access tokens via token_version
    assert client.post("/api/auth/logout-all", headers=headers2).status_code == 200
    assert client.get("/api/auth/me", headers=headers1).status_code == 401
    assert client.get("/api/auth/me", headers=headers2).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": rt2}).status_code == 401

    # Login again, then change password -> invalidates session again
    login3 = client.post(
        "/api/auth/login",
        json={"username_or_email": "sess_user", "password": "RoomiePass1!"},
    ).json()
    headers3 = {"Authorization": f"Bearer {login3['access_token']}"}
    rt3 = login3["refresh_token"]

    chg = client.post(
        "/api/auth/change-password",
        json={"current_password": "RoomiePass1!", "new_password": "NewStrongPass2!"},
        headers=headers3,
    )
    assert chg.status_code == 200
    assert client.get("/api/auth/me", headers=headers3).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": rt3}).status_code == 401


def test_legacy_bcrypt_user_login_upgrades_to_argon2id(client: TestClient):
    _register(client, "bcrypt@example.com", "bcrypt_user")
    legacy_hash = bcrypt.hashpw(b"LegacyPass1!", bcrypt.gensalt()).decode("utf-8")
    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "bcrypt_user").first()
        assert u is not None
        u.hashed_password = legacy_hash
        db.commit()

    login = client.post(
        "/api/auth/login",
        json={"username_or_email": "bcrypt_user", "password": "LegacyPass1!"},
    )
    assert login.status_code == 200

    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "bcrypt_user").first()
        assert u is not None
        assert u.hashed_password.startswith("$argon2id$")


def test_admin_rbac_enforced_on_admin_endpoints(client: TestClient):
    user_auth = _register(client, "normal@example.com", "normal_u")
    admin_auth = _register(client, "boss@example.com", "boss_u")
    user_headers = {"Authorization": f"Bearer {user_auth['access_token']}"}
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    with SessionLocal() as db:
        boss = db.query(User).filter(User.username == "boss_u").first()
        assert boss is not None
        boss.role = UserRole.ADMIN.value
        db.commit()

    # Unauthenticated & non-admin denied
    assert (
        client.post(
            "/api/auth/admin/reset-password",
            json={"username_or_email": "normal_u", "new_password": "AdminChanged1!"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/admin/reset-password",
            json={"username_or_email": "boss_u", "new_password": "AdminChanged1!"},
            headers=user_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(f"/api/users/{admin_auth['user']['id']}/deactivate", headers=user_headers).status_code
        == 403
    )

    # Admin can deactivate/activate and reset user password (revoking user's session)
    uid = user_auth["user"]["id"]
    assert client.post(f"/api/users/{uid}/deactivate", headers=admin_headers).status_code == 200
    assert client.get("/api/auth/me", headers=user_headers).status_code == 401
    assert client.post(f"/api/users/{uid}/activate", headers=admin_headers).status_code == 200

    res = client.post(
        "/api/auth/admin/reset-password",
        json={"username_or_email": "normal_u", "new_password": "AdminChanged1!"},
        headers=admin_headers,
    )
    assert res.status_code == 200
    assert client.get("/api/auth/me", headers=user_headers).status_code == 401
    assert (
        client.post(
            "/api/auth/login",
            json={"username_or_email": "normal_u", "password": "AdminChanged1!"},
        ).status_code
        == 200
    )


def test_legacy_jwt_without_ver_allowed_until_session_revoked(client: TestClient):
    from datetime import datetime, timedelta, timezone
    from jose import jwt
    from app.core.config import settings

    auth = _register(client, "legacyjwt@example.com", "legacyjwt_u")
    uid = auth["user"]["id"]
    legacy_token = jwt.encode(
        {
            "sub": str(uid),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    legacy_headers = {"Authorization": f"Bearer {legacy_token}"}

    # Valid while user.token_version == 0 so existing logged-in mobile users stay connected
    assert client.get("/api/auth/me", headers=legacy_headers).status_code == 200

    # Malformed non-integer ver claim is rejected cleanly with 401
    bad_ver_token = jwt.encode(
        {
            "sub": str(uid),
            "type": "access",
            "ver": "invalid",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {bad_ver_token}"}).status_code == 401

    # Once logout-all increments token_version, legacy JWT is revoked too
    assert client.post("/api/auth/logout-all", headers=legacy_headers).status_code == 200
    assert client.get("/api/auth/me", headers=legacy_headers).status_code == 401
