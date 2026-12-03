"""Connected apps (3 Dec 2026): the MCP clients that logged in to your account through OAuth, and a way to cut
one off. The web page for `python -m app.cli oauth list / revoke`.

    GET    /api/connected-apps               the apps that can still act as you
    DELETE /api/connected-apps/{client_id}   disconnect it: every token it holds stops at once (its next call
                                             gets 401 and it has to ask you again through the "Allow?" page)
"""

from fastapi import APIRouter, Depends, Path, status

from app.dependencies import get_oauth_provider, require_user_id
from app.domain.schemas import ConnectedApp
from app.services.oauth_provider import TracerOAuthProvider

router = APIRouter(prefix="/api/connected-apps", tags=["connected apps"])


@router.get("", response_model=list[ConnectedApp])
async def list_apps(user_id: int = Depends(require_user_id),
                    oauth: TracerOAuthProvider = Depends(get_oauth_provider)) -> list[ConnectedApp]:
    """Newest activity first. Only YOUR apps: another user's connections are never listed."""
    return [ConnectedApp(client_id=cid, name=name, connected_at=first, last_active_at=last)
            for cid, name, first, last in await oauth.connected_apps(user_id)]


@router.delete("/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect(client_id: str = Path(max_length=64), user_id: int = Depends(require_user_id),
                     oauth: TracerOAuthProvider = Depends(get_oauth_provider)) -> None:
    """404 if that app isn't connected to you (also when it is connected to someone else: reveals nothing)."""
    await oauth.disconnect(user_id, client_id)
