"""Integration tests for rooms, Decimal expense splits, pagination, notifications, and analytics."""

from fastapi.testclient import TestClient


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


def test_decimal_split_zero_sum_pagination_notifications_and_analytics(client: TestClient):
    u1_id, h1 = _reg(client, "alice@example.com", "alice_1", "Alice A")
    u2_id, h2 = _reg(client, "bob@example.com", "bob_1", "Bob B")
    u3_id, h3 = _reg(client, "carol@example.com", "carol_1", "Carol C")

    room = client.post(
        "/api/rooms",
        json={"name": "Apt 101", "monthly_budget": 10000.0},
        headers=h1,
    )
    assert room.status_code == 201
    room_id = room.json()["id"]

    for uname, hdr in (("bob_1", h2), ("carol_1", h3)):
        inv = client.post(f"/api/rooms/{room_id}/invite", json={"username_or_email": uname}, headers=h1)
        assert inv.status_code == 200
        mid = inv.json()["id"]
        assert client.post(
            f"/api/rooms/invitations/{mid}/respond",
            json={"action": "ACCEPT"},
            headers=hdr,
        ).status_code == 200

    # Add 100.00 split among 3 people -> must sum exactly to 100.00 (33.34 + 33.33 + 33.33)
    exp1 = client.post(
        f"/api/rooms/{room_id}/expenses",
        json={"title": "Dinner", "amount": 100.0, "category": "Food & Dining"},
        headers=h1,
    )
    assert exp1.status_code == 201
    shares = sorted(s["share_amount"] for s in exp1.json()["splits"])
    assert shares == [33.33, 33.33, 33.34]
    assert round(sum(shares), 2) == 100.0

    # Add two more expenses to test pagination and analytics
    for title, amt, cat in (("Milk", 60.0, "Groceries"), ("WiFi", 900.0, "Utilities")):
        assert (
            client.post(
                f"/api/rooms/{room_id}/expenses",
                json={"title": title, "amount": amt, "category": cat},
                headers=h2,
            ).status_code
            == 201
        )

    page1 = client.get(f"/api/rooms/{room_id}/expenses?limit=2&offset=0", headers=h1)
    page2 = client.get(f"/api/rooms/{room_id}/expenses?limit=2&offset=2", headers=h1)
    assert page1.status_code == 200 and len(page1.json()) == 2
    assert page2.status_code == 200 and len(page2.json()) == 1

    # Balance invariant: sum of net_balance across all members == 0
    bal = client.get(f"/api/rooms/{room_id}/balances", headers=h1)
    assert bal.status_code == 200
    net_sum = sum(m["net_balance"] for m in bal.json()["member_balances"])
    assert round(net_sum, 2) == 0.0

    # Analytics summary endpoint
    analytics = client.get(f"/api/analytics/rooms/{room_id}/summary", headers=h1)
    assert analytics.status_code == 200
    adata = analytics.json()
    assert adata["total_spent"] == 1060.0
    assert adata["expense_count"] == 3
    assert adata["monthly_budget"] == 10000.0
    assert len(adata["categories"]) == 3

    # Settlement + unified notifications feed
    settle = client.post(
        f"/api/rooms/{room_id}/settle",
        json={"receiver_id": u2_id, "amount": 50.0, "payment_mode": "ONLINE_UPI"},
        headers=h3,
    )
    assert settle.status_code == 201
    feed = client.get("/api/notifications", headers=h2)
    assert feed.status_code == 200
    assert feed.json()["total_unread"] == 1
    assert len(feed.json()["pending_settlements"]) == 1
