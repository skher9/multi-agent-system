"""Health checks: one small function per external service.

A check function takes the settings and either returns (healthy) or raises.
- NotConfiguredError: the service's keys are not in .env yet.
- Any other exception: the service is configured but unreachable or broken.

The real checks and their registry live in api/health_checks.py.
"""

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Literal

from pydantic import BaseModel

from api.config import Settings

CHECK_TIMEOUT_SECONDS = 5.0
MAX_DETAIL_LENGTH = 200


class NotConfiguredError(Exception):
    """Raised by a check when the service has no keys in .env yet."""


CheckFn = Callable[[Settings], None]


class ServiceStatus(BaseModel):
    status: Literal["ok", "error", "not_configured"]
    detail: str | None = None


class HealthReport(BaseModel):
    status: Literal["ok", "degraded"]
    services: dict[str, ServiceStatus]


def _describe(exc: BaseException) -> str:
    # Short and generic: error type plus a trimmed message. Never the settings.
    return f"{type(exc).__name__}: {exc}"[:MAX_DETAIL_LENGTH]


def run_checks(checks: dict[str, CheckFn], settings: Settings) -> HealthReport:
    """Run every check in parallel so one slow service can't stall the others."""
    services: dict[str, ServiceStatus] = {}
    if checks:
        pool = ThreadPoolExecutor(max_workers=len(checks))
        futures = {name: pool.submit(check, settings) for name, check in checks.items()}
        try:
            for name, future in futures.items():
                try:
                    future.result(timeout=CHECK_TIMEOUT_SECONDS)
                    services[name] = ServiceStatus(status="ok")
                except NotConfiguredError as exc:
                    services[name] = ServiceStatus(status="not_configured", detail=str(exc))
                except FutureTimeoutError:
                    services[name] = ServiceStatus(status="error", detail="Timed out")
                except Exception as exc:  # any failure means "error", never a crash
                    services[name] = ServiceStatus(status="error", detail=_describe(exc))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)  # a hung check can't hold the request

    all_ok = all(s.status == "ok" for s in services.values())
    return HealthReport(status="ok" if all_ok else "degraded", services=services)


CACHE_SECONDS = 30
_cache_lock = threading.Lock()
_cached: tuple[float, HealthReport] | None = None


def cached_checks(checks: dict[str, CheckFn], settings: Settings) -> HealthReport:
    """run_checks at most once every CACHE_SECONDS, one run at a time: /health is public,
    and each run spends the service GitHub token's rate limit that every agent run needs."""
    global _cached
    with _cache_lock:  # single flight: callers during a run wait for its result
        if _cached is None or time.monotonic() - _cached[0] > CACHE_SECONDS:
            _cached = (time.monotonic(), run_checks(checks, settings))
        return _cached[1]
