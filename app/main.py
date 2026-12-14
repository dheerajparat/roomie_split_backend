"""FastAPI application entrypoint, middleware, and versioned router composition."""

from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import app.models  # noqa: F401 - Ensure all SQLAlchemy models are registered
from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware, SecurityHeadersMiddleware
from app.db.base import Base
from app.db.migrations_runner import run_startup_migrations
from app.db.session import check_db_connection, engine
from app.modules.ai.router import router as ai_router
from app.modules.analytics.router import router as analytics_router
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.balances.router import router as balances_router
from app.modules.budgets.router import router as budgets_router
from app.modules.expenses.router import router as expenses_router
from app.modules.notifications.router import router as notifications_router
from app.modules.receipts.router import router as receipts_router
from app.modules.rooms.router import router as rooms_router
from app.modules.settlements.router import router as settlements_router
from app.modules.users.router import router as users_router

configure_logging()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if engine.dialect.name == "postgresql" and settings.AUTO_RUN_MIGRATIONS:
        run_startup_migrations()
    elif not settings.is_production and engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    lifespan=lifespan,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    docs_url="/docs" if not settings.is_production else None,
    redoc_url="/redoc" if not settings.is_production else None,
)

register_exception_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=settings.cors_allow_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Request-ID"],
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestContextMiddleware)


def _mount_domain_routers(prefix: str, *, include_in_schema: bool = True) -> None:
    api_router = APIRouter(prefix=prefix, include_in_schema=include_in_schema)
    api_router.include_router(auth_router)
    api_router.include_router(users_router)
    api_router.include_router(notifications_router)
    api_router.include_router(rooms_router)
    api_router.include_router(budgets_router)
    api_router.include_router(expenses_router)
    api_router.include_router(balances_router)
    api_router.include_router(settlements_router)
    api_router.include_router(analytics_router)
    api_router.include_router(receipts_router)
    api_router.include_router(ai_router)
    api_router.include_router(audit_router)
    app.include_router(api_router)


# Legacy mobile-compatible prefix (/api) + canonical versioned prefix (/api/v1)
_mount_domain_routers(settings.API_V1_STR, include_in_schema=True)
_mount_domain_routers("/api/v1", include_in_schema=True)


@app.get("/health")
def health_check():
    return {"status": "healthy", "service": settings.PROJECT_NAME}


@app.get("/health/ready")
def readiness_check():
    if not check_db_connection():
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unready", "database": "unavailable"},
        )
    return {"status": "ready", "database": "ok"}


@app.get("/")
def root():
    return {
        "message": "Welcome to RoomieSplit API",
        "version": settings.VERSION,
        "api_v1": "/api/v1",
    }
