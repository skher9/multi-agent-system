"""A run's claim on its ticket (heartbeat, deadline, shutdown, takeover) and fresh vs
resumed runs, on the real Neon test branch (skipped without DATABASE_URL_TEST)."""

from collections.abc import Callable, Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

import orchestrator.runner as runner
from db.models import EventKind, Feature
from llm_router.budget import BudgetExceededError, DailyBudgetExceededError
from orchestrator.checkpoints import postgres_checkpointer
from orchestrator.decisions import PlanDecision
from orchestrator.records import (
    STALE_AFTER,
    claim_feature,
    ensure_feature,
    heartbeat,
    update_feature,
)
from orchestrator.runner import (
    NotWaitingError,
    Pipeline,
    interrupt_live_runs,
    run_ticket,
    thread_id,
)
from tests.test_orchestrator_graph import CHANGES, Fakes
from tests.test_orchestrator_records import factory, project_id, test_db_url, timeline  # noqa: F401
from tests.test_ticket_reader import BLOCKED, READY

pytestmark = pytest.mark.skipif(test_db_url is None, reason="DATABASE_URL_TEST not set")


@pytest.fixture
def checkpointer() -> Iterator[BaseCheckpointSaver[Any]]:
    assert test_db_url is not None
    with postgres_checkpointer(test_db_url.get_secret_value()) as saver:
        yield saver


@pytest.fixture
def cleanup(
    checkpointer: BaseCheckpointSaver[Any],
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
) -> Iterator[int]:
    """The KAN-4 feature's id; its checkpoint threads are deleted afterwards."""
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    yield feature_id
    for attempt in range(6):
        checkpointer.delete_thread(thread_id(feature_id, attempt))


def wire(monkeypatch: pytest.MonkeyPatch, fakes: Fakes, plan: Callable[..., Any] | None = None):
    """run_ticket wires the real agents (clones, sandboxes); swap in the fakes'. plan
    replaces the planner, getting the run's event sink so it can act mid-node."""
    monkeypatch.setattr(
        runner,
        "make_plan",
        plan or (lambda _p, spec, run_id, feedback, _e: fakes._make_plan(spec, feedback, run_id)),
    )
    monkeypatch.setattr(runner, "make_code", lambda _p, *a: fakes._make_code(*a[:5]))
    monkeypatch.setattr(runner, "make_verify", lambda _p, *a: fakes._make_verify(*a[:5]))
    monkeypatch.setattr(runner, "make_review", lambda _p, *a: fakes._make_review(*a[:7]))
    monkeypatch.setattr(
        runner,
        "make_fix",
        lambda _p, key, spec, plan, review, branch, run_id, _e, base_sha: fakes._make_fix(
            key, spec, plan, review, branch, run_id, base_sha
        ),
    )
    monkeypatch.setattr(runner, "open_pr", lambda _p, *a: fakes._open_pr(*a))
    monkeypatch.setattr(runner, "comment_pr", lambda _p, n, body: fakes.pr_comments.append(body))


def pipeline_for(
    fakes: Fakes,
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    deadline: float = 40 * 60,
) -> Pipeline:
    return Pipeline(
        factory,
        fakes.context.jira,
        fakes.context.router,
        project_id,
        checkpointer,
        run_deadline=deadline,
    )


def status(factory: sessionmaker[Session], feature_id: int) -> str:  # noqa: F811
    with factory() as session:
        return session.get_one(Feature, feature_id).status


def later(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Move the lease's clock forward."""
    now = runner._clock()
    monkeypatch.setattr(runner, "_clock", lambda: now + seconds)


def test_heartbeat_keeps_a_long_run_claimed(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
) -> None:
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    token = claim_feature(factory, feature_id)
    assert token is not None
    with factory.begin() as session:  # a long agent turn: the claim looks old...
        old = func.now() - STALE_AFTER - timedelta(minutes=1)
        session.execute(update(Feature).where(Feature.id == feature_id).values(updated_at=old))
    assert heartbeat(factory, feature_id, token)  # ...until the run heartbeats
    assert claim_feature(factory, feature_id) is None
    assert not heartbeat(factory, feature_id, "someone-else")


def test_rejection_feedback_does_not_reach_the_next_run(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any],
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes(READY)
    wire(monkeypatch, fakes)
    pipeline = pipeline_for(fakes, factory, project_id, checkpointer)
    run_ticket(pipeline, "KAN-4", approve_plan=True)
    revise = PlanDecision(decision="revise", feedback="Use the Button")
    run_ticket(pipeline, "KAN-4", plan_decision=revise)
    reject = PlanDecision(decision="reject", feedback="Not this way")
    assert run_ticket(pipeline, "KAN-4", plan_decision=reject)["outcome"] == "plan_rejected"

    again = run_ticket(pipeline, "KAN-4", approve_plan=True)  # a fresh run of the ticket

    assert again["outcome"] == "waiting_for_plan_approval"
    assert fakes.plan_feedback == ["", "Use the Button", ""]
    assert checkpointer.get_tuple({"configurable": {"thread_id": thread_id(cleanup, 1)}})


def test_a_decision_about_a_replaced_plan_is_refused(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any],
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes(READY)
    wire(monkeypatch, fakes)
    pipeline = pipeline_for(fakes, factory, project_id, checkpointer)
    run_ticket(pipeline, "KAN-4", approve_plan=True)
    run_ticket(pipeline, "KAN-4", plan_decision=PlanDecision(decision="revise", revision=0))
    with pytest.raises(NotWaitingError):  # plan 0 was replaced by plan 1
        run_ticket(pipeline, "KAN-4", plan_decision=PlanDecision(decision="approve", revision=0))
    assert status(factory, cleanup) == "waiting_for_plan_approval"  # put back as it was
    assert fakes.subtasks == []
    with factory() as session:
        paused = [d for kind, d in timeline(session, cleanup) if kind == "run_paused"]
    assert [d["revision"] for d in paused] == [0, 1]


def test_rerun_after_needs_human_gets_fresh_fix_rounds(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any],
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes(READY, reviews=(CHANGES,) * 6)
    wire(monkeypatch, fakes)
    pipeline = pipeline_for(fakes, factory, project_id, checkpointer)
    assert run_ticket(pipeline, "KAN-4")["outcome"] == "needs_human"
    assert len(fakes.fixed) == 2
    second = run_ticket(pipeline, "KAN-4")
    assert second["outcome"] == "needs_human"
    assert len(fakes.fixed) == 4  # the second run had its own two fix rounds
    with factory() as session:
        started = [d for kind, d in timeline(session, cleanup) if kind == "run_started"]
    assert started == [{"resumed": False}, {"resumed": False}]


def test_a_crash_resumes_only_with_the_same_options(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any],
    cleanup: int,
) -> None:
    fakes = Fakes(BLOCKED, fail_posts=1)  # the first Jira post fails: a crash mid-run
    pipeline = pipeline_for(fakes, factory, project_id, checkpointer)
    with pytest.raises(httpx2.HTTPStatusError):
        run_ticket(pipeline, "KAN-4")
    assert run_ticket(pipeline, "KAN-4", figma_url="https://figma.com/x")["outcome"] == "blocked"
    assert fakes.model_calls == 2  # a fresh run, not a resume with the old options


def test_a_run_that_lost_its_claim_stops(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes(READY)
    taken: list[str | None] = []

    def plan(_p: Pipeline, spec: Any, run_id: int, feedback: str, events: Any) -> Any:
        with factory.begin() as session:  # this worker looked dead; another run took over
            old = func.now() - STALE_AFTER - timedelta(minutes=1)
            session.execute(update(Feature).where(Feature.id == cleanup).values(updated_at=old))
        taken.append(claim_feature(factory, cleanup))
        later(monkeypatch, runner.HEARTBEAT_EVERY + 1)
        events(EventKind.TOOL_CALL, {"tool": "read_file"})
        raise AssertionError("the run should have stopped at its heartbeat")

    wire(monkeypatch, fakes, plan)
    final = run_ticket(pipeline_for(fakes, factory, project_id), "KAN-4")
    assert final["outcome"] == "lost_claim"
    assert taken[0] is not None
    assert status(factory, cleanup) == "running"  # the other run's, not overwritten
    with factory() as session:
        assert "run_failed" not in [kind for kind, _ in timeline(session, cleanup)]
        assert session.get_one(Feature, cleanup).run_token == taken[0]


def test_run_deadline_ends_the_run(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes(READY)

    def plan(_p: Pipeline, spec: Any, run_id: int, feedback: str, events: Any) -> Any:
        later(monkeypatch, 61)  # a long agent turn: the deadline passes mid-node
        events(EventKind.TOOL_CALL, {"tool": "read_file"})
        raise AssertionError("the run should have stopped at the tool call")

    wire(monkeypatch, fakes, plan)
    final = run_ticket(pipeline_for(fakes, factory, project_id, deadline=60), "KAN-4")
    assert final["outcome"] == "timed_out"
    assert status(factory, cleanup) == "timed_out"
    with factory() as session:
        failed = [d for kind, d in timeline(session, cleanup) if kind == "run_failed"]
    assert failed == [
        {"error": "timed_out", "message": "The run went past its 1-minute limit, so it stopped."}
    ]


def test_a_shutdown_hands_the_run_back_and_the_next_run_resumes(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any],
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes(READY)
    stopped: list[int] = []

    def plan(_p: Pipeline, spec: Any, run_id: int, feedback: str, events: Any) -> Any:
        if not stopped:
            stopped.append(interrupt_live_runs())  # the worker's shutdown signal
            assert status(factory, cleanup) == "interrupted"  # claimable at once
            events(EventKind.TOOL_CALL, {"tool": "read_file"})
            raise AssertionError("the run should have stopped at the tool call")
        return fakes._make_plan(spec, feedback, run_id)

    wire(monkeypatch, fakes, plan)
    pipeline = pipeline_for(fakes, factory, project_id, checkpointer)
    assert run_ticket(pipeline, "KAN-4", approve_plan=True)["outcome"] == "interrupted"
    assert stopped == [1]
    again = run_ticket(pipeline, "KAN-4", approve_plan=True)  # the job, back off the queue
    assert again["outcome"] == "waiting_for_plan_approval"
    assert fakes.model_calls == 1  # resumed: the reader wasn't run again
    with factory() as session:
        started = [d for kind, d in timeline(session, cleanup) if kind == "run_started"]
    assert started == [{"resumed": False}, {"resumed": True}]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (BudgetExceededError(Decimal(50), Decimal(50)), "This ticket used its model budget"),
        (DailyBudgetExceededError(Decimal(300), Decimal(300)), "today's model budget"),
    ],
)
def test_budget_used_ends_with_an_outcome_not_a_resume_loop(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any],
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
    error: BudgetExceededError,
    message: str,
) -> None:
    fakes = Fakes(READY)

    def plan(*_: Any) -> Any:
        raise error

    wire(monkeypatch, fakes, plan)
    pipeline = pipeline_for(fakes, factory, project_id, checkpointer)
    assert run_ticket(pipeline, "KAN-4")["outcome"] == "budget_used"
    assert status(factory, cleanup) == "budget_used"
    with factory() as session:
        [(kind, data)] = timeline(session, cleanup)[-1:]
    assert kind == "run_ended" and data["outcome"] == "budget_used"
    said = str(data["message"])
    assert message in said and "₹" not in said
    run_ticket(pipeline, "KAN-4")  # the next run starts fresh instead of resuming into it
    assert fakes.model_calls == 2


def test_status_not_left_running_when_bookkeeping_fails(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fakes = Fakes(READY)

    def broken(*_: Any) -> Any:
        raise ConnectionError("database went away")

    monkeypatch.setattr(runner, "build_graph", broken)
    with pytest.raises(ConnectionError):
        run_ticket(pipeline_for(fakes, factory, project_id), "KAN-4")
    assert status(factory, cleanup) == "failed"


def test_a_stale_claim_cannot_overwrite_the_new_runs_status(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
) -> None:
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    old = claim_feature(factory, feature_id)
    with factory.begin() as session:
        stale = func.now() - STALE_AFTER - timedelta(minutes=1)
        session.execute(update(Feature).where(Feature.id == feature_id).values(updated_at=stale))
    new = claim_feature(factory, feature_id)
    assert old and new and old != new
    assert not update_feature(factory, feature_id, status="failed", run_token=old)
    assert update_feature(factory, feature_id, status="blocked", run_token=new)
    with factory() as session:
        assert session.scalar(select(Feature.status).where(Feature.id == feature_id)) == "blocked"


def test_a_decision_interrupted_by_a_shutdown_carries_on(
    factory: sessionmaker[Session],  # noqa: F811
    project_id: int,  # noqa: F811
    checkpointer: BaseCheckpointSaver[Any],
    cleanup: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decide_plan job goes back on the queue; redelivered, it resumes the run
    instead of ending as "not_waiting"."""
    fakes = Fakes(READY)
    wire(monkeypatch, fakes)
    pipeline = pipeline_for(fakes, factory, project_id, checkpointer)
    run_ticket(pipeline, "KAN-4", approve_plan=True)
    built: list[int] = []

    def code(_p: Pipeline, *a: Any) -> Any:
        if not built:
            built.append(interrupt_live_runs())
            a[-1](EventKind.TOOL_CALL, {"tool": "edit_file"})
        return fakes._make_code(*a[:5])

    monkeypatch.setattr(runner, "make_code", code)
    approve = PlanDecision(decision="approve")
    assert run_ticket(pipeline, "KAN-4", plan_decision=approve)["outcome"] == "interrupted"
    again = run_ticket(pipeline, "KAN-4", plan_decision=approve)  # the same job, redelivered
    assert again["outcome"] == "ready_to_merge"
    assert built == [1] and status(factory, cleanup) == "ready_to_merge"
