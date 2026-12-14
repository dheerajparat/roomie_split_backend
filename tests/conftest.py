"""Shared pytest configuration, isolated in-memory DB, and auth fixtures."""

import os

# Isolate tests completely from .env production/local PostgreSQL databases.
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SECRET_KEY"] = "test-secret-key-for-roomie-split-suite-32bytes"
os.environ["ENVIRONMENT"] = "development"
os.environ["RATE_LIMIT_ENABLED"] = "true"
os.environ["GEMINI_API_KEY"] = ""
os.environ["ADMIN_EMAILS"] = ""

import pytest
from fastapi.testclient import TestClient

from app.core.security import brute_force_protector, rate_limiter
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.main import app

assert "sqlite" in str(engine.url), "Tests must never run against a non-SQLite database!"


@pytest.fixture(scope="function", autouse=True)
def clean_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    rate_limiter.reset()
    brute_force_protector.reset()
    yield
    rate_limiter.reset()
    brute_force_protector.reset()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture()
def db_session():
    with SessionLocal() as db:
        yield db
