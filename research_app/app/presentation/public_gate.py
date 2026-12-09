"""
The public door (3 Dec 2026). With a tunnel (ngrok) the internet can reach this server, but it should only reach
what claude.ai / ChatGPT need: MCP and the OAuth login. Everything else (the web API, /docs, file downloads) stays
for this machine only.

How it tells them apart: the Host header. A tunnel sends ITS public name (abc.ngrok-free.app); a request from this
machine says localhost / 127.0.0.1. The tunnel routes by that name, so a visitor from the internet can't pretend to
be "localhost" through it. (uvicorn listens on 127.0.0.1 only, so nothing else reaches it at all.)

    local host     everything, as before
    any other      /mcp, /.well-known/oauth-*, /authorize, /token, /register, /revoke, /oauth/*  -> on
                   anything else                                                                -> 404
                   POST /register: at most REGISTRATIONS_PER_HOUR new apps per IP (each one is a database row)

A plain ASGI middleware, not FastAPI's BaseHTTPMiddleware: /mcp answers with streams (SSE), passed through untouched.
"""

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.common.logging import get_logger

log = get_logger(__name__)

# "test" / "testserver": the names test clients use (httpx base_url, Starlette's TestClient). Never a public
# address: a tunnel or proxy always sends its own public name.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "test", "testserver"}
PUBLIC_EXACT = {"/mcp", "/authorize", "/token", "/register", "/revoke"}
PUBLIC_PREFIXES = ("/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource", "/oauth/")
REGISTRATIONS_PER_HOUR = 10


def host_name(host: str) -> str:
    """'abc.ngrok-free.app' from 'abc.ngrok-free.app:443', '::1' from '[::1]:8010'."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def is_public_path(path: str) -> bool:
    return path in PUBLIC_EXACT or path.startswith(PUBLIC_PREFIXES)


class PublicGate:
    def __init__(self, app: ASGIApp, redis_factory=None, full_hosts: frozenset[str] = frozenset()):
        self.app = app
        self.redis_factory = redis_factory          # () -> Redis; None: no /register limit (tests)
        # a deployed domain (settings.public_hosts): the whole app, like localhost; logins still guard the API
        self.full_hosts = LOCAL_HOSTS | {host_name(h) for h in full_hosts}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)              # lifespan
        headers = dict(scope.get("headers") or [])
        host = host_name(headers.get(b"host", b"").decode("latin-1"))
        if host in self.full_hosts:
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if not is_public_path(path):
            return await PlainTextResponse("Not found", status_code=404)(scope, receive, send)
        if path == "/register" and scope.get("method") == "POST" and await self.too_many_registrations(scope):
            log.warning("public /register refused: too many from %s", client_host(scope))
            return await PlainTextResponse("Too many app registrations from your address. Try again later.",
                                           status_code=429, headers={"Retry-After": "3600"})(scope, receive, send)
        return await self.app(scope, receive, send)

    async def too_many_registrations(self, scope: Scope) -> bool:
        if self.redis_factory is None:
            return False
        redis = self.redis_factory()
        key = f"oauth-register-ip:{client_host(scope)}"
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, 3600)
        return count > REGISTRATIONS_PER_HOUR


def client_host(scope: Scope) -> str:
    """The caller's IP (the real one when uvicorn runs with --proxy-headers behind the tunnel: see start.sh)."""
    client = scope.get("client")
    return client[0] if client else "unknown"
