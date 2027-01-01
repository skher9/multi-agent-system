from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from api.config import Settings, get_settings
from api.health import HealthReport, cached_checks
from api.health_checks import CHECKS

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=HealthReport,
    responses={503: {"model": HealthReport, "description": "One or more services are down"}},
)
def health(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> HealthReport:
    """Every external service's status (cached 30 s). 200 if all are ok, 503 otherwise."""
    report = cached_checks(CHECKS, settings)
    if report.status != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return report
