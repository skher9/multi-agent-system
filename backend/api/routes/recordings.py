"""QA's recordings: the video of each browser test, linked from the agent's PR.

No login: a PR reviewer on GitHub isn't a website user. Each run's videos sit behind a
long random token (192 bits), so a link works for whoever was given it and can't be
guessed. Videos show only the app under test running in the sandbox.
"""

from typing import Annotated

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi import Path as PathParam
from fastapi.responses import RedirectResponse

from agents.recordings import KEPT_PREFIX, KEY_PREFIX, VIDEO_TYPE
from api.config import Settings, get_settings
from api.health import NotConfiguredError
from api.health_checks import r2_from_settings

router = APIRouter(prefix="/recordings", tags=["recordings"])

# Long enough to watch and seek a test video; the PR's link makes a fresh one each visit
LINK_SECONDS = 60 * 60


@router.get(
    "/{token}/{name}",
    response_class=RedirectResponse,
    status_code=status.HTTP_302_FOUND,
    responses={302: {"description": "To a short-lived R2 link for the video"}},
)
def recording(
    token: Annotated[str, PathParam(pattern=r"^[A-Za-z0-9_-]{24,64}$")],
    name: Annotated[str, PathParam(pattern=r"^\d{1,3}\.webm$")],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RedirectResponse:
    """One test's video: a redirect to a short-lived link on R2, which answers the byte
    ranges browsers need to seek (and Safari needs to play at all). The video never passes
    through this server."""
    try:
        storage = r2_from_settings(settings)
        keys = (f"{prefix}/{token}/{name}" for prefix in (KEY_PREFIX, KEPT_PREFIX))
        key = next((key for key in keys if storage.exists(key)), None)
        if key is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such recording")
        url = storage.presigned_get(
            key, seconds=LINK_SECONDS, content_type=VIDEO_TYPE, filename=name
        )
    except (NotConfiguredError, ClientError, BotoCoreError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such recording") from exc
    # The link expires: never cache the redirect itself
    return RedirectResponse(url, status.HTTP_302_FOUND, headers={"Cache-Control": "no-store"})
