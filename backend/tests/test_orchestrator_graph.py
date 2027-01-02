"""The pipeline graph with a fake Jira and a fake model (no network, no database)."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from agents.developer import DevResult
from agents.gate import VerifyResult
from agents.planner import Plan
from agents.qa import QaReport
from agents.reviewer import Review
from agents.ticket_reader import TicketSpec
from llm_router.router import LlmRouter
from orchestrator.graph import (
    FIX_CHECKS_NOTE,
    MAX_FIXES,
    MAX_REVISIONS,
    PipelineStop,
    RunContext,
    build_graph,
    recount_crashed_fix,
)
from services.jira import JiraClient
from services.openrouter import OpenRouterClient
from tests.test_planner import GOOD_PLAN
from tests.test_ticket_reader import BLOCKED, READY, model_reply

APPROVE = {
    "verdict": "approve",
    "summary": "Meets every criterion.",
    "issues": [],
    "criteria_check": [{"number": 1, "met": True, "test": "page.test.tsx: renders the form"}],
}
CHANGES = {
    "verdict": "changes_requested",
    "summary": "One criterion isn't met.",
    "issues": [{"path": "src/app/contact/page.tsx", "problem": "No thanks", "fix": "Add it"}],
    "criteria_check": [{"number": 1, "met": False, "test": ""}],
}

CONFLICT_PLAN = {
    **GOOD_PLAN,
    "changes": [],
    "subtasks": [],
    "conflicts": [{"description": "No backend to send email", "question": "Which service?"}],
}

ISSUE = {
    "key": "KAN-4",
    "fields": {
        "summary": "Add a contact page",
        "description": None,
        "issuetype": {"name": "Story"},
        "status": {"name": "To Do"},
        "labels": [],
    },
}


class Fakes:
    """A fake Jira and model; records what the graph did to them."""

    def __init__(
        self,
        reader_reply: dict[str, Any],
        fail_posts: int = 0,
        plan: dict[str, Any] = GOOD_PLAN,
        existing_subtasks: tuple[str, ...] = (),
        reviews: tuple[dict[str, Any], ...] = (APPROVE,),
        dev_problem: str = "",
        fix_problem: str = "",
        verify_problem: str = "",
        qa_bugs: tuple[dict[str, Any], ...] = (),
    ) -> None:
        """fail_posts: how many comment posts fail (HTTP 500) before they work, to
        simulate a run crashing partway. existing_subtasks: summaries already in Jira."""
        self.comments: list[dict[str, Any]] = []
        self.subtasks: list[dict[str, Any]] = []
        self.agent_runs: list[str] = []
        self.model_calls = 0
        self.plans = 0
        self.plan_feedback: list[str] = []
        self._fail_posts = fail_posts
        self._plan = plan
        self._reviews = list(reviews)
        self.fixed: list[str] = []  # branches the developer fixed
        self.review_inputs: list[tuple[str, Review | None]] = []  # (summary, previous)
        self._dev_problem = dev_problem
        self._fix_problem = fix_problem
        self.pr_comments: list[str] = []
        self.relabelled: list[tuple[str, Any]] = []  # (path, body) of label changes
        self._verify_problem = verify_problem
        self._qa_bugs = list(qa_bugs)

        def jira(request: httpx2.Request) -> httpx2.Response:
            if request.url.path == "/rest/api/3/search/jql":
                issues = [
                    {"key": f"KAN-{50 + i}", "fields": {"summary": summary}}
                    for i, summary in enumerate(existing_subtasks)
                ]
                return httpx2.Response(200, json={"issues": issues})
            if request.url.path == "/rest/api/3/issue":
                self.subtasks.append(json.loads(request.content)["fields"])
                return httpx2.Response(201, json={"key": f"KAN-{10 + len(self.subtasks)}"})
            if request.method == "PUT":
                self.relabelled.append((request.url.path, json.loads(request.content)))
                return httpx2.Response(204 if "KAN-52" not in request.url.path else 500)
            if request.method == "POST":
                if self._fail_posts > 0:
                    self._fail_posts -= 1
                    return httpx2.Response(500)
                self.comments.append(json.loads(request.content))
                return httpx2.Response(201, json={"id": "10001"})
            return httpx2.Response(200, json=ISSUE)

        def model(_: httpx2.Request) -> httpx2.Response:
            self.model_calls += 1
            return model_reply(json.dumps(reader_reply))

        router = LlmRouter(
            OpenRouterClient("k", transport=httpx2.MockTransport(model)),
            lambda _call: None,
            Decimal("96.5"),
            story_spend=lambda _run_id: Decimal("0"),
            story_budget_inr=Decimal("50"),
        )
        self.context = RunContext(
            jira=JiraClient("https://x.atlassian.net", "e", "t", httpx2.MockTransport(jira)),
            router=router,
            agent_run=self._agent_run,
            make_plan=self._make_plan,
            make_code=self._make_code,
            open_pr=self._open_pr,
            make_review=self._make_review,
            make_fix=self._make_fix,
            comment_pr=lambda number, body: self.pr_comments.append(body),
            make_verify=self._make_verify,
        )

    def _make_plan(self, spec: TicketSpec, feedback: str, agent_run_id: int) -> tuple[Plan, str]:
        self.plans += 1
        self.plan_feedback.append(feedback)
        return Plan.model_validate(self._plan), "abc123"

    def _make_code(
        self, key: str, spec: TicketSpec, plan: Plan, sha: str, agent_run_id: int
    ) -> tuple[DevResult, str, str]:
        self.built = (key, sha, [c.path for c in plan.changes])
        dev = DevResult(
            summary="Added the contact page",
            changed_files=["src/app/page.tsx"],
            problem=self._dev_problem,
        )
        return dev, f"agent/{key}", "" if self._dev_problem else "def456"

    def _open_pr(self, branch: str, title: str, body: str) -> tuple[int, str]:
        self.pr = (branch, title, body)
        return 7, "https://github.com/skher9/agent-playground/pull/7"

    def _make_review(
        self,
        spec: TicketSpec,
        plan: Plan,
        branch: str,
        base: str,
        summary: str,
        previous: Review | None,
        agent_run_id: int,
    ) -> Review:
        assert (branch, base) == ("agent/KAN-4", "abc123")
        self.review_inputs.append((summary, previous))
        return Review.model_validate(self._reviews.pop(0))

    def _make_fix(
        self,
        key: str,
        spec: TicketSpec,
        plan: Plan,
        review: Review,
        branch: str,
        run_id: int,
        base: str,
    ) -> tuple[DevResult, str]:
        assert review.issues[0].problem == "No thanks"
        assert base == "abc123"  # the gate checks the fix since the planned commit
        self.fixed.append(branch)
        dev = DevResult(summary="Added thanks", changed_files=[], problem=self._fix_problem)
        return dev, f"fix{len(self.fixed)}"

    def _make_verify(
        self, key: str, spec: TicketSpec, plan: Plan, branch: str, base: str
    ) -> VerifyResult:
        assert (branch, base) == ("agent/KAN-4", "abc123")
        checks = {"lint": True, "typecheck": True, "unit tests": True, "secrets": True}
        if self._verify_problem:
            return VerifyResult(checks={**checks, "lint": False}, problem=self._verify_problem)
        qa = QaReport(
            summary="One browser test per case",
            cases=[
                {  # type: ignore[list-item]
                    "criterion": 1,
                    "title": "The contact page shows the form",
                    "steps": ["Open /contact"],
                    "expected": "A form",
                    "passed": True,
                }
            ],
            bugs=self._qa_bugs,  # type: ignore[arg-type]
        )
        return VerifyResult(checks=checks, qa=qa, head_sha="ver789")

    @contextmanager
    def _agent_run(self, role: str) -> Iterator[int]:
        self.agent_runs.append(role)
        yield len(self.agent_runs)


def nodes_visited(fakes: Fakes) -> list[str]:
    graph = build_graph()
    updates = graph.stream({"ticket_key": "KAN-4"}, context=fakes.context, stream_mode="updates")
    return [node for update in updates for node in update]


def test_ready_ticket_is_planned_split_into_subtasks_then_developed() -> None:
    fakes = Fakes(READY)
    assert nodes_visited(fakes) == [
        "fetch_ticket", "read_ticket", "plan", "create_subtasks", "develop", "verify", "open_pr",
        "link_pr", "review", "post_review",
    ]  # fmt: skip
    assert fakes.agent_runs == ["ticket_reader", "planner", "developer", "reviewer"]
    # The developer built the plan on the commit the planner looked at
    assert fakes.built == (
        "KAN-4",
        "abc123",
        ["src/app/contact/page.tsx", "src/app/contact/page.test.tsx", "src/app/page.tsx"],
    )
    [subtask] = fakes.subtasks
    assert subtask["summary"] == "[FE] Contact page"
    assert subtask["parent"] == {"key": "KAN-4"}
    assert subtask["issuetype"] == {"name": "Subtask"}
    assert subtask["labels"] == ["mas-agent"]
    assert "src/app/contact/page.tsx" in json.dumps(subtask["description"])


def test_final_state_holds_plan_commit_and_subtasks() -> None:
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=Fakes(READY).context)
    assert final["plan"]["changes"][0]["path"] == "src/app/contact/page.tsx"
    assert final["commit_sha"] == "abc123"
    assert final["subtask_keys"] == ["KAN-11"]
    # verify's commit (browser tests) is the head the PR and review see
    assert (final["branch"], final["head_sha"]) == ("agent/KAN-4", "ver789")
    assert final["dev"]["summary"] == "Added the contact page"
    assert final["pr_url"] == "https://github.com/skher9/agent-playground/pull/7"
    assert final["outcome"] == "ready_to_merge"


def test_pr_describes_the_work_and_jira_links_to_it() -> None:
    fakes = Fakes(READY)
    build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    branch, title, body = fakes.pr
    assert (branch, title) == ("agent/KAN-4", "KAN-4: Add a contact page")
    assert "Ticket: https://x.atlassian.net/browse/KAN-4" in body
    assert "- [x] Visiting /contact shows a form" in body
    assert "- KAN-11: [FE] Contact page" in body
    assert "Added the contact page" in body
    [comment] = fakes.comments
    assert "https://github.com/skher9/agent-playground/pull/7" in json.dumps(comment)


def test_conflicts_go_back_to_jira_and_stop() -> None:
    fakes = Fakes(READY, plan=CONFLICT_PLAN)
    assert nodes_visited(fakes) == ["fetch_ticket", "read_ticket", "plan", "post_conflicts"]
    [comment] = fakes.comments
    assert "No backend to send email — Which service?" in json.dumps(comment, ensure_ascii=False)
    assert fakes.subtasks == []


def test_existing_subtasks_are_reused_not_duplicated() -> None:
    fakes = Fakes(READY, existing_subtasks=("[FE] Contact page",))
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    assert final["subtask_keys"] == ["KAN-50"]
    assert fakes.subtasks == []


def test_subtasks_the_plan_dropped_are_marked_stale() -> None:
    fakes = Fakes(READY, existing_subtasks=("[FE] Contact page", "[BE] Old idea", "[BE] Gone"))
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    assert final["subtask_keys"] == ["KAN-50"]
    swap = {"update": {"labels": [{"remove": "mas-agent"}, {"add": "mas-agent-stale"}]}}
    assert fakes.relabelled == [
        ("/rest/api/3/issue/KAN-51", swap),
        ("/rest/api/3/issue/KAN-52", swap),  # failed (HTTP 500): logged, the run goes on
    ]


def test_same_titled_subtasks_each_get_their_own() -> None:
    [first] = GOOD_PLAN["subtasks"]
    halves = [{**first, "files": first["files"][:1]}, {**first, "files": first["files"][1:]}]
    fakes = Fakes(READY, plan={**GOOD_PLAN, "subtasks": halves})
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    assert [s["summary"] for s in fakes.subtasks] == ["[FE] Contact page", "[FE] Contact page (2)"]
    assert final["subtask_keys"] == ["KAN-11", "KAN-12"]


def test_blocked_ticket_gets_questions_posted_and_stops() -> None:
    fakes = Fakes(BLOCKED)
    assert nodes_visited(fakes) == ["fetch_ticket", "read_ticket", "post_questions"]
    [comment] = fakes.comments
    assert "Which pages are in scope?" in json.dumps(comment)


def test_final_state_holds_spec_and_outcome() -> None:
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=Fakes(BLOCKED).context)
    assert final["ticket"]["summary"] == "Add a contact page"
    assert final["spec"]["status"] == "blocked"
    assert final["outcome"] == "blocked"
    assert final["comment_id"] == "10001"


def test_checkpointer_saves_state_after_every_node() -> None:
    graph = build_graph(checkpointer=InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": "run-1"}}
    graph.invoke({"ticket_key": "KAN-4"}, config, context=Fakes(READY).context)

    saved = graph.get_state(config)
    assert saved.values["outcome"] == "ready_to_merge"
    assert saved.next == ()  # nothing left to run
    # One checkpoint per step, so a crashed run could resume from any of them
    waiting = [state.next for state in reversed(list(graph.get_state_history(config)))]
    assert waiting == [
        ("__start__",),
        ("fetch_ticket",),
        ("read_ticket",),
        ("plan",),
        ("create_subtasks",),
        ("develop",),
        ("verify",),
        ("open_pr",),
        ("link_pr",),
        ("review",),
        ("post_review",),
        (),
    ]


def test_a_crashed_run_resumes_without_redoing_finished_nodes() -> None:
    fakes = Fakes(BLOCKED, fail_posts=1)
    graph = build_graph(checkpointer=InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": "run-2"}}

    with pytest.raises(httpx2.HTTPStatusError):
        graph.invoke({"ticket_key": "KAN-4"}, config, context=fakes.context)
    assert graph.get_state(config).next == ("post_questions",)  # where it stopped

    final = graph.invoke(None, config, context=fakes.context)  # None = continue

    assert final["outcome"] == "blocked"
    assert fakes.model_calls == 1  # the reader was not paid for twice
    assert len(fakes.comments) == 1


def test_rerun_does_not_repost_the_pr_link() -> None:
    """The PR and its Jira link are separate nodes: a failed link resumes at the link
    (the PR isn't opened again), and the link is posted once."""
    fakes = Fakes(READY, fail_posts=1)  # the PR link is the run's first comment
    opened: list[str] = []
    open_pr = fakes.context.open_pr

    def counting_open_pr(branch: str, title: str, body: str) -> tuple[int, str]:
        opened.append(branch)
        return open_pr(branch, title, body)

    context = replace(fakes.context, open_pr=counting_open_pr)
    graph = build_graph(checkpointer=InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": "run-pr"}}
    with pytest.raises(httpx2.HTTPStatusError):
        graph.invoke({"ticket_key": "KAN-4"}, config, context=context)
    assert graph.get_state(config).next == ("link_pr",)

    final = graph.invoke(None, config, context=context)

    assert final["outcome"] == "ready_to_merge"
    assert opened == ["agent/KAN-4"]
    [link] = fakes.comments
    assert "pull/7" in json.dumps(link)


def test_fix_redone_after_a_crash_counts_against_max_fixes() -> None:
    """Every fix try may push, so every try counts: fixes crashing after their push end
    at MAX_FIXES pushes, not one more per crash."""
    fakes = Fakes(READY, reviews=(CHANGES, CHANGES))
    graph = build_graph(checkpointer=InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": "run-fix"}}
    make_fix = fakes.context.make_fix

    def crashing_fix(*args: Any) -> tuple[DevResult, str]:
        make_fix(*args)  # pushed...
        raise RuntimeError("worker died")  # ...then the worker died

    context = replace(fakes.context, make_fix=crashing_fix)
    with pytest.raises(RuntimeError):
        graph.invoke({"ticket_key": "KAN-4"}, config, context=context)
    for _ in range(MAX_FIXES - 1):
        recount_crashed_fix(graph, config)
        with pytest.raises(RuntimeError):
            graph.invoke(None, config, context=context)

    recount_crashed_fix(graph, config)
    final = graph.invoke(None, config, context=context)

    assert len(fakes.fixed) == MAX_FIXES  # pushes
    assert final["fixes"] == MAX_FIXES
    assert final["outcome"] == "needs_human"  # out of rounds: the last review is posted
    assert len(fakes.pr_comments) == 1


def test_approved_review_is_posted_on_the_pr() -> None:
    fakes = Fakes(READY)
    build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    [comment] = fakes.pr_comments
    assert comment.startswith("### 🤖 Review 1: ✅ Approved")


def test_changes_are_fixed_then_reviewed_again() -> None:
    fakes = Fakes(READY, reviews=(CHANGES, APPROVE))
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    assert final["outcome"] == "ready_to_merge"
    assert (final["reviews"], final["fixes"], final["head_sha"]) == (2, 1, "fix1")
    assert fakes.fixed == ["agent/KAN-4"]
    assert fakes.pr_comments[0].startswith("### 🤖 Review 2: ✅ Approved")


def test_a_human_takes_over_after_two_fix_rounds() -> None:
    fakes = Fakes(READY, reviews=(CHANGES, CHANGES, CHANGES))
    graph = build_graph()
    updates = graph.stream({"ticket_key": "KAN-4"}, context=fakes.context, stream_mode="updates")
    visited = [node for update in updates for node in update]
    assert visited[-8:] == [
        "review", "count_fix", "fix", "review", "count_fix", "fix", "review", "post_review",
    ]  # fmt: skip
    [comment] = fakes.pr_comments
    assert "Review 3: 🔧 Changes needed" in comment
    assert "**`src/app/contact/page.tsx`**: No thanks" in comment


def test_reviewer_gets_only_summaries_and_the_previous_review() -> None:
    fakes = Fakes(READY, reviews=(CHANGES, APPROVE))
    build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    (first_summary, first_previous), (second_summary, second_previous) = fakes.review_inputs
    assert (first_summary, first_previous) == ("Added the contact page", None)
    assert second_summary == (
        f"Added the contact page\n\nLatest fixes:\nAdded thanks\n\n{FIX_CHECKS_NOTE}"
    )  # round 2 knows the gate ran again, and that the browser tests didn't
    assert second_previous is not None and second_previous.issues[0].problem == "No thanks"


def test_developer_problem_stops_the_run_for_a_human() -> None:
    fakes = Fakes(READY, dev_problem="The plan's /api/contact route doesn't exist")
    updates = build_graph().stream(
        {"ticket_key": "KAN-4"}, context=fakes.context, stream_mode="updates"
    )
    visited = [node for update in updates for node in update]
    assert visited[-2:] == ["develop", "post_problem"]
    [comment] = fakes.comments
    assert "/api/contact route doesn't exist" in json.dumps(comment)


def test_a_problem_during_a_fix_also_stops_for_a_human() -> None:
    fakes = Fakes(READY, reviews=(CHANGES,), fix_problem="The review asks for a backend")
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    assert final["outcome"] == "needs_human"
    assert "asks for a backend" in json.dumps(fakes.comments[-1])


def paused_run(fakes: Fakes) -> tuple[Any, RunnableConfig]:
    """Start a run that waits for plan approval; return the graph and its config."""
    graph = build_graph(checkpointer=InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": "approval"}}
    graph.invoke({"ticket_key": "KAN-4", "approve_plan": True}, config, context=fakes.context)
    return graph, config


def test_approve_plan_pauses_after_posting_the_plan() -> None:
    fakes = Fakes(READY)
    graph, config = paused_run(fakes)
    saved = graph.get_state(config)
    assert saved.next == ("await_plan_approval",)
    assert saved.interrupts[0].value == {"waiting_for": "plan_approval", "revision": 0}
    assert saved.values["outcome"] == "waiting_for_plan_approval"
    [comment] = fakes.comments
    text = json.dumps(comment)
    assert "Nothing is built until it's approved" in text
    assert "create src/app/contact/page.tsx" in text
    assert fakes.subtasks == [] and fakes.agent_runs == ["ticket_reader", "planner"]


def test_an_approved_plan_is_built() -> None:
    fakes = Fakes(READY)
    graph, config = paused_run(fakes)
    final = graph.invoke(Command(resume={"decision": "approve"}), config, context=fakes.context)
    assert final["outcome"] == "ready_to_merge"
    assert len(fakes.comments) == 2  # the plan, then the PR link: the plan posted once
    assert fakes.plans == 1


def test_revise_plans_again_with_the_feedback_then_waits_again() -> None:
    fakes = Fakes(READY)
    graph, config = paused_run(fakes)
    answer = {"decision": "revise", "feedback": "Reuse the Button component"}
    graph.invoke(Command(resume=answer), config, context=fakes.context)
    assert fakes.plan_feedback == ["", "Reuse the Button component"]
    assert graph.get_state(config).next == ("await_plan_approval",)
    assert len(fakes.comments) == 2  # the revised plan was posted too


def test_a_rejected_plan_ends_the_run() -> None:
    fakes = Fakes(READY)
    graph, config = paused_run(fakes)
    final = graph.invoke(Command(resume={"decision": "reject"}), config, context=fakes.context)
    assert final["outcome"] == "plan_rejected"
    assert graph.get_state(config).next == ()
    assert fakes.subtasks == []


def test_without_approve_plan_there_is_no_pause() -> None:
    assert "post_plan" not in nodes_visited(Fakes(READY))


def test_the_pr_shows_the_checks_and_browser_tests() -> None:
    fakes = Fakes(READY)
    build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    body = fakes.pr[2]
    assert "| lint | ✅ |" in body
    assert "| secrets | ✅ |" in body
    assert "1 test case run in a real browser: 1 passed." in body
    assert "| 1 | The contact page shows the form | 1 | ✅ | – |" in body


def test_a_gate_the_fixer_cannot_fix_stops_for_a_human() -> None:
    fakes = Fakes(READY, verify_problem="Lint rule conflicts with the plan")
    assert nodes_visited(fakes)[-3:] == ["develop", "verify", "post_problem"]
    assert "Lint rule conflicts with the plan" in json.dumps(fakes.comments[-1])
    assert not hasattr(fakes, "pr")


def test_bugs_qa_found_go_to_the_reviewer() -> None:
    bug = {"criterion": 1, "problem": "Submit does nothing", "test": "e2e/contact.spec.ts"}
    fakes = Fakes(READY, qa_bugs=(bug,))
    build_graph().invoke({"ticket_key": "KAN-4"}, context=fakes.context)
    summary, _previous = fakes.review_inputs[0]
    assert "Browser tests (QA agent) found app bugs:\n- criterion 1: Submit does nothing" in summary
    assert "**Bugs found:**" in fakes.pr[2]


def test_post_problem_reads_the_routing_nodes_problem() -> None:
    """A problem from an earlier run in the same thread (its fix round) is never the one
    posted: only the node that just stopped sets it."""
    graph = build_graph(checkpointer=InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": "stale-problem"}}
    first = Fakes(READY, reviews=(CHANGES,), fix_problem="The review asks for a backend")
    graph.invoke({"ticket_key": "KAN-4"}, config, context=first.context)
    second = Fakes(READY, verify_problem="Lint fails in page.tsx")
    final = graph.invoke({"ticket_key": "KAN-4"}, config, context=second.context)
    assert final["outcome"] == "needs_human"
    [comment] = [c for c in second.comments if "needs a human" in json.dumps(c)]
    assert "Lint fails" in json.dumps(comment) and "backend" not in json.dumps(comment)


@pytest.mark.parametrize("box", ["make_plan", "make_code", "make_verify", "make_fix"])
def test_a_pipeline_stop_goes_to_a_human_not_a_crash(box: str) -> None:
    def stop(*_: Any) -> Any:
        raise PipelineStop("The ticket links a Figma design, but no Figma access is set up.")

    fakes = Fakes(READY, reviews=(CHANGES,))
    context = replace(fakes.context, **{box: stop})
    final = build_graph().invoke({"ticket_key": "KAN-4"}, context=context)
    assert final["outcome"] == "needs_human"
    assert "no Figma access" in json.dumps(fakes.comments[-1])
    assert "The run stopped and needs a human" in json.dumps(fakes.comments[-1])


def test_plan_revisions_are_capped() -> None:
    fakes = Fakes(READY)
    graph, config = paused_run(fakes)
    answer = {"decision": "revise", "feedback": "Try again"}
    for n in range(1, MAX_REVISIONS + 1):
        graph.invoke(Command(resume=answer), config, context=fakes.context)
        assert graph.get_state(config).interrupts[0].value["revision"] == n
    final = graph.invoke(Command(resume=answer), config, context=fakes.context)
    assert final["outcome"] == "needs_human"
    assert fakes.plans == MAX_REVISIONS + 1  # the last send-back wasn't planned again
    assert "sent back 3 times" in json.dumps(fakes.comments[-1])


def test_the_plan_comment_links_to_the_run_page() -> None:
    fakes = Fakes(READY)
    graph = build_graph(checkpointer=InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": "linked"}}
    context = replace(fakes.context, run_page="https://site.example/runs/KAN-4")
    graph.invoke({"ticket_key": "KAN-4", "approve_plan": True}, config, context=context)
    assert "reject it on the run's page: https://site.example/runs/KAN-4" in json.dumps(
        fakes.comments[-1]
    )


def test_a_crashed_run_resumes_in_strict_msgpack_mode() -> None:
    """The checkpointer loads only plain data: a whole run's state round-trips through it,
    and a checkpoint naming some other Python type isn't imported and called."""
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

    from orchestrator.checkpoints import strict_serde

    fakes = Fakes(READY, fail_posts=1)
    graph = build_graph(checkpointer=InMemorySaver(serde=strict_serde()))
    config: RunnableConfig = {"configurable": {"thread_id": "strict"}}
    with pytest.raises(httpx2.HTTPStatusError):
        graph.invoke({"ticket_key": "KAN-4"}, config, context=fakes.context)
    final = graph.invoke(None, config, context=fakes.context)
    assert final["outcome"] == "ready_to_merge"
    assert fakes.model_calls == 1

    from agents.quality import QualityFindings  # any importable class stands in for one

    planted = JsonPlusSerializer().dumps_typed(QualityFindings(ran=True))
    assert JsonPlusSerializer().loads_typed(planted) == QualityFindings(ran=True)  # permissive
    assert not isinstance(strict_serde().loads_typed(planted), QualityFindings)
