"""Each real check must report "not configured" (not crash) when its keys are missing."""

import pytest

from api.config import Settings
from api.health import NotConfiguredError
from api.health_checks import CHECKS

EMPTY = Settings(_env_file=None)  # type: ignore[call-arg]


# Redis and the worker (its heartbeat is in Redis) have no keys: REDIS_URL has a default
@pytest.mark.parametrize("name", [n for n in CHECKS if n not in {"redis", "worker"}])
def test_check_reports_not_configured_without_keys(name: str) -> None:
    with pytest.raises(NotConfiguredError):
        CHECKS[name](EMPTY)
