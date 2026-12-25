"""FastAPI application factory for Twiggy Genie (Phase 2 scope)."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.routing import Route

from app.api import auth, cart, catalog, chat, eval as eval_router, health, orders, profile
from app.config import get_settings
from app.core.errors import AppError
from app.mcp_server.server import build_authenticated_mcp_endpoint


def create_app() -> FastAPI:
    """Create and configure the FastAPI application with mounted /mcp Streamable HTTP."""
    settings = get_settings()
    mcp_server, mcp_endpoint = build_authenticated_mcp_endpoint()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(
        title="Twiggy Genie API",
        version="0.6.0",
        description="Commerce REST API, Remote MCP Server (/mcp), and Gemini Genie Chat API (Phase 6).",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id"],
    )

    @app.exception_handler(AppError)
    async def handle_app_error(_request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                }
            },
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request, exc: RequestValidationError) -> JSONResponse:
        # Strip input values for sensitive fields so passwords are never echoed in errors.
        sanitized = []
        for err in exc.errors():
            loc = err.get("loc", ())
            item = {"loc": list(loc), "msg": err.get("msg"), "type": err.get("type")}
            sanitized.append(item)
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed.",
                    "details": {"fields": sanitized},
                }
            },
        )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(profile.router)
    app.include_router(catalog.router)
    app.include_router(cart.router)
    app.include_router(orders.router)
    app.include_router(chat.router)
    app.include_router(eval_router.router)

    # Mount Streamable HTTP MCP server at exact path /mcp (no trailing-slash redirect).
    app.router.routes.append(
        Route("/mcp", endpoint=mcp_endpoint, methods=["GET", "POST", "DELETE"])
    )

    return app


app = create_app()
