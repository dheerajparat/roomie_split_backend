from datetime import datetime
from pydantic import BaseModel, EmailStr, ConfigDict, field_validator
from typing import Optional
from app.core.security import MAX_BCRYPT_PASSWORD_BYTES

class UserBase(BaseModel):
    email: EmailStr
    username: str
    full_name: str

class UserCreate(UserBase):
    password: str

    @field_validator("password")
    @classmethod
    def validate_bcrypt_password_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
            raise ValueError("Password cannot be longer than 72 bytes.")
        return value

class UserLogin(BaseModel):
    username_or_email: str
    password: str

class ForgotPasswordRequest(BaseModel):
    email: EmailStr

class ForgotPasswordResponse(BaseModel):
    message: str

class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


    @field_validator("new_password")
    @classmethod
    def validate_bcrypt_password_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
            raise ValueError("Password cannot be longer than 72 bytes.")
        return value

class DirectResetPasswordRequest(BaseModel):
    username_or_email: str
    new_password: str
    master_password: str

    @field_validator("new_password")
    @classmethod
    def validate_bcrypt_password_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
            raise ValueError("Password cannot be longer than 72 bytes.")
        return value

class MessageResponse(BaseModel):
    message: str

class UserOut(UserBase):
    id: int
    upi_id: Optional[str] = None
    phone_number: Optional[str] = None
    upi_verified: bool = False
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UpiProfileUpdate(BaseModel):
    upi_id: Optional[str] = None
    phone_number: Optional[str] = None


class UpiVerifyRequest(BaseModel):
    upi_id: str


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

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut

class TokenData(BaseModel):
    user_id: Optional[int] = None
