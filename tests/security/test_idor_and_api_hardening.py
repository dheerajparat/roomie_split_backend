"""Security tests for IDOR protections, removed-member authorization, rate limits, brute force, headers, and uploads."""

from fastapi.testclient import TestClient
from jose import jwt

from app.core.config import settings


def _reg(client: TestClient, email: str, username: str, full_name: str):
    r = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "username": username,
            "full_name": full_name,
            "password": "RoomiePass1!",
        },
    )
    assert r.status_code == 201, r.text
    d = r.json()
    return d["user"]["id"], {"Authorization": f"Bearer {d['access_token']}"}


def test_idor_upi_lookup_and_search_masking_between_non_roommates(client: TestClient):
    u1_id, h1 = _reg(client, "u1@example.com", "u1_sec", "User One")
    u2_id, h2 = _reg(client, "u2@example.com", "u2_sec", "User Two")
    _u3_id, h3 = _reg(client, "u3@example.com", "u3_sec", "User Three")

    # u2 sets UPI & phone
    assert (
        client.put(
            "/api/auth/me/upi",
            json={"upi_id": "u2@okicici", "phone_number": "9876543210"},
            headers=h2,
        ).status_code
        == 200
    )

    # u3 does NOT share a room with u2 -> upi-lookup must be 403 and search must mask UPI/phone
    assert client.get(f"/api/auth/upi-lookup?user_id={u2_id}", headers=h3).status_code == 403
    assert client.get("/api/auth/upi-lookup?phone=9876543210", headers=h3).status_code == 403
    search_outsider = client.get("/api/auth/users/search?q=u2_sec", headers=h3).json()
    assert len(search_outsider) == 1
    assert search_outsider[0]["upi_id"] is None
    assert search_outsider[0]["phone_number"] is None

    # u1 creates a room and invites u2 -> once accepted, u1 CAN look up u2's UPI
    room_id = client.post("/api/rooms", json={"name": "Shared"}, headers=h1).json()["id"]
    inv_id = client.post(f"/api/rooms/{room_id}/invite", json={"username_or_email": "u2_sec"}, headers=h1).json()["id"]
    client.post(f"/api/rooms/invitations/{inv_id}/respond", json={"action": "ACCEPT"}, headers=h2)

    lookup_roommate = client.get(f"/api/auth/upi-lookup?user_id={u2_id}", headers=h1)
    assert lookup_roommate.status_code == 200
    assert lookup_roommate.json()["found"] is True
    assert lookup_roommate.json()["upi_id"] == "u2@okicici"


def test_former_room_member_cannot_delete_past_expense(client: TestClient):
    _u1_id, h1 = _reg(client, "owner@example.com", "owner_u", "Owner User")
    u2_id, h2 = _reg(client, "leaver@example.com", "leaver_u", "Leaver User")

    room_id = client.post("/api/rooms", json={"name": "Flat"}, headers=h1).json()["id"]
    inv_id = client.post(f"/api/rooms/{room_id}/invite", json={"username_or_email": "leaver_u"}, headers=h1).json()["id"]
    client.post(f"/api/rooms/invitations/{inv_id}/respond", json={"action": "ACCEPT"}, headers=h2)

    exp = client.post(
        f"/api/rooms/{room_id}/expenses",
        json={"title": "Groceries", "amount": 200.0, "category": "Groceries"},
        headers=h2,
    )
    assert exp.status_code == 201
    exp_id = exp.json()["id"]

    # u2 leaves the room
    assert client.delete(f"/api/rooms/{room_id}/members/{u2_id}", headers=h2).status_code == 204

    # Former member can no longer delete expenses in that room
    del_resp = client.delete(f"/api/rooms/{room_id}/expenses/{exp_id}", headers=h2)
    assert del_resp.status_code == 403


def test_brute_force_lockout_and_rate_limiting(client: TestClient, monkeypatch):
    _reg(client, "bf@example.com", "bf_user", "BF User")
    monkeypatch.setattr(settings, "LOGIN_MAX_FAILED_ATTEMPTS", 3)
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_REQUESTS", 50)

    for _ in range(2):
        r = client.post("/api/auth/login", json={"username_or_email": "bf_user", "password": "WrongPassword1!"})
        assert r.status_code == 401

    locked = client.post("/api/auth/login", json={"username_or_email": "bf_user", "password": "WrongPassword1!"})
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers

    # Even valid password is blocked during lockout window
    still_locked = client.post("/api/auth/login", json={"username_or_email": "bf_user", "password": "RoomiePass1!"})
    assert still_locked.status_code == 429

    # Rate limit enforcement
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_REQUESTS", 2)
    for _ in range(2):
        client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
    limited = client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
    assert limited.status_code == 429


def test_security_headers_malformed_jwt_and_upload_limits(client: TestClient, monkeypatch):
    _u1_id, headers = _reg(client, "sec@example.com", "sec_user", "Sec User")

    me_resp = client.get("/api/auth/me", headers=headers)
    assert me_resp.status_code == 200
    assert me_resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert me_resp.headers.get("X-Frame-Options") == "DENY"
    assert me_resp.headers.get("Cache-Control") == "no-store"
    assert me_resp.headers.get("X-Request-ID")

    # Malformed non-integer sub in JWT must return 401 (not 500)
    bad_jwt = jwt.encode(
        {"sub": "not-an-int", "type": "access", "ver": 0},
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {bad_jwt}"}).status_code == 401

    # Oversized upload rejected with 413
    monkeypatch.setattr(settings, "AI_MAX_UPLOAD_MB", 1)
    big_bytes = b"\xff\xd8\xff\xe0" + (b"0" * (1024 * 1024 + 100))
    too_big = client.post(
        "/api/receipts/analyze",
        files={"file": ("huge.jpg", big_bytes, "image/jpeg")},
        headers=headers,
    )
    assert too_big.status_code == 413

    # Unsupported binary payload rejected with 400
    bad_file = client.post(
        "/api/ai/receipt/analyze",
        files={"file": ("payload.exe", b"MZ\x90\x00\x03\x00\x00\x00", "application/octet-stream")},
        headers=headers,
    )
    assert bad_file.status_code == 400
