"""SQLAlchemy 2.x DeclarativeBase definition."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Shared declarative base for all RoomieSplit ORM models."""
