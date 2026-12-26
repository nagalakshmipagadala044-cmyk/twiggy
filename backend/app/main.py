"""FastAPI application entrypoint for Twiggy Genie."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.auth.router import router as auth_router
from app.cart.router import router as cart_router
from app.catalog.router import router as catalog_router
from app.config import get_settings
from app.db.session import dispose_engine, get_engine
from app.errors import error_response, register_exception_handlers
from app.eval_tokens import router as eval_router
from app.orders.router import confirmations_router, router as orders_router
from app.profile.router import router as profile_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Release pooled database connections on shutdown."""
    try:
        yield
    finally:
        dispose_engine()


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()
    app = FastAPI(title="Twiggy Genie API", lifespan=lifespan)
    register_exception_handlers(app)

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials="*" not in settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.include_router(auth_router)
    app.include_router(cart_router)
    app.include_router(catalog_router)
    app.include_router(profile_router)
    app.include_router(eval_router)
    app.include_router(orders_router)
    app.include_router(confirmations_router)

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        return {"service": "Twiggy Genie API", "status": "ok", "docs": "/docs"}

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", response_model=None)
    def readyz() -> dict[str, str] | JSONResponse:
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except (SQLAlchemyError, RuntimeError, OSError):
            return error_response(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="service_unavailable",
                message="Database is unreachable",
            )
        return {"status": "ok"}

    return app


app = create_app()
