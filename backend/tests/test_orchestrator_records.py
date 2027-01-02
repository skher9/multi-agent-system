"""Run records on the real Neon test branch (skipped without DATABASE_URL_TEST).

Each test gets its own owner email and deletes that user at the end, which cascades
to every row it created.
"""

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import cast

import httpx2
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from api.config import get_settings
from db.models import AgentRun, EventKind, Feature, Project, RunEvent, Task, User
from orchestrator.checkpoints import postgres_checkpointer
from orchestrator.decisions import PlanDecision
from orchestrator.records import (
    MAX_RULES,
    STALE_AFTER,
    agent_run,
    claim_feature,
    ensure_feature,
    ensure_project,
    project_rules,
    record_event,
    save_rules,
    update_feature,
)
from orchestrator.runner import AlreadyRunningError, NotWaitingError, Pipeline, run_ticket
from tests.test_orchestrator_graph import Fakes
from tests.test_ticket_reader import BLOCKED, READY

test_db_url = get_settings().database_url_test

pytestmark = pytest.mark.needs_db

REPO = "https://github.com/skher9/agent-playground.git"


@pytest.fixture
def factory(db: sessionmaker[Session]) -> sessionmaker[Session]:
    return db


@pytest.fixture
def project_id(factory: sessionmaker[Session]) -> Iterator[int]:
    email = f"records-test-{uuid.uuid4().hex}@example.com"
    yield ensure_project(factory, owner_email=email, name="playground", repo_url=REPO)
    with factory.begin() as session:
        session.delete(session.scalars(select(User).where(User.email == email)).one())


def test_ensure_project_finds_the_existing_project(
    factory: sessionmaker[Session], project_id: int
) -> None:
    with factory() as session:
        email = session.scalars(
            select(User.email)
            .join(Project, Project.user_id == User.id)
            .where(Project.id == project_id)
        ).one()
    again = ensure_project(factory, owner_email=email, name="playground", repo_url=REPO)
    assert again == project_id


def test_ensure_feature_gives_one_feature_per_ticket(
    factory: sessionmaker[Session], project_id: int
) -> None:
    first = ensure_feature(factory, project_id, "KAN-4")
    assert ensure_feature(factory, project_id, "KAN-4") == first
    assert ensure_feature(factory, project_id, "KAN-5") != first


def test_agent_run_marks_done_and_counts_attempts(
    factory: sessionmaker[Session], project_id: int
) -> None:
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    with agent_run(factory, feature_id, "ticket_reader") as first_run:
        pass
    with agent_run(factory, feature_id, "ticket_reader"):
        pass

    with factory() as session:
        task = session.scalars(select(Task).where(Task.feature_id == feature_id)).one()
        assert task.attempts == 2
        assert task.status == "done"
        run = session.get_one(AgentRun, first_run)
        assert run.status == "done"
        assert run.model == "deepseek/deepseek-v4.1-flash"
        assert run.ended_at is not None and run.started_at is not None


def test_agent_run_marks_failed_when_the_agent_raises(
    factory: sessionmaker[Session], project_id: int
) -> None:
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    with pytest.raises(RuntimeError), agent_run(factory, feature_id, "developer") as run_id:
        raise RuntimeError("agent crashed")

    with factory() as session:
        assert session.get_one(AgentRun, run_id).status == "failed"


def test_update_feature_trims_long_titles(factory: sessionmaker[Session], project_id: int) -> None:
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    update_feature(factory, feature_id, status="blocked", title="x" * 500)
    with factory() as session:
        feature = session.get_one(Feature, feature_id)
        assert (feature.status, len(feature.title)) == ("blocked", 200)


def test_claim_feature_lets_one_run_in(factory: sessionmaker[Session], project_id: int) -> None:
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    assert claim_feature(factory, feature_id)
    assert not claim_feature(factory, feature_id)  # the first run hasn't finished
    update_feature(factory, feature_id, status="blocked")
    assert claim_feature(factory, feature_id)  # finished runs free it up


def test_claim_feature_takes_over_a_dead_run(
    factory: sessionmaker[Session], project_id: int
) -> None:
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    assert claim_feature(factory, feature_id)
    with factory.begin() as session:  # pretend its worker was killed long ago
        old = func.now() - STALE_AFTER - timedelta(minutes=1)
        session.execute(update(Feature).where(Feature.id == feature_id).values(updated_at=old))
    assert claim_feature(factory, feature_id)


def test_run_ticket_skips_a_ticket_already_running(
    factory: sessionmaker[Session], project_id: int
) -> None:
    fakes = Fakes(BLOCKED)
    pipeline = Pipeline(factory, fakes.context.jira, fakes.context.router, project_id)
    assert claim_feature(factory, ensure_feature(factory, project_id, "KAN-4"))

    with pytest.raises(AlreadyRunningError):
        run_ticket(pipeline, "KAN-4")
    assert fakes.model_calls == 0  # nothing ran, nothing was paid for


def test_run_ticket_records_the_whole_run(factory: sessionmaker[Session], project_id: int) -> None:
    fakes = Fakes(BLOCKED)  # fake Jira and model; the database is real
    pipeline = Pipeline(factory, fakes.context.jira, fakes.context.router, project_id)

    final = run_ticket(pipeline, "KAN-4")

    assert final["outcome"] == "blocked"
    with factory() as session:
        feature = session.scalars(select(Feature).where(Feature.project_id == project_id)).one()
        assert feature.jira_key == "KAN-4"
        assert feature.status == "blocked"
        assert feature.title == "KAN-4: Add a contact page"
        task = session.scalars(select(Task).where(Task.feature_id == feature.id)).one()
        assert (task.role, task.status) == ("ticket_reader", "done")
        assert timeline(session, feature.id) == [
            ("run_started", {"resumed": False}),
            ("node_started", {"node": "fetch_ticket"}),
            ("node_finished", {"node": "fetch_ticket", "summary": "Add a contact page"}),
            ("node_started", {"node": "read_ticket"}),
            (
                "node_finished",
                {
                    "node": "read_ticket",
                    "ticket_status": "blocked",
                    "criteria": 0,
                    "questions": 2,
                    "asked": ["Which pages are in scope?", "Is there a design to match?"],
                },
            ),
            ("node_started", {"node": "post_questions"}),
            ("node_finished", {"node": "post_questions"}),
            ("run_ended", {"outcome": "blocked"}),
        ]


def timeline(session: Session, feature_id: int) -> list[tuple[str, dict[str, object]]]:
    events = session.scalars(
        select(RunEvent).where(RunEvent.feature_id == feature_id).order_by(RunEvent.id)
    )
    return [(e.kind, e.data) for e in events]


def test_agent_run_bookkeeping_never_fails_the_work(
    factory: sessionmaker[Session], project_id: int
) -> None:
    """The agent finished; failing to mark its row done must not make the node redo it."""
    feature_id = ensure_feature(factory, project_id, "KAN-4")
    with agent_run(factory, feature_id, "developer") as run_id, factory.begin() as session:
        session.delete(session.get_one(AgentRun, run_id))  # the finish write will fail


def test_record_event_never_raises(
    factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    record_event(factory, -1, EventKind.RUN_STARTED)  # no such feature: insert fails, logged
    assert "could not record a run_started event (feature -1)" in caplog.text


def test_run_ticket_resumes_from_postgres_checkpoint(
    factory: sessionmaker[Session], project_id: int
) -> None:
    assert test_db_url is not None
    fakes = Fakes(BLOCKED, fail_posts=1)  # the first Jira post fails: a crash mid-run
    with postgres_checkpointer(test_db_url.get_secret_value()) as checkpointer:
        pipeline = Pipeline(
            factory, fakes.context.jira, fakes.context.router, project_id, checkpointer
        )
        try:
            with pytest.raises(httpx2.HTTPStatusError):
                run_ticket(pipeline, "KAN-4")
            feature_id = ensure_feature(factory, project_id, "KAN-4")
            with factory() as session:
                assert session.get_one(Feature, feature_id).status == "failed"

            final = run_ticket(pipeline, "KAN-4")  # picks up from the saved checkpoint

            assert final["outcome"] == "blocked"
            assert fakes.model_calls == 1  # the reader ran once across both runs
            with factory() as session:
                assert session.get_one(Feature, feature_id).status == "blocked"
                kinds = [kind for kind, _ in timeline(session, feature_id)]
                assert kinds.count("run_failed") == 1
                assert ("run_started", {"resumed": True}) in timeline(session, feature_id)
        finally:
            checkpointer.delete_thread(f"feature-{ensure_feature(factory, project_id, 'KAN-4')}")


def test_run_ticket_pauses_for_the_plan_then_resumes_with_the_decision(
    factory: sessionmaker[Session], project_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert test_db_url is not None
    fakes = Fakes(READY)
    # run_ticket wires the real planner (clone, code graph); swap in the fake one
    monkeypatch.setattr(
        "orchestrator.runner.make_plan",
        lambda _pipeline, spec, run_id, feedback, _events: fakes._make_plan(spec, feedback, run_id),
    )
    with postgres_checkpointer(test_db_url.get_secret_value()) as checkpointer:
        pipeline = Pipeline(
            factory, fakes.context.jira, fakes.context.router, project_id, checkpointer
        )
        feature_id = ensure_feature(factory, project_id, "KAN-4")
        try:
            with pytest.raises(NotWaitingError):  # nothing is waiting yet
                run_ticket(pipeline, "KAN-4", plan_decision=PlanDecision(decision="approve"))

            paused = run_ticket(pipeline, "KAN-4", approve_plan=True)
            assert paused["outcome"] == "waiting_for_plan_approval"
            again = run_ticket(pipeline, "KAN-4")  # no decision: stays paused, runs nothing
            assert again["outcome"] == "waiting_for_plan_approval"
            assert fakes.plans == 1
            with factory() as session:
                assert session.get_one(Feature, feature_id).status == "waiting_for_plan_approval"

            # reject: ends the run without building (building needs a real repo)
            final = run_ticket(pipeline, "KAN-4", plan_decision=PlanDecision(decision="reject"))

            assert final["outcome"] == "plan_rejected"
            with factory() as session:
                assert session.get_one(Feature, feature_id).status == "plan_rejected"
                kinds = [kind for kind, _ in timeline(session, feature_id)]
                assert kinds.count("run_paused") == 1
                assert ("plan_decided", {"decision": "reject", "feedback": ""}) in timeline(
                    session, feature_id
                )
                assert kinds[-1] == "run_ended"
                assert "__interrupt__" not in str(timeline(session, feature_id))
        finally:
            checkpointer.delete_thread(f"feature-{feature_id}")


def test_rules_are_saved_once_and_read_newest_first(
    factory: sessionmaker[Session], project_id: int
) -> None:
    assert save_rules(factory, project_id, [("Use A", "why A"), ("Use B", "why B")], "pr/1") == 2
    assert save_rules(factory, project_id, [("Use B", "again"), ("Use C", "why C")], "pr/2") == 1
    assert project_rules(factory, project_id) == ["Use C (why C)", "Use B (why B)", "Use A (why A)"]


def test_rules_are_deduped_by_their_words(factory: sessionmaker[Session], project_id: int) -> None:
    """A rule saved again in other case or punctuation counts once, so repeats don't fill
    the MAX_RULES window [F-113]."""
    pairs = [("Use the shared Button.", "why 1"), ("use the shared button", "why 2")]
    assert save_rules(factory, project_id, pairs, "pr/1") == 1
    assert save_rules(factory, project_id, [("USE THE SHARED BUTTON!", "why 3")], "pr/2") == 0
    many = [(f"Rule {n}", "w") for n in range(MAX_RULES + 5)]
    assert save_rules(factory, project_id, many, "pr/3") == MAX_RULES + 5
    read = project_rules(factory, project_id)
    assert len(read) == MAX_RULES and read[0] == f"Rule {MAX_RULES + 4} (w)"


def test_learn_from_pr_saves_rules_from_human_comments(
    factory: sessionmaker[Session], project_id: int
) -> None:
    from types import SimpleNamespace

    from orchestrator.runner import NotMergedError, learn_from_pr
    from services.github import GitHubClient, PullRequestInfo
    from services.jira import JiraClient
    from tests.test_agent_loop import Script, call, reply

    merged = {"value": False}
    github = SimpleNamespace(
        pull_request=lambda repo, n: PullRequestInfo(
            "KAN-4: Add a contact page", "https://gh/pr/3", merged["value"]
        ),
        human_comments=lambda repo, n: ["Use the shared Button, not <button>"],
    )
    rule = {"rule": "Use the shared Button", "why": "Reviewer on PR 3"}
    script = Script(reply(call("finish", {"rules": [rule]})))
    pipeline = Pipeline(
        factory,
        cast(JiraClient, None),  # learning never touches Jira
        script.router(),
        project_id,
        github=cast(GitHubClient, github),
        repo="o/r",
    )
    with pytest.raises(NotMergedError):
        learn_from_pr(pipeline, 3)
    merged["value"] = True

    assert learn_from_pr(pipeline, 3) == ["Use the shared Button"]
    assert project_rules(factory, project_id) == ["Use the shared Button (Reviewer on PR 3)"]
    with factory() as session:
        feature_id = ensure_feature(factory, project_id, "KAN-4")
        task = session.scalars(select(Task).where(Task.feature_id == feature_id)).one()
        assert (task.role, task.status) == ("learner", "done")
