"""Integration tests for Phase 5, 6, 7, and 8 features (splits, settlements, rooms, budgets, notifications, analytics, recurring, v1)."""

from fastapi.testclient import TestClient


def _reg(client: TestClient, email: str, username: str, full_name: str):
    r = client.post(
        "/api/v1/auth/register",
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


def test_multipayer_unequal_splits_settlement_cancel_and_over_settlement_guard(client: TestClient):
    u1_id, h1 = _reg(client, "mp1@example.com", "mp_one", "Member One")
    u2_id, h2 = _reg(client, "mp2@example.com", "mp_two", "Member Two")
    u3_id, h3 = _reg(client, "mp3@example.com", "mp_three", "Member Three")

    room = client.post("/api/v1/rooms", json={"name": "MultiRoom"}, headers=h1).json()
    room_id = room["id"]
    room_code = room["room_code"]

    # Join via room code + admin approval (Phase 7A)
    jr = client.post("/api/v1/rooms/join", json={"room_code": room_code, "message": "Let me in"}, headers=h2)
    assert jr.status_code == 201
    jr_id = jr.json()["id"]
    assert client.get(f"/api/v1/rooms/{room_id}/join-requests", headers=h1).status_code == 200
    assert (
        client.post(
            f"/api/v1/rooms/{room_id}/join-requests/{jr_id}/respond",
            json={"action": "APPROVE"},
            headers=h1,
        ).status_code
        == 200
    )

    inv = client.post(f"/api/v1/rooms/{room_id}/invite", json={"username_or_email": "mp_three"}, headers=h1).json()
    client.post(f"/api/v1/rooms/invitations/{inv['id']}/respond", json={"action": "ACCEPT"}, headers=h3)

    # Multi-payer + PERCENTAGE split (50%, 30%, 20% of 1000)
    exp = client.post(
        f"/api/v1/rooms/{room_id}/expenses",
        json={
            "title": "Shared House Party",
            "amount": 1000.0,
            "category": "Food & Dining",
            "split_type": "PERCENTAGE",
            "percentage_splits": {str(u1_id): 50, str(u2_id): 30, str(u3_id): 20},
            "payers": [
                {"user_id": u1_id, "paid_amount": 700.0},
                {"user_id": u2_id, "paid_amount": 300.0},
            ],
        },
        headers=h1,
    )
    assert exp.status_code == 201, exp.text
    exp_id = exp.json()["id"]
    assert len(exp.json()["payers"]) == 2

    # Balance check: u1 paid 700 share 500 (+200), u2 paid 300 share 300 (0), u3 paid 0 share 200 (-200)
    bal = client.get(f"/api/v1/rooms/{room_id}/balances", headers=h1).json()
    assert round(sum(m["net_balance"] for m in bal["member_balances"]), 2) == 0.0
    by_uid = {m["user_id"]: m for m in bal["member_balances"]}
    assert by_uid[u1_id]["net_balance"] == 200.0
    assert by_uid[u2_id]["net_balance"] == 0.0
    assert by_uid[u3_id]["net_balance"] == -200.0

    # Over-settlement prevented: u3 owes 200, cannot settle 500
    over = client.post(
        f"/api/v1/rooms/{room_id}/settle",
        json={"receiver_id": u1_id, "amount": 500.0},
        headers=h3,
    )
    assert over.status_code == 400

    # u2 owes 0 -> cannot settle
    zero_debt = client.post(
        f"/api/v1/rooms/{room_id}/settle",
        json={"receiver_id": u1_id, "amount": 50.0},
        headers=h2,
    )
    assert zero_debt.status_code == 400

    # u3 submits 100 partial settlement, then cancels it (PENDING -> CANCELLED)
    s1 = client.post(
        f"/api/v1/rooms/{room_id}/settle",
        json={"receiver_id": u1_id, "amount": 100.0, "payment_mode": "ONLINE_UPI", "payment_reference_id": "UTR123"},
        headers=h3,
    )
    assert s1.status_code == 201
    s1_id = s1.json()["id"]
    cancel = client.post(f"/api/v1/rooms/{room_id}/settlements/{s1_id}/cancel", headers=h3)
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "CANCELLED"

    # Cancelled settlement cannot be verified
    assert client.post(f"/api/v1/rooms/{room_id}/settlements/{s1_id}/verify", headers=h1).status_code == 400

    # Comments, history, attachment duplicate detection, disputes, duplicate expense
    assert client.post(
        f"/api/v1/rooms/{room_id}/expenses/{exp_id}/comments",
        json={"body": "Looks fair!"},
        headers=h2,
    ).status_code == 201
    assert len(client.get(f"/api/v1/rooms/{room_id}/expenses/{exp_id}/comments", headers=h1).json()) == 1
    assert len(client.get(f"/api/v1/rooms/{room_id}/expenses/{exp_id}/history", headers=h1).json()) >= 1

    fake_png = b"\x89PNG\r\n\x1a\n" + b"receipt-data"
    att = client.post(
        f"/api/v1/rooms/{room_id}/expenses/{exp_id}/attachments",
        files={"file": ("bill.png", fake_png, "image/png")},
        headers=h1,
    )
    assert att.status_code == 201

    dup_scan = client.post(
        "/api/v1/receipts/analyze",
        files={"file": ("bill.png", fake_png, "image/png")},
        data={"room_id": str(room_id)},
        headers=h1,
    )
    assert dup_scan.status_code == 200
    assert dup_scan.json()["duplicate_detected"] is True
    assert dup_scan.json()["duplicate_expense_id"] == exp_id

    disp = client.post(
        f"/api/v1/rooms/{room_id}/expenses/{exp_id}/disputes",
        json={"reason": "Should exclude drinks"},
        headers=h3,
    )
    assert disp.status_code == 201
    disp_id = disp.json()["id"]
    res_disp = client.post(
        f"/api/v1/rooms/{room_id}/expenses/{exp_id}/disputes/{disp_id}/resolve",
        json={"status": "RESOLVED", "resolution_notes": "Checked bill"},
        headers=h1,
    )
    assert res_disp.status_code == 200
    assert res_disp.json()["status"] == "RESOLVED"


def test_recurring_budgets_notifications_analytics_and_room_admin_flows(client: TestClient):
    u1_id, h1 = _reg(client, "r1@example.com", "r1_u", "Room Admin")
    u2_id, h2 = _reg(client, "r2@example.com", "r2_u", "Room Member")

    room_id = client.post("/api/v1/rooms", json={"name": "Tech Flat"}, headers=h1).json()["id"]
    inv = client.post(f"/api/v1/rooms/{room_id}/invite", json={"username_or_email": "r2_u"}, headers=h1).json()
    client.post(f"/api/v1/rooms/invitations/{inv['id']}/respond", json={"action": "ACCEPT"}, headers=h2)

    # Budget + utilization + history + member budget
    assert client.put(
        f"/api/v1/rooms/{room_id}/budget",
        json={"monthly_budget": 5000.0, "category_budgets": {"Utilities": 1000.0}},
        headers=h1,
    ).status_code == 200
    assert client.put(f"/api/v1/rooms/{room_id}/budget/member", json={"member_budget": 2000.0}, headers=h2).status_code == 200
    assert len(client.get(f"/api/v1/rooms/{room_id}/budget/history", headers=h1).json()) == 1

    # Recurring expense rule + idempotent run-due
    rec = client.post(
        f"/api/v1/rooms/{room_id}/recurring-expenses",
        json={"title": "Fiber WiFi", "amount": 1200.0, "category": "Utilities", "frequency": "MONTHLY"},
        headers=h1,
    )
    assert rec.status_code == 201
    rec_id = rec.json()["id"]

    run1 = client.post(f"/api/v1/rooms/{room_id}/recurring-expenses/run-due", headers=h1)
    assert run1.status_code == 200 and len(run1.json()) == 1
    # Running again immediately is idempotent -> 0 new expenses created
    run2 = client.post(f"/api/v1/rooms/{room_id}/recurring-expenses/run-due", headers=h1)
    assert run2.status_code == 200 and len(run2.json()) == 0

    assert client.post(f"/api/v1/rooms/{room_id}/recurring-expenses/{rec_id}/pause", headers=h1).json()["is_paused"] is True
    assert client.post(f"/api/v1/rooms/{room_id}/recurring-expenses/{rec_id}/resume", headers=h1).json()["is_paused"] is False

    util = client.get(f"/api/v1/rooms/{room_id}/budget/utilization", headers=h1).json()
    assert util["spent_this_month"] == 1200.0
    assert any("Utilities" in a for a in util["alerts"])

    # Analytics CSV & PDF exports + weekly report + activity log
    assert client.get(f"/api/v1/analytics/rooms/{room_id}/weekly", headers=h1).status_code == 200
    csv_resp = client.get(f"/api/v1/analytics/rooms/{room_id}/export/csv", headers=h1)
    assert csv_resp.status_code == 200 and "Fiber WiFi" in csv_resp.text
    pdf_resp = client.get(f"/api/v1/analytics/rooms/{room_id}/export/pdf", headers=h1)
    assert pdf_resp.status_code == 200 and pdf_resp.content.startswith(b"%PDF-1.4")

    activity = client.get(f"/api/v1/rooms/{room_id}/activity", headers=h1)
    assert activity.status_code == 200 and len(activity.json()) >= 2

    # Notifications preferences & device tokens
    assert client.get("/api/v1/notifications/preferences", headers=h1).status_code == 200
    assert client.put("/api/v1/notifications/preferences", json={"push_enabled": False}, headers=h1).json()["push_enabled"] is False
    dt = client.post("/api/v1/notifications/device-tokens", json={"token": "fcm-device-token-123456", "platform": "android"}, headers=h1)
    assert dt.status_code == 201
    assert client.delete("/api/v1/notifications/device-tokens?token=fcm-device-token-123456", headers=h1).status_code == 200

    # Room settings, role promotion, ownership transfer, archive/unarchive
    assert client.patch(f"/api/v1/rooms/{room_id}/settings", json={"currency": "USD"}, headers=h1).json()["currency"] == "USD"
    assert client.put(f"/api/v1/rooms/{room_id}/members/{u2_id}/role", json={"role": "ADMIN"}, headers=h1).json()["role"] == "ADMIN"
    assert client.post(f"/api/v1/rooms/{room_id}/transfer-ownership", json={"new_owner_id": u2_id}, headers=h1).json()["created_by_id"] == u2_id
    assert client.post(f"/api/v1/rooms/{room_id}/archive", headers=h2).json()["is_archived"] is True
    assert len(client.get("/api/v1/rooms", headers=h2).json()) == 0
    assert len(client.get("/api/v1/rooms?include_archived=true", headers=h2).json()) == 1
