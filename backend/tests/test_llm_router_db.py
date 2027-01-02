"""Real database tests: write to the Neon test branch, then delete what they made.

Skipped when DATABASE_URL_TEST isn't set (for example in CI).
"""

import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from api.config import get_settings
from db.models import AgentRun, Feature, LlmCall, Project, ProjectKind, Task, User
from db.session import make_session_factory
from llm_router.budget import db_story_spend
from llm_router.recorder import db_recorder
from llm_router.router import CallRecord

test_db_url = get_settings().database_url_test

pytestmark = pytest.mark.skipif(test_db_url is None, reason="DATABASE_URL_TEST not set")

# Makes one agent run under the given feature (None = a new feature) -> (feature_id, run_id)
MakeRun = Callable[[int | None], tuple[int, int]]


@pytest.fixture
def factory() -> sessionmaker[Session]:
    assert test_db_url is not None
    return make_session_factory(test_db_url.get_secret_value())


@pytest.fixture
def make_run(factory: sessionmaker[Session]) -> Iterator[MakeRun]:
    """Builds the chain llm_calls needs: user -> project -> feature -> task -> agent_run.

    Deleting the user afterwards cascades down to every row the test created.
    """
    with factory.begin() as session:
        user = User(email=f"router-test-{uuid.uuid4().hex}@example.com")
        session.add(user)
        session.flush()  # sends the insert so the next row can use user.id
        project = Project(user_id=user.id, name="t", kind=ProjectKind.NEW, status="test")
        session.add(project)
        session.flush()
        user_id, project_id = user.id, project.id

    def make(feature_id: int | None) -> tuple[int, int]:
        with factory.begin() as session:
            if feature_id is None:
                feature = Feature(project_id=project_id, title="t", status="test")
                session.add(feature)
                session.flush()
                feature_id = feature.id
            task = Task(feature_id=feature_id, role="developer", status="test")
            session.add(task)
            session.flush()
            run = AgentRun(task_id=task.id, role="developer", model="m", status="test")
            session.add(run)
            session.flush()
            return feature_id, run.id

    yield make

    with factory.begin() as session:
        session.delete(session.get_one(User, user_id))


def call(run_id: int, cost_inr: str) -> CallRecord:
    return CallRecord(
        agent_run_id=run_id,
        model="minimax/minimax-m3",
        input_tokens=1200,
        cached_tokens=1000,
        output_tokens=30,
        cost_inr=Decimal(cost_inr),
        latency_ms=850,
    )


def test_db_recorder_saves_one_llm_calls_row(
    factory: sessionmaker[Session], make_run: MakeRun
) -> None:
    _, run_id = make_run(None)
    db_recorder(factory)(call(run_id, "0.0965"))

    with factory() as session:
        row = session.scalars(select(LlmCall).where(LlmCall.agent_run_id == run_id)).one()
        assert row.cost_inr == Decimal("0.0965")
        assert row.cached_tokens == 1000


def test_story_spend_sums_every_task_in_the_feature_only(
    factory: sessionmaker[Session], make_run: MakeRun
) -> None:
    record = db_recorder(factory)
    feature_id, developer_run = make_run(None)
    _, reviewer_run = make_run(feature_id)  # same story, another task
    _, other_story_run = make_run(None)

    record(call(developer_run, "10.5000"))
    record(call(developer_run, "4.2500"))
    record(call(reviewer_run, "3.0000"))
    record(call(other_story_run, "99.0000"))

    spent = db_story_spend(factory)
    assert spent(reviewer_run) == Decimal("17.7500")
    assert spent(other_story_run) == Decimal("99.0000")


def test_story_spend_is_zero_before_any_call(
    factory: sessionmaker[Session], make_run: MakeRun
) -> None:
    _, run_id = make_run(None)
    assert db_story_spend(factory)(run_id) == Decimal("0")


def test_estimated_attempts_are_saved_as_such(
    factory: sessionmaker[Session], make_run: MakeRun
) -> None:
    _, run_id = make_run(None)
    db_recorder(factory)(replace(call(run_id, "1.5"), estimated=True))
    with factory() as session:
        row = session.scalars(select(LlmCall).where(LlmCall.agent_run_id == run_id)).one()
    assert row.estimated and row.cost_inr == Decimal("1.5")


def test_reconcile_flags_spend_we_did_not_record(
    factory: sessionmaker[Session], make_run: MakeRun
) -> None:
    import httpx2

    from llm_router.reconcile import reconcile
    from services.openrouter import OpenRouterClient

    _, run_id = make_run(None)
    db_recorder(factory)(call(run_id, "96.5"))  # $1 at ₹96.5

    def client(daily: float) -> OpenRouterClient:
        body = {"data": {"usage_daily": daily, "limit": 20}}
        return OpenRouterClient(
            "k", transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=body))
        )

    ours = reconcile(client(0), factory, Decimal("96.5")).recorded_usd
    assert ours >= Decimal("1")  # ours, plus whatever else the test branch has today
    assert not reconcile(client(float(ours)), factory, Decimal("96.5")).unaccounted
    assert reconcile(client(float(ours * 2 + 1)), factory, Decimal("96.5")).unaccounted


def test_sandbox_meter_books_corrects_and_caps(factory: sessionmaker[Session]) -> None:
    from db.models import SandboxUsage
    from llm_router.budget import DbSandboxMeter, SandboxBudgetExceededError

    before = DbSandboxMeter(factory, Decimal("1000000")).minutes_today()
    meter = DbSandboxMeter(factory, before + 10)
    usage_id = meter.started(900)
    try:
        assert meter.minutes_today() == before + 15
        with pytest.raises(SandboxBudgetExceededError, match="daily sandbox time used"):
            meter.check()
        meter.ran(usage_id, 60)
        assert meter.minutes_today() == before + 1
        meter.check()  # under the cap again
    finally:
        with factory.begin() as session:
            session.delete(session.get_one(SandboxUsage, usage_id))


def test_cleanup_deletes_only_old_threads(factory: sessionmaker[Session]) -> None:
    from datetime import UTC, datetime, timedelta

    from langgraph.checkpoint.base import empty_checkpoint

    from orchestrator.checkpoints import postgres_checkpointer
    from orchestrator.retention import delete_stale_checkpoints

    assert test_db_url is not None
    old, fresh = f"old-{uuid.uuid4().hex}", f"fresh-{uuid.uuid4().hex}"
    with postgres_checkpointer(test_db_url.get_secret_value()) as saver:
        for thread, age in ((old, timedelta(days=40)), (fresh, timedelta(days=1))):
            checkpoint = empty_checkpoint()
            checkpoint["ts"] = (datetime.now(UTC) - age).isoformat()
            config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
            saver.put(config, checkpoint, {}, {})  # type: ignore[arg-type]
        try:
            assert delete_stale_checkpoints(factory, saver) >= 1
            assert saver.get_tuple({"configurable": {"thread_id": old}}) is None
            assert saver.get_tuple({"configurable": {"thread_id": fresh}}) is not None
        finally:
            saver.delete_thread(fresh)
