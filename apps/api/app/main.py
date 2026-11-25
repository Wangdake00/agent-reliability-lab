"""FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from agentlab.config import get_settings
from agentlab.utils import setup_logging

from .db import close_engine
from .api.v1.routes import router as api_v1_router
from .core.errors import register_exception_handlers


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging("DEBUG" if settings.debug else "INFO")
    yield
    await close_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        description=(
            "AgentLab — AI Agent Reliability Evaluation and Fault Injection Platform. "
            "API reference for agents, test suites, experiments, runs and reports."
        ),
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Unified error → business-code envelope mapping
    register_exception_handlers(app)

    # Root / health-check
    @app.get("/", tags=["root"])
    async def root() -> dict[str, str]:
        return {
            "app": settings.app_name,
            "version": "0.1.0",
            "env": settings.app_env,
        }

    @app.get("/health", tags=["root"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    # Mount versioned API
    app.include_router(api_v1_router, prefix=settings.api_prefix)

    return app


app = create_app()
