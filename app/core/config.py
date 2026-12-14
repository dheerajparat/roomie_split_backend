"""Application configuration backed by environment variables."""

from pathlib import Path
from typing import Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent
ROOT_DIR = BASE_DIR.parent


class Settings(BaseSettings):
    PROJECT_NAME: str = "RoomieSplit API"
    VERSION: str = "2.0.0"
    API_V1_STR: str = "/api"
    ENVIRONMENT: str = "development"

    # Required in .env. Generate with: openssl rand -hex 32
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # PostgreSQL Database
    POSTGRES_USER: str = "parat"
    POSTGRES_PASSWORD: str = ""
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5433
    POSTGRES_DB: str = "roomie_db"

    # Full connection string (can be overridden in .env)
    DATABASE_URL: Optional[str] = None
    AUTO_RUN_MIGRATIONS: bool = True

    # Server Host & Port
    BACKEND_HOST: str = "0.0.0.0"
    BACKEND_PORT: int = 8000
    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:8080,http://127.0.0.1:3000"

    # Password reset & email verification
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 10
    EMAIL_VERIFICATION_TOKEN_EXPIRE_HOURS: int = 24
    PASSWORD_RESET_WEB_URL: str = (
        "http://localhost:8000/api/auth/forgetpassword"
    )
    EMAIL_VERIFICATION_WEB_URL: Optional[str] = None

    # Optional comma-separated bootstrap admin emails (configured via env only; never hardcoded)
    ADMIN_EMAILS: str = ""

    # Rate limiting & brute-force protection
    RATE_LIMIT_ENABLED: bool = True
    AUTH_RATE_LIMIT_REQUESTS: int = 20
    AUTH_RATE_LIMIT_WINDOW_SECONDS: int = 60
    AI_RATE_LIMIT_REQUESTS: int = 30
    AI_RATE_LIMIT_WINDOW_SECONDS: int = 60
    LOGIN_MAX_FAILED_ATTEMPTS: int = 5
    LOGIN_LOCKOUT_SECONDS: int = 300

    # Logging
    LOG_LEVEL: str = "INFO"

    # Optional SMTP configuration for transactional emails
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM_EMAIL: Optional[str] = None
    SMTP_USE_TLS: bool = True
    SMTP_TIMEOUT_SECONDS: int = 10

    # Brevo (recommended for cloud deployments)
    BREVO_API_KEY: Optional[str] = None
    BREVO_FROM_EMAIL: Optional[str] = None
    BREVO_SENDER_EMAIL: Optional[str] = None

    # Resend
    RESEND_API_KEY: Optional[str] = None
    RESEND_FROM_EMAIL: Optional[str] = None

    # Receipt AI & Chat AI
    AI_PROVIDER: str = "auto"
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-2.5-flash-lite"
    GEMINI_TIMEOUT_SECONDS: int = 45
    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434"
    OLLAMA_MODEL: str = "qwen2.5vl:3b"
    OLLAMA_TIMEOUT_SECONDS: int = 4
    OCR_ENABLED: bool = True
    AI_MAX_UPLOAD_MB: int = 10

    model_config = SettingsConfigDict(
        env_file=[
            str(BASE_DIR / ".env"),
            str(ROOT_DIR / ".env"),
        ],
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    @field_validator("SECRET_KEY")
    @classmethod
    def validate_secret_key(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 16:
            raise ValueError("SECRET_KEY must be at least 16 characters.")
        return cleaned

    def model_post_init(self, __context) -> None:
        if not self.DATABASE_URL:
            auth = f"{self.POSTGRES_USER}"
            if self.POSTGRES_PASSWORD:
                auth += f":{self.POSTGRES_PASSWORD}"
            self.DATABASE_URL = (
                f"postgresql://{auth}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.strip().lower() in {"prod", "production"}

    @property
    def cors_origins_list(self) -> list[str]:
        raw = self.CORS_ORIGINS.strip()
        if raw == "*":
            return [] if self.is_production else ["*"]
        return [
            origin.strip()
            for origin in self.CORS_ORIGINS.split(",")
            if origin.strip() and origin.strip() != "*"
        ]

    @property
    def cors_allow_credentials(self) -> bool:
        origins = self.cors_origins_list
        return bool(origins) and "*" not in origins

    @property
    def admin_emails_list(self) -> list[str]:
        return [e.strip().lower() for e in self.ADMIN_EMAILS.split(",") if e.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return max(1, self.AI_MAX_UPLOAD_MB) * 1024 * 1024


settings = Settings()
