import pytest
from fastapi.testclient import TestClient

from app.core.constants import UserRole
from app.core.security import create_password_reset_token, get_password_reset_token_hash
from app.db.session import SessionLocal
from app.main import app
from app.models.user import User
from main import app as root_app

assert root_app is app

client = TestClient(app)
STRONG_PASS = "RoomiePass1!"


def _register(email: str, username: str, full_name: str, password: str = STRONG_PASS):
    resp = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "username": username,
            "full_name": full_name,
            "password": password,
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return data["user"]["id"], data["access_token"], {
        "Authorization": f"Bearer {data['access_token']}"
    }


def test_health_and_root():
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200
    assert client.get("/").status_code == 200


def test_register_rejects_weak_and_oversized_passwords():
    weak_lowercase = client.post(
        "/api/auth/register",
        json={
            "email": "weak1@example.com",
            "username": "weakuser1",
            "full_name": "Weak User",
            "password": "password123",
        },
    )
    assert weak_lowercase.status_code == 422

    too_long = client.post(
        "/api/auth/register",
        json={
            "email": "long-password@example.com",
            "username": "longpassword",
            "full_name": "Long Password",
            "password": "A1" + ("a" * 130),
        },
    )
    assert too_long.status_code == 422
    assert "cannot exceed 128 characters" in too_long.text


def test_case_insensitive_auth_and_user_search():
    amit_id, _, amit_headers = _register("Amit@Example.com", "AmitS", "Amit Sharma")
    _register("rahul@example.com", "rahulv", "Rahul Verma")

    dup = client.post(
        "/api/auth/register",
        json={
            "email": "amit@example.com",
            "username": "amits",
            "full_name": "Dup",
            "password": STRONG_PASS,
        },
    )
    assert dup.status_code == 400

    login_email = client.post(
        "/api/auth/login",
        json={"username_or_email": "AMIT@example.com", "password": STRONG_PASS},
    )
    assert login_email.status_code == 200
    assert login_email.json().get("refresh_token")

    login_user = client.post(
        "/api/auth/login",
        json={"username_or_email": "amits", "password": STRONG_PASS},
    )
    assert login_user.status_code == 200

    me = client.get("/api/auth/me", headers=amit_headers)
    assert me.status_code == 200
    assert me.json()["id"] == amit_id

    search = client.get("/api/auth/users/search?q=rah", headers=amit_headers)
    assert search.status_code == 200
    assert len(search.json()) == 1
    assert search.json()[0]["username"] == "rahulv"


def test_password_reset_flows_and_admin_reset():
    _register("reset@example.com", "resetuser", "Reset User", password="OldPassword1!")
    _, _, admin_headers = _register("admin@example.com", "adminuser", "Admin User")
    with SessionLocal() as db:
        admin_user = db.query(User).filter(User.email == "admin@example.com").first()
        assert admin_user is not None
        admin_user.role = UserRole.ADMIN.value
        db.commit()

    unknown = client.post(
        "/api/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert unknown.status_code == 200

    no_token_page = client.get("/api/auth/forgetpassword")
    assert no_token_page.status_code == 400
    assert "Invalid Reset Link" in no_token_page.text

    with_token_page = client.get("/api/auth/forgetpassword?token=abc123")
    assert with_token_page.status_code == 200
    assert 'value="abc123"' in with_token_page.text

    res = client.post(
        "/api/auth/forgot-password", json={"email": "reset@example.com"}
    )
    assert res.status_code == 200

    raw_token = create_password_reset_token()
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == "reset@example.com").first()
        assert user is not None
        assert user.reset_password_token_hash is not None
        assert user.reset_password_expires_at is not None
        user.reset_password_token_hash = get_password_reset_token_hash(raw_token)
        db.commit()

    reset_resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "NewPassword1!"},
    )
    assert reset_resp.status_code == 200

    reused_resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "NewPassword2!"},
    )
    assert reused_resp.status_code == 400

    login_new = client.post(
        "/api/auth/login",
        json={"username_or_email": "resetuser", "password": "NewPassword1!"},
    )
    assert login_new.status_code == 200

    # Legacy insecure global master-password reset endpoint is removed
    removed = client.post(
        "/api/auth/direct-reset-password",
        json={
            "username_or_email": "resetuser",
            "new_password": "DirectPassword1!",
            "master_password": "anything",
        },
    )
    assert removed.status_code == 404

    # Replaced with authenticated admin workflow
    admin_reset = client.post(
        "/api/auth/admin/reset-password",
        json={
            "username_or_email": "resetuser",
            "new_password": "AdminReset1!",
        },
        headers=admin_headers,
    )
    assert admin_reset.status_code == 200

    login_admin_reset = client.post(
        "/api/auth/login",
        json={"username_or_email": "resetuser", "password": "AdminReset1!"},
    )
    assert login_admin_reset.status_code == 200


def test_full_roomie_flow():
    amit_id, _, amit_headers = _register("amit@example.com", "amit", "Amit Sharma")
    rahul_id, _, rahul_headers = _register("rahul@example.com", "rahul", "Rahul Verma")
    _outsider_id, _, outsider_headers = _register(
        "outsider@example.com", "outsider", "Outsider User"
    )

    room_resp = client.post(
        "/api/rooms",
        json={"name": "Flat 402 - 3BHK", "description": "Our cozy flat near office"},
        headers=amit_headers,
    )
    assert room_resp.status_code == 201, room_resp.text
    room_data = room_resp.json()
    room_id = room_data["id"]
    assert room_data["total_members"] == 1

    invite_resp = client.post(
        f"/api/rooms/{room_id}/invite",
        json={"username_or_email": "RAHUL"},
        headers=amit_headers,
    )
    assert invite_resp.status_code == 200, invite_resp.text
    membership_id = invite_resp.json()["id"]
    assert invite_resp.json()["status"] == "PENDING"

    pending_resp = client.get("/api/rooms/invitations/pending", headers=rahul_headers)
    assert pending_resp.status_code == 200, pending_resp.text
    assert any(inv["membership_id"] == membership_id for inv in pending_resp.json())

    respond_resp = client.post(
        f"/api/rooms/invitations/{membership_id}/respond",
        json={"action": "ACCEPT"},
        headers=rahul_headers,
    )
    assert respond_resp.status_code == 200, respond_resp.text
    assert respond_resp.json()["new_status"] == "ACCEPTED"

    details_resp = client.get(f"/api/rooms/{room_id}", headers=amit_headers)
    assert details_resp.json()["total_members"] == 2

    exp1_resp = client.post(
        f"/api/rooms/{room_id}/expenses",
        json={
            "title": "Groceries (Milk, Veggies, Atta)",
            "amount": 600.0,
            "category": "Groceries",
            "expense_date": "2026-09-01",
        },
        headers=amit_headers,
    )
    assert exp1_resp.status_code == 201, exp1_resp.text
    exp1_data = exp1_resp.json()
    assert len(exp1_data["splits"]) == 2
    for s in exp1_data["splits"]:
        assert s["share_amount"] == 300.0

    exp2_resp = client.post(
        f"/api/rooms/{room_id}/expenses",
        json={
            "title": "Special Protein Snacks",
            "amount": 300.0,
            "category": "Snacks",
            "expense_date": "2026-09-02",
            "split_user_ids": [rahul_id],
        },
        headers=rahul_headers,
    )
    assert exp2_resp.status_code == 201, exp2_resp.text
    exp2_id = exp2_resp.json()["id"]
    assert len(exp2_resp.json()["splits"]) == 1
    assert exp2_resp.json()["splits"][0]["user_id"] == rahul_id

    bad_del = client.delete(
        f"/api/rooms/{room_id}/expenses/{exp2_id}", headers=amit_headers
    )
    assert bad_del.status_code == 403

    bal_resp = client.get(f"/api/rooms/{room_id}/balances", headers=amit_headers)
    assert bal_resp.status_code == 200, bal_resp.text
    bal_data = bal_resp.json()
    assert bal_data["total_room_expenses"] == 900.0

    amit_bal = next(m for m in bal_data["member_balances"] if m["user_id"] == amit_id)
    rahul_bal = next(m for m in bal_data["member_balances"] if m["user_id"] == rahul_id)
    assert amit_bal["net_balance"] == 300.0
    assert rahul_bal["net_balance"] == -300.0

    assert len(bal_data["suggested_settlements"]) == 1
    settle_trans = bal_data["suggested_settlements"][0]
    assert settle_trans["from_user"]["id"] == rahul_id
    assert settle_trans["to_user"]["id"] == amit_id
    assert settle_trans["amount"] == 300.0

    outsider_settle = client.post(
        f"/api/rooms/{room_id}/settle",
        json={"receiver_id": amit_id, "amount": 100.0},
        headers=outsider_headers,
    )
    assert outsider_settle.status_code == 403

    self_settle = client.post(
        f"/api/rooms/{room_id}/settle",
        json={"receiver_id": rahul_id, "amount": 100.0},
        headers=rahul_headers,
    )
    assert self_settle.status_code == 400

    settle_resp = client.post(
        f"/api/rooms/{room_id}/settle",
        json={"receiver_id": amit_id, "amount": 300.0, "notes": "Paid via UPI"},
        headers=rahul_headers,
    )
    assert settle_resp.status_code == 201, settle_resp.text
    settlement_id = settle_resp.json()["id"]
    assert settle_resp.json()["is_verified"] is False

    pending_notif = client.get("/api/rooms/settlements/pending", headers=amit_headers)
    assert pending_notif.status_code == 200
    assert any(n["settlement_id"] == settlement_id for n in pending_notif.json())

    bal_unverified = client.get(f"/api/rooms/{room_id}/balances", headers=rahul_headers).json()
    assert len(bal_unverified["suggested_settlements"]) == 1

    assert (
        client.post(
            f"/api/rooms/{room_id}/settlements/{settlement_id}/verify",
            headers=rahul_headers,
        ).status_code
        == 403
    )

    verify_resp = client.post(
        f"/api/rooms/{room_id}/settlements/{settlement_id}/verify",
        headers=amit_headers,
    )
    assert verify_resp.status_code == 200, verify_resp.text
    assert verify_resp.json()["is_verified"] is True

    bal_data2 = client.get(f"/api/rooms/{room_id}/balances", headers=rahul_headers).json()
    amit_bal2 = next(m for m in bal_data2["member_balances"] if m["user_id"] == amit_id)
    rahul_bal2 = next(m for m in bal_data2["member_balances"] if m["user_id"] == rahul_id)
    assert amit_bal2["net_balance"] == 0.0
    assert rahul_bal2["net_balance"] == 0.0
    assert len(bal_data2["suggested_settlements"]) == 0

    assert (
        client.delete(
            f"/api/rooms/{room_id}/expenses/{exp2_id}", headers=rahul_headers
        ).status_code
        == 204
    )
    assert (
        client.delete(
            f"/api/rooms/{room_id}/members/{amit_id}", headers=amit_headers
        ).status_code
        == 400
    )
    assert (
        client.delete(
            f"/api/rooms/{room_id}/members/{rahul_id}", headers=rahul_headers
        ).status_code
        == 204
    )
    assert (
        client.delete(f"/api/rooms/{room_id}", headers=amit_headers).status_code == 204
    )
