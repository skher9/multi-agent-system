"""Per-user rate limits on write routes (api/ratelimit.py), with Redis faked in memory."""

from types import SimpleNamespace

import pytest
import redis
from fastapi.testclient import TestClient

from api import ratelimit
from api.config import get_settings
from api.main import app
from tests.conftest import FakeCounter
from workers.celery_app import celery_app

client = TestClient(app)


def test_the_window_always_has_a_ttl(rate_limits: FakeCounter) -> None:
    for _ in range(3):
        ratelimit.hits(rate_limits, "k", 60)
    assert rate_limits.values["k"] == 3 and rate_limits.ttls["k"] == 60


def test_learn_is_limited_per_user(
    rate_limits: FakeCounter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(celery_app, "send_task", lambda name, args: SimpleNamespace(id="j"))
    # Not the owner: 403 each time, then 429 once past the limit
    codes = [client.post("/learn", json={"pr": 1}).status_code for _ in range(11)]
    assert codes == [403] * 10 + [429]
    assert rate_limits.ttls["ratelimit:learn:user-1"] == 3600


def test_the_owner_is_never_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.auth import User, current_user

    monkeypatch.setattr(get_settings(), "agent_owner_email", "owner@example.com")
    monkeypatch.setattr(celery_app, "send_task", lambda name, args: SimpleNamespace(id="j"))
    owner = User(id="o", email="owner@example.com", name="O", email_verified=True)
    app.dependency_overrides[current_user] = lambda: owner
    codes = {client.post("/learn", json={"pr": 1}).status_code for _ in range(12)}
    assert codes == {202}


def test_redis_down_lets_requests_through(monkeypatch: pytest.MonkeyPatch) -> None:
    class Down:
        def pipeline(self) -> object:
            raise redis.ConnectionError("down")

    monkeypatch.setattr(ratelimit, "counter", lambda: Down())
    assert client.post("/learn", json={"pr": 1}).status_code == 403  # checked, not 429/500
