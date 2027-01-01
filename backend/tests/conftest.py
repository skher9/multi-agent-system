"""Shared test setup: API calls act as a logged-in user unless a test says otherwise, and
nothing a test runs can reach the production database.

Tests of the login check itself (test_auth.py) use the `real_auth` marker.
Tests that need the test database use the `needs_db` marker and the `db` fixture; they
skip without DATABASE_URL_TEST locally, and CI always sets it (tests/test_ci.py).
"""

import uuid
from collections.abc import Iterator

import pytest
from hypothesis import settings
from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from api.auth import User, current_user
from api.config import get_settings
from api.main import app
from db.models import User as UserRow
from db.session import make_session_factory

TEST_USER = User(id="user-1", email="test@example.com", name="Test User")

# Property tests (Hypothesis): the same examples on every run, so CI is repeatable and an
# xfail(strict=True) marking a known bug can't pass by luck. No per-example deadline:
# some properties run git or write files.
settings.register_profile("repeatable", derandomize=True, deadline=None, max_examples=100)
settings.load_profile("repeatable")

TEST_DB_URL = get_settings().database_url_test


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if TEST_DB_URL is not None:
        return
    skip = pytest.mark.skip(reason="DATABASE_URL_TEST not set")
    for item in items:
        if item.get_closest_marker("needs_db"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def db() -> sessionmaker[Session]:
    """Sessions on the test database, one engine for the whole test run."""
    if TEST_DB_URL is None:
        pytest.skip("DATABASE_URL_TEST not set")
    return make_session_factory(TEST_DB_URL.get_secret_value())


@pytest.fixture
def db_email(db: sessionmaker[Session]) -> Iterator[str]:
    """A unique owner email for this test. Its user row, and through the cascades every
    project, feature, run and llm_calls row under it, is deleted afterwards, so nothing
    piles up on the shared test database."""
    email = f"t-{uuid.uuid4().hex}@example.com"
    yield email
    with db.begin() as session:
        session.execute(delete(UserRow).where(UserRow.email == email))


@pytest.fixture(autouse=True)
def logged_in(request: pytest.FixtureRequest) -> Iterator[None]:
    if request.node.get_closest_marker("real_auth"):
        yield
        return
    app.dependency_overrides[current_user] = lambda: TEST_USER
    yield
    app.dependency_overrides.pop(current_user, None)


@pytest.fixture(autouse=True)
def never_production(monkeypatch: pytest.MonkeyPatch) -> None:
    """Code that opens DATABASE_URL directly (not through the API's dependency) gets the
    test branch instead: backend/.env's DATABASE_URL is production."""
    settings = get_settings()
    monkeypatch.setattr(settings, "database_url", settings.database_url_test)


@pytest.fixture(autouse=True)
def _fresh_health_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """/health caches its checks for 30 s: each test starts without a cached report."""
    from api import health

    monkeypatch.setattr(health, "_cached", None)


class FakeCounter:
    """Redis as far as api/ratelimit.py uses it: SET NX EX and INCR in a pipeline."""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    def pipeline(self) -> "FakeCounter.Pipe":
        return FakeCounter.Pipe(self)

    class Pipe:
        def __init__(self, store: "FakeCounter") -> None:
            self.store, self.ops = store, []

        def set(self, key: str, value: int, ex: int, nx: bool) -> None:
            self.ops.append(("set", key, value, ex, nx))

        def incr(self, key: str) -> None:
            self.ops.append(("incr", key))

        def execute(self) -> list[object]:
            out: list[object] = []
            for op in self.ops:
                if op[0] == "set":
                    _, key, value, ex, _nx = op
                    if key not in self.store.values:
                        self.store.values[key], self.store.ttls[key] = value, ex
                    out.append(True)
                else:
                    self.store.values[op[1]] += 1
                    out.append(self.store.values[op[1]])
            return out


@pytest.fixture(autouse=True)
def rate_limits(monkeypatch: pytest.MonkeyPatch) -> FakeCounter:
    """No real Redis in tests: rate limits count in memory, fresh for each test."""
    from api import ratelimit

    fake = FakeCounter()
    monkeypatch.setattr(ratelimit, "counter", lambda: fake)
    return fake
