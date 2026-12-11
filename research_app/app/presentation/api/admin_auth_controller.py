"""Admin login (11 Dec 2026): separate admin accounts, their own cookie. The rules are in services/admin_auth.py.

    POST /api/admin/auth/login    email + password -> the admin cookie (path /api/admin, SameSite=strict)
    POST /api/admin/auth/logout   end the admin session, remove the cookie
    GET  /api/admin/auth/me       the logged-in admin, or 401 (the admin panel calls this on start)
"""

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.dependencies import get_admin_auth_service, require_admin_id
from app.domain.schemas import AdminMe
from app.presentation.api.auth_controller import client_ip
from app.services.admin_auth import AdminAuthService
from app.services.auth_service import MAX_PASSWORD

ADMIN_COOKIE_PATH = "/api/admin"          # the browser sends the admin cookie nowhere else

router = APIRouter(prefix="/api/admin/auth", tags=["admin"])


class AdminCredentials(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=MAX_PASSWORD)


@router.post("/login", response_model=AdminMe)
async def login(body: AdminCredentials, request: Request, response: Response,
                auth: AdminAuthService = Depends(get_admin_auth_service)) -> AdminMe:
    """401 "wrong email or password" for every failure; 429 + Retry-After after too many attempts."""
    token, me = await auth.login(body.email, body.password, client_ip(request))
    s = get_settings()
    response.set_cookie(s.admin_cookie_name, token, max_age=s.admin_session_hours * 3600, httponly=True,
                        secure=s.cookie_secure, samesite="strict", path=ADMIN_COOKIE_PATH)
    return me


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response,
                 auth: AdminAuthService = Depends(get_admin_auth_service)) -> None:
    name = get_settings().admin_cookie_name
    await auth.logout(request.cookies.get(name))
    response.delete_cookie(name, path=ADMIN_COOKIE_PATH)


@router.get("/me", response_model=AdminMe)
async def me(admin_id: int = Depends(require_admin_id),
             auth: AdminAuthService = Depends(get_admin_auth_service)) -> AdminMe:
    return await auth.me(admin_id)
