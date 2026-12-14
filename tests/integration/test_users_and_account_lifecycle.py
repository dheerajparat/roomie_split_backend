"""Integration tests for user profile, email verification, deactivation, and deletion."""

from fastapi.testclient import TestClient

from app.core.security import create_email_verification_token, get_email_verification_token_hash
from app.db.session import SessionLocal
from app.modules.users.models import User


def test_user_profile_email_verification_and_account_lifecycle(client: TestClient):
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "life@example.com",
            "username": "life_user",
            "full_name": "Life User",
            "password": "RoomiePass1!",
        },
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    assert reg.json()["user"]["email_verified"] is False

    # Update profile name
    patch = client.patch("/api/users/me", json={"full_name": "Updated Name"}, headers=headers)
    assert patch.status_code == 200
    assert patch.json()["full_name"] == "Updated Name"

    # Update UPI profile
    upi_upd = client.put(
        "/api/auth/me/upi",
        json={"upi_id": "life@okicici", "phone_number": "+91 9876543210"},
        headers=headers,
    )
    assert upi_upd.status_code == 200
    assert upi_upd.json()["upi_id"] == "life@okicici"
    assert upi_upd.json()["upi_verified"] is True

    # Request email verification and confirm with hashed single-use token
    req_ver = client.post("/api/auth/verify-email/request", headers=headers)
    assert req_ver.status_code == 200

    raw_ver_token = create_email_verification_token()
    with SessionLocal() as db:
        u = db.query(User).filter(User.email == "life@example.com").first()
        assert u is not None and u.email_verification_token_hash is not None
        u.email_verification_token_hash = get_email_verification_token_hash(raw_ver_token)
        db.commit()

    conf = client.post("/api/auth/verify-email", json={"token": raw_ver_token})
    assert conf.status_code == 200
    assert conf.json()["email_verified"] is True

    # Reusing verification token fails
    assert client.post("/api/auth/verify-email", json={"token": raw_ver_token}).status_code == 400

    # Deactivating own account immediately invalidates existing access token
    deact = client.post("/api/users/me/deactivate", headers=headers)
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False
    assert client.get("/api/users/me", headers=headers).status_code == 401


def test_account_deletion_anonymizes_and_invalidates_sessions(client: TestClient):
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "del@example.com",
            "username": "del_user",
            "full_name": "Delete Me",
            "password": "RoomiePass1!",
        },
    )
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    uid = reg.json()["user"]["id"]

    # Wrong password rejected
    bad = client.request("DELETE", "/api/users/me", json={"password": "WrongPass1!"}, headers=headers)
    assert bad.status_code == 401

    ok = client.request("DELETE", "/api/users/me", json={"password": "RoomiePass1!"}, headers=headers)
    assert ok.status_code == 200

    assert client.get("/api/users/me", headers=headers).status_code == 401
    with SessionLocal() as db:
        u = db.query(User).filter(User.id == uid).first()
        assert u is not None
        assert u.is_active is False
        assert u.full_name == "Deleted User"
        assert u.email == f"deleted_{uid}@deleted.local"
