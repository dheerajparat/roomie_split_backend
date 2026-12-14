"""Reusable pagination parameters and response container."""

from typing import Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel

T = TypeVar("T")

DEFAULT_PAGE_LIMIT = 100
MAX_PAGE_LIMIT = 200


class PaginationParams:
    """Optional offset/limit pagination dependency."""

    def __init__(
        self,
        limit: int | None = Query(default=None, ge=1, le=MAX_PAGE_LIMIT),
        offset: int = Query(default=0, ge=0),
    ) -> None:
        self.limit = limit
        self.offset = offset


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int
