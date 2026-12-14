"""Concurrency tests for simultaneous expenses, settlement approvals, and refresh token rotation."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.db.session import get_db
from app.main import app


def _reg(client: TestClient, email: str, username: str):
    r = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "username": username,
            "full_name": username.title(),
            "password": "RoomiePass1!",
        },
    )
    assert r.status_code == 201, r.text
    d = r.json()
    return d["user"]["id"], d["refresh_token"], {"Authorization": f"Bearer {d['access_token']}"}


def test_concurrent_settlement_verification_allows_only_one_winner(tmp_path: Path):
    db_file = tmp_path / "conc_settle.db"
    conc_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(bind=conc_engine)
    ConcSession = sessionmaker(autocommit=False, autoflush=False, bind=conc_engine)

    def override_get_db():
        db = ConcSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            u1_id, _, h1 = _reg(client, "c1@example.com", "c1_user")
            _u2_id, _, h2 = _reg(client, "c2@example.com", "c2_user")

            room_id = client.post("/api/v1/rooms", json={"name": "ConcRoom"}, headers=h1).json()["id"]
            inv = client.post(f"/api/v1/rooms/{room_id}/invite", json={"username_or_email": "c2_user"}, headers=h1).json()
            client.post(f"/api/v1/rooms/invitations/{inv['id']}/respond", json={"action": "ACCEPT"}, headers=h2)

            client.post(
                f"/api/v1/rooms/{room_id}/expenses",
                json={"title": "Dinner", "amount": 500.0, "category": "Food & Dining"},
                headers=h1,
            )
            settle_id = client.post(
                f"/api/v1/rooms/{room_id}/settle",
                json={"receiver_id": u1_id, "amount": 250.0},
                headers=h2,
            ).json()["id"]

            def verify_call():
                tc = TestClient(app)
                return tc.post(f"/api/v1/rooms/{room_id}/settlements/{settle_id}/verify", headers=h1).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                codes = list(pool.map(lambda _: verify_call(), range(2)))

            assert codes.count(200) == 1
            assert codes.count(400) == 1
    finally:
        app.dependency_overrides.clear()
        conc_engine.dispose()


def test_concurrent_refresh_token_rotation_prevents_double_issue(tmp_path: Path):
    db_file = tmp_path / "conc_refresh.db"
    conc_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(bind=conc_engine)
    ConcSession = sessionmaker(autocommit=False, autoflush=False, bind=conc_engine)

    def override_get_db():
        db = ConcSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            _uid, rt, _hdr = _reg(client, "cr@example.com", "cr_user")

            def refresh_call():
                tc = TestClient(app)
                return tc.post("/api/v1/auth/refresh", json={"refresh_token": rt}).status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                codes = list(pool.map(lambda _: refresh_call(), range(2)))

            assert codes.count(200) == 1
            assert codes.count(401) == 1
    finally:
        app.dependency_overrides.clear()
        conc_engine.dispose()


def test_simultaneous_expense_creation_preserves_zero_sum_balance(tmp_path: Path):
    db_file = tmp_path / "conc_expenses.db"
    conc_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    with conc_engine.connect() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL"))
        conn.execute(text("PRAGMA busy_timeout=30000"))

    Base.metadata.create_all(bind=conc_engine)
    ConcSession = sessionmaker(autocommit=False, autoflush=False, bind=conc_engine)

    def override_get_db():
        db = ConcSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            _u1_id, _, h1 = _reg(client, "ce1@example.com", "ce1_user")
            _u2_id, _, h2 = _reg(client, "ce2@example.com", "ce2_user")

            room_id = client.post("/api/v1/rooms", json={"name": "ConcExpRoom"}, headers=h1).json()["id"]
            inv = client.post(f"/api/v1/rooms/{room_id}/invite", json={"username_or_email": "ce2_user"}, headers=h1).json()
            client.post(f"/api/v1/rooms/invitations/{inv['id']}/respond", json={"action": "ACCEPT"}, headers=h2)

            def add_exp(i: int):
                hdr = h1 if i % 2 == 0 else h2
                tc = TestClient(app)
                return tc.post(
                    f"/api/v1/rooms/{room_id}/expenses",
                    json={"title": f"Item {i}", "amount": 100.0, "category": "Groceries"},
                    headers=hdr,
                ).status_code

            with ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(add_exp, range(6)))

            assert all(c == 201 for c in codes)
            bal = client.get(f"/api/v1/rooms/{room_id}/balances", headers=h1).json()
            assert bal["total_room_expenses"] == 600.0
            assert round(sum(m["net_balance"] for m in bal["member_balances"]), 2) == 0.0
    finally:
        app.dependency_overrides.clear()
        conc_engine.dispose()
