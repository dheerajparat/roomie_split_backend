"""Pydantic schemas for the users module."""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.shared.validators import normalize_full_name


class UserBase(BaseModel):
    email: EmailStr
    username: str
    full_name: str


class UserOut(UserBase):
    id: int
    upi_id: Optional[str] = None
    phone_number: Optional[str] = None
    upi_verified: bool = False
    is_active: bool = True
    email_verified: bool = False
    role: str = "user"
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UserProfileUpdate(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=255)

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return normalize_full_name(value)


class UpiProfileUpdate(BaseModel):
    upi_id: Optional[str] = Field(default=None, max_length=100)
    phone_number: Optional[str] = Field(default=None, max_length=20)


class UpiVerifyRequest(BaseModel):
    upi_id: str = Field(..., min_length=3, max_length=100)


class UpiVerifyResponse(BaseModel):
    valid: bool
    verified: bool
    upi_id: str
    psp_name: Optional[str] = None
    message: str


class UpiLookupResponse(BaseModel):
    found: bool
    upi_id: Optional[str] = None
    upi_verified: bool = False
    full_name: Optional[str] = None
    psp_name: Optional[str] = None
    message: str


class AccountDeleteRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=128)
