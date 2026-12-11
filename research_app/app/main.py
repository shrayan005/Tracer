"""
Web entry point.

Run (in WSL, from research_app/), each in its own terminal:
    WATCHFILES_FORCE_POLLING=true uvicorn app.main:app --port 8010 --reload
    arq app.worker.WorkerSettings          # main worker: research, analyze, prepare, draft jobs
    arq app.worker.UploadWorkerSettings    # upload worker: PDF uploads + OCR
Then open http://localhost:8010/docs (every endpoint, try them in the browser)
MCP clients connect to http://localhost:8010/mcp and log in through OAuth (docs/mcp_server.md).

Port 8010 because another app on this machine already uses 8000.
WATCHFILES_FORCE_POLLING: WSL can't see file-change events from the Windows drive,
so --reload must poll for changes.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.common.logging import setup_logging
from app.config import get_settings
from app.dependencies import close_resources, get_rate_limiter
from app.domain.errors import (AuthError, ConflictError, EmailError, FileTooLargeError, ForbiddenError,
                               InvalidInputError, NotFoundError, NotReadyError, TooManyAttemptsError)
from app.presentation.api import (admin_auth_controller, admin_controller, ask_controller, auth_controller,
                                  connected_apps_controller, documents_controller, drafts_controller, health_controller,
                                  jobs_controller, topics_controller, uploads_controller)
from app.presentation.public_gate import PublicGate


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Code before `yield` runs when the server starts; after `yield`, when it stops."""
    mcp = getattr(app.state, "mcp", None)
    try:
        if mcp is None:
            yield
        else:
            async with mcp.session_manager.run():   # MCP over HTTP: open sessions live inside this (3 Dec 2026)
                yield
    finally:
        await close_resources()      # close database and Redis connections cleanly on shutdown


def add_mcp(app: FastAPI) -> None:
    """MCP over streamable HTTP at /mcp (3 Dec 2026): the same tools as `python -m app.mcp_server`, for any
    MCP client that logs in through OAuth (the browser opens Tracer's login + "Allow?" page). Same process as
    the web API, so the same database pool; the session manager runs in the lifespan above."""
    from app.dependencies import get_oauth_provider
    from app.mcp_server import build_http_app
    from app.presentation.api import oauth_controller
    settings = get_settings()
    mcp_app, server = build_http_app(get_oauth_provider(), base_url=settings.public_base_url,
                                     research_tool=settings.mcp_start_research, ask_tool=settings.mcp_ask)
    app.include_router(oauth_controller.router)               # the login + "Allow?" page
    app.state.mcp = server
    # /mcp, /.well-known/..., /authorize, /token, /register, /revoke: each path goes to the SDK's app as a whole
    # (an ASGI app: every method), which routes it and runs its auth middleware
    for route in mcp_app.routes:
        app.add_route(route.path, mcp_app, include_in_schema=False)


def add_error_handlers(app: FastAPI) -> None:
    """Service errors -> HTTP status, the same for every endpoint. Another user's topic or job raises
    the same NotFoundError as a missing one, so the 404 reveals nothing about other users."""
    def handler(code: int):
        async def respond(_request: Request, error: Exception) -> JSONResponse:
            return JSONResponse(status_code=code, content={"detail": str(error)})
        return respond

    # NotReadyError is a NotFoundError, but its own handler wins (handlers are matched by the exact class first)
    app.add_exception_handler(NotReadyError, handler(status.HTTP_409_CONFLICT))
    app.add_exception_handler(NotFoundError, handler(status.HTTP_404_NOT_FOUND))
    app.add_exception_handler(ConflictError, handler(status.HTTP_409_CONFLICT))
    app.add_exception_handler(AuthError, handler(status.HTTP_401_UNAUTHORIZED))
    app.add_exception_handler(ForbiddenError, handler(status.HTTP_403_FORBIDDEN))
    app.add_exception_handler(InvalidInputError, handler(status.HTTP_400_BAD_REQUEST))
    app.add_exception_handler(FileTooLargeError, handler(status.HTTP_413_CONTENT_TOO_LARGE))
    app.add_exception_handler(EmailError, handler(status.HTTP_503_SERVICE_UNAVAILABLE))

    async def too_many(_request: Request, error: TooManyAttemptsError) -> JSONResponse:
        return JSONResponse(status_code=status.HTTP_429_TOO_MANY_REQUESTS, content={"detail": str(error)},
                            headers={"Retry-After": str(error.retry_after)})
    app.add_exception_handler(TooManyAttemptsError, too_many)


def create_app() -> FastAPI:
    setup_logging(get_settings().log_level)
    app = FastAPI(title="Research Paper Assistant", version="0.4.0", lifespan=lifespan)
    add_error_handlers(app)
    app.include_router(health_controller.router)
    app.include_router(auth_controller.router)
    app.include_router(jobs_controller.router)
    app.include_router(topics_controller.router)
    app.include_router(ask_controller.router)
    app.include_router(uploads_controller.router)
    app.include_router(drafts_controller.router)
    app.include_router(documents_controller.router)
    app.include_router(connected_apps_controller.router)
    app.include_router(admin_auth_controller.router)
    app.include_router(admin_controller.router)
    if get_settings().mcp_http_enabled:
        add_mcp(app)
    # through a public tunnel (ngrok) only MCP + the OAuth login are reachable; from this machine (and from the
    # deployed domain in PUBLIC_HOSTS), everything
    app.add_middleware(PublicGate, limiter_factory=get_rate_limiter,
                       full_hosts=frozenset(get_settings().public_hosts))
    return app


app = create_app()
