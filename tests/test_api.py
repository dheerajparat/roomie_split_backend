import os

# Isolate tests completely from .env production/local PostgreSQL databases.
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SECRET_KEY"] = "test-secret-key-for-roomie-split-suite-32bytes"
os.environ["DIRECT_RESET_PASSWORD"] = "test-master-secret"

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_password_reset_token, get_password_reset_token_hash
from app.db.session import Base, SessionLocal, engine
from app.main import app
from app.models.user import User
from main import app as root_app

assert "sqlite" in str(engine.url), "Tests must never run against a non-SQLite database!"
assert root_app is app

client = TestClient(app)


@pytest.fixture(scope="function", autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def _register(email: str, username: str, full_name: str, password: str = "password123"):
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
    assert client.get("/").status_code == 200


def test_register_rejects_password_over_bcrypt_byte_limit():
    response = client.post(
        "/api/auth/register",
        json={
            "email": "long-password@example.com",
            "username": "longpassword",
            "full_name": "Long Password",
            "password": "a" * 73,
        },
    )

    assert response.status_code == 422
    assert "Password cannot be longer than 72 bytes." in response.text


def test_register_rejects_multibyte_password_over_bcrypt_byte_limit():
    response = client.post(
        "/api/auth/register",
        json={
            "email": "long-emoji-password@example.com",
            "username": "longemojipassword",
            "full_name": "Long Emoji Password",
            "password": "😀" * 19,
        },
    )

    assert response.status_code == 422
    assert "Password cannot be longer than 72 bytes." in response.text


def test_case_insensitive_auth_and_user_search():
    amit_id, _, amit_headers = _register("Amit@Example.com", "AmitS", "Amit Sharma")
    _register("rahul@example.com", "rahulv", "Rahul Verma")

    # Duplicate email with different case is rejected
    dup = client.post(
        "/api/auth/register",
        json={
            "email": "amit@example.com",
            "username": "amits",
            "full_name": "Dup",
            "password": "password123",
        },
    )
    assert dup.status_code == 400

    # Case-insensitive login by email and username
    login_email = client.post(
        "/api/auth/login",
        json={"username_or_email": "AMIT@example.com", "password": "password123"},
    )
    assert login_email.status_code == 200
    login_user = client.post(
        "/api/auth/login",
        json={"username_or_email": "amits", "password": "password123"},
    )
    assert login_user.status_code == 200

    me = client.get("/api/auth/me", headers=amit_headers)
    assert me.status_code == 200
    assert me.json()["id"] == amit_id

    search = client.get("/api/auth/users/search?q=rah", headers=amit_headers)
    assert search.status_code == 200
    assert len(search.json()) == 1
    assert search.json()[0]["username"] == "rahulv"


def test_password_reset_flows_and_web_page():
    _register("reset@example.com", "resetuser", "Reset User", password="oldpassword1")

    # Forgot password returns generic message even for unknown emails
    unknown = client.post(
        "/api/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert unknown.status_code == 200

    # Web page handles missing token gracefully and renders form with token
    no_token_page = client.get("/api/auth/forgetpassword")
    assert no_token_page.status_code == 400
    assert "Invalid Reset Link" in no_token_page.text

    with_token_page = client.get("/api/auth/forgetpassword?token=abc123")
    assert with_token_page.status_code == 200
    assert 'value="abc123"' in with_token_page.text

    # Issue real reset token in DB via forgot-password, then test token reset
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
        json={"token": raw_token, "new_password": "newpassword1"},
    )
    assert reset_resp.status_code == 200

    # Reusing the same token must fail
    reused_resp = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "new_password": "newpassword2"},
    )
    assert reused_resp.status_code == 400

    # New password works
    login_new = client.post(
        "/api/auth/login",
        json={"username_or_email": "resetuser", "password": "newpassword1"},
    )
    assert login_new.status_code == 200

    # Direct reset password rejects wrong master password
    bad_direct = client.post(
        "/api/auth/direct-reset-password",
        json={
            "username_or_email": "resetuser",
            "new_password": "directpassword1",
            "master_password": "wrong",
        },
    )
    assert bad_direct.status_code == 401

    good_direct = client.post(
        "/api/auth/direct-reset-password",
        json={
            "username_or_email": "resetuser",
            "new_password": "directpassword1",
            "master_password": "test-master-secret",
        },
    )
    assert good_direct.status_code == 200

    login_direct = client.post(
        "/api/auth/login",
        json={"username_or_email": "resetuser", "password": "directpassword1"},
    )
    assert login_direct.status_code == 200


def test_full_roomie_flow():
    # 1. Register User 1 (Amit) & User 2 (Rahul) & User 3 (Outsider)
    amit_id, _, amit_headers = _register("amit@example.com", "amit", "Amit Sharma")
    rahul_id, _, rahul_headers = _register("rahul@example.com", "rahul", "Rahul Verma")
    outsider_id, _, outsider_headers = _register(
        "outsider@example.com", "outsider", "Outsider User"
    )

    # 2. Amit creates Room "Flat 402"
    room_resp = client.post(
        "/api/rooms",
        json={"name": "Flat 402 - 3BHK", "description": "Our cozy flat near office"},
        headers=amit_headers,
    )
    assert room_resp.status_code == 201, room_resp.text
    room_data = room_resp.json()
    room_id = room_data["id"]
    assert room_data["total_members"] == 1

    # 3. Amit invites Rahul (case-insensitive)
    invite_resp = client.post(
        f"/api/rooms/{room_id}/invite",
        json={"username_or_email": "RAHUL"},
        headers=amit_headers,
    )
    assert invite_resp.status_code == 200, invite_resp.text
    membership_id = invite_resp.json()["id"]
    assert invite_resp.json()["status"] == "PENDING"

    # 4. Rahul checks pending invitations and approves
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

    # 5. Amit adds expense: Groceries ₹600 (split equally among all members)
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

    # 6. Rahul adds expense: Special Snacks ₹300 (custom split: only Rahul)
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

    # Non-payer cannot delete Rahul's expense
    bad_del = client.delete(
        f"/api/rooms/{room_id}/expenses/{exp2_id}", headers=amit_headers
    )
    assert bad_del.status_code == 403

    # 7. Verify Balances & Calculation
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

    # 8. Settlement security & verification workflow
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

    # Before Amit verifies, balances remain unsettled and Amit has a pending notification
    pending_notif = client.get("/api/rooms/settlements/pending", headers=amit_headers)
    assert pending_notif.status_code == 200
    assert any(n["settlement_id"] == settlement_id for n in pending_notif.json())

    bal_unverified = client.get(f"/api/rooms/{room_id}/balances", headers=rahul_headers).json()
    assert len(bal_unverified["suggested_settlements"]) == 1

    # Payer cannot verify their own payment
    assert (
        client.post(
            f"/api/rooms/{room_id}/settlements/{settlement_id}/verify",
            headers=rahul_headers,
        ).status_code
        == 403
    )

    # Receiver (Amit) verifies the settlement
    verify_resp = client.post(
        f"/api/rooms/{room_id}/settlements/{settlement_id}/verify",
        headers=amit_headers,
    )
    assert verify_resp.status_code == 200, verify_resp.text
    assert verify_resp.json()["is_verified"] is True

    # Balances should now be 0 for both!
    bal_data2 = client.get(f"/api/rooms/{room_id}/balances", headers=rahul_headers).json()
    amit_bal2 = next(m for m in bal_data2["member_balances"] if m["user_id"] == amit_id)
    rahul_bal2 = next(m for m in bal_data2["member_balances"] if m["user_id"] == rahul_id)
    assert amit_bal2["net_balance"] == 0.0
    assert rahul_bal2["net_balance"] == 0.0
    assert len(bal_data2["suggested_settlements"]) == 0

    # 9. Payer deletes their expense; room member leave & room delete work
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
    )  # Creator cannot leave; must delete room
    assert (
        client.delete(
            f"/api/rooms/{room_id}/members/{rahul_id}", headers=rahul_headers
        ).status_code
        == 204
    )  # Member can self-leave
    assert (
        client.delete(f"/api/rooms/{room_id}", headers=amit_headers).status_code == 204
    )
