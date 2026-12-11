"""The admin panel (11 Dec 2026): HTTP in, AdminService call, HTTP out. Every route depends on require_admin_id:
the ADMIN cookie of a separate admin account (admin_auth_controller.py logs in), else 401. A research user's session
never reaches these routes. Make an admin on the server: `python -m app.cli admin create EMAIL`.

    GET    /api/admin/overview                  providers, budgets, today's spend per purpose, counts
    GET    /api/admin/usage?days=14             calls, tokens and dollars per UTC day and provider
    GET    /api/admin/spend?days=7              spend per purpose and provider over the last days
    GET    /api/admin/costs?days=30             what one action typically costs in tokens; a research run's steps
    POST   /api/admin/llm/unblock               forget a circuit-breaker block (one provider, or all)
    GET    /api/admin/users                     every account with today's use
    GET    /api/admin/users/{id}                one user: latest jobs, connected apps, providers today
    PATCH  /api/admin/users/{id}                lock / unlock
    POST   /api/admin/users/{id}/logout         sign the user out of every browser
    DELETE /api/admin/users/{id}/apps/{client}  disconnect one of the user's MCP apps
    GET    /api/admin/jobs?status=&user_id=     every user's jobs, newest first
    GET    /api/admin/jobs/{id}/timeline        where any job spent its time
    POST   /api/admin/jobs/{id}/retry           start a failed job again, as its owner
    GET    /api/admin/actions                   the admin log
"""

from typing import Literal

from fastapi import APIRouter, Depends, Path, Query, status

from app.dependencies import get_admin_service, require_admin_id
from app.domain.schemas import (ActionCosts, AdminActionInfo, AdminJob, AdminOverview, AdminUser, AdminUserDetail,
                                AdminUserUpdate, DayUsage, JobTimeline, ProviderStatus, PurposeSpend, UnblockRequest)
from app.services.admin_service import AdminService

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin_id)])


@router.get("/overview", response_model=AdminOverview)
async def overview(admin: AdminService = Depends(get_admin_service)) -> AdminOverview:
    """Today (UTC): each LLM provider (ok or blocked), the daily budgets, spend per purpose, users and jobs.
    Reads Redis and llm_calls only: no LLM call."""
    return await admin.overview()


@router.get("/usage", response_model=list[DayUsage])
async def usage(days: int = Query(14, ge=1, le=90),
                admin: AdminService = Depends(get_admin_service)) -> list[DayUsage]:
    return await admin.usage_by_day(days)


@router.get("/spend", response_model=list[PurposeSpend])
async def spend(days: int = Query(1, ge=1, le=90),
                admin: AdminService = Depends(get_admin_service)) -> list[PurposeSpend]:
    return await admin.spend(days)


@router.get("/costs", response_model=ActionCosts)
async def costs(days: int = Query(30, ge=1, le=90),
                admin: AdminService = Depends(get_admin_service)) -> ActionCosts:
    """What one action (a research run, a draft stage, an Ask question, ...) typically costs in tokens over the
    last `days` UTC days, and where a research run's tokens go. Reads llm_calls and jobs only."""
    return await admin.action_costs(days)


@router.post("/llm/unblock", response_model=list[ProviderStatus])
async def unblock(body: UnblockRequest, admin_id: int = Depends(require_admin_id),
                  admin: AdminService = Depends(get_admin_service)) -> list[ProviderStatus]:
    """409 if the circuit breaker is off; 404 for an unknown provider. Answers with every provider's new state."""
    return await admin.unblock(admin_id, body.provider)


@router.get("/users", response_model=list[AdminUser])
async def users(admin: AdminService = Depends(get_admin_service)) -> list[AdminUser]:
    return await admin.users()


@router.get("/users/{user_id}", response_model=AdminUserDetail)
async def user_detail(user_id: int, admin: AdminService = Depends(get_admin_service)) -> AdminUserDetail:
    return await admin.user_detail(user_id)


@router.patch("/users/{user_id}", response_model=AdminUser)
async def update_user(user_id: int, change: AdminUserUpdate, admin_id: int = Depends(require_admin_id),
                      admin: AdminService = Depends(get_admin_service)) -> AdminUser:
    """Locking stops the user's sessions, API calls and MCP apps at once."""
    return await admin.set_active(admin_id, user_id, change.is_active)


@router.post("/users/{user_id}/logout", status_code=status.HTTP_204_NO_CONTENT)
async def end_sessions(user_id: int, admin_id: int = Depends(require_admin_id),
                       admin: AdminService = Depends(get_admin_service)) -> None:
    await admin.end_sessions(admin_id, user_id)


@router.delete("/users/{user_id}/apps/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_app(user_id: int, client_id: str = Path(max_length=64),
                         admin_id: int = Depends(require_admin_id),
                         admin: AdminService = Depends(get_admin_service)) -> None:
    """404 if that app isn't connected to this user."""
    await admin.disconnect_app(admin_id, user_id, client_id)


@router.get("/jobs", response_model=list[AdminJob])
async def jobs(job_status: Literal["queued", "running", "done", "failed"] | None = Query(None, alias="status"),
               user_id: int | None = Query(None), limit: int = Query(50, ge=1, le=200),
               admin: AdminService = Depends(get_admin_service)) -> list[AdminJob]:
    return await admin.list_jobs(job_status, limit, user_id)


@router.get("/jobs/{job_id}/timeline", response_model=JobTimeline)
async def job_timeline(job_id: int, admin: AdminService = Depends(get_admin_service)) -> JobTimeline:
    return await admin.job_timeline(job_id)


@router.post("/jobs/{job_id}/retry", response_model=AdminJob, status_code=status.HTTP_202_ACCEPTED)
async def retry_job(job_id: int, admin_id: int = Depends(require_admin_id),
                    admin: AdminService = Depends(get_admin_service)) -> AdminJob:
    """409 unless the job failed (or the owner already has a research running); 429 if the owner's budget is used."""
    return await admin.retry_job(admin_id, job_id)


@router.get("/actions", response_model=list[AdminActionInfo])
async def actions(limit: int = Query(100, ge=1, le=500),
                  admin: AdminService = Depends(get_admin_service)) -> list[AdminActionInfo]:
    return await admin.actions(limit)
