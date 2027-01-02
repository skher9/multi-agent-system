"""run_ticket(): one full pipeline run for a ticket, with its database records."""

import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from sqlalchemy.orm import Session, sessionmaker

from agents import recordings
from agents.code_graph import Storage, open_code_graph
from agents.design import Design, read_design
from agents.developer import DevResult, Risk, develop_ticket
from agents.gate import VerifyResult, run_gate
from agents.learner import learn_rules
from agents.loop import AgentLoopError, EventSink, ignore_events
from agents.planner import Decision, Plan
from agents.qa import QaReport, qa_ticket
from agents.quality import scan_code
from agents.redact import redact
from agents.repo_tools import RepoTools
from agents.reviewer import Review, review_changes
from agents.ticket_reader import TicketSpec, design_link
from db.models import EventKind
from llm_router.budget import (
    AgentBudgetExceededError,
    BudgetExceededError,
    DailyBudgetExceededError,
    VisitorBudgetExceededError,
)
from llm_router.models import Role
from llm_router.router import LlmRouter
from orchestrator.decisions import PlanDecision
from orchestrator.graph import (
    PipelineStop,
    RunContext,
    RunInput,
    RunState,
    build_graph,
    recount_crashed_fix,
)
from orchestrator.planning import plan_as_in_production
from orchestrator.records import (
    agent_run,
    claim_feature,
    ensure_feature,
    feature_state,
    heartbeat,
    interrupt,
    next_attempt,
    project_rules,
    record_event,
    save_rules,
    update_feature,
)
from orchestrator.routing import reviewer_tier
from services import logs
from services.figma import FigmaClient, FigmaError
from services.github import GitHubClient
from services.jira import TICKET_KEY, JiraClient
from services.workspace import GitIdentity, Workspace

# Author of the agents' commits. GitHub's noreply domain: no real inbox behind it.
AGENT_AUTHOR = GitIdentity(name="Agent Dev Team", email="agent-dev-team@users.noreply.github.com")


logger = logging.getLogger(__name__)


class AlreadyRunningError(Exception):
    """Another run of this ticket is in progress; this one did nothing."""


class NotWaitingError(Exception):
    """A plan decision came for a ticket whose run isn't waiting for one."""


@dataclass(frozen=True)
class Pipeline:
    """Everything a run needs, built once (e.g. by the API or a worker)."""

    factory: sessionmaker[Session]
    jira: JiraClient
    router: LlmRouter
    project_id: int
    # Saves the state after every node so a crashed run can resume. None: no resuming.
    checkpointer: BaseCheckpointSaver[Any] | None = None
    # Needed from the planner on: where code graphs are kept, and the repo agents work on
    storage: Storage | None = None
    repo_url: str = ""
    github_token: str | None = None
    # For opening PRs: the API client and the repo as "owner/name"
    github: GitHubClient | None = None
    repo: str = ""
    # Experiments (backend/experiments) measure the planner, developer and reviewer
    # without the QA agent's browser tests
    skip_qa: bool = False
    # Reads Figma designs linked from tickets. None: tickets with a design can't be built
    figma: FigmaClient | None = None
    # Where people watch QA's recordings (the API's /recordings). Empty: videos aren't kept
    recordings_url: str = ""
    # Seconds a run may take before it stops as "timed_out" (checked at every event). Less
    # than the queue's visibility timeout (workers/celery_app.py), so a job still running
    # is never handed to a second worker.
    run_deadline: float = 40 * 60
    # The website's run page, with {ticket} for the ticket key ("" = no website)
    run_page: str = ""


def open_pr(pipeline: Pipeline, branch: str, title: str, body: str) -> tuple[int, str]:
    if pipeline.github is None or not pipeline.repo:
        raise RuntimeError("opening a PR needs the pipeline's github client and repo")
    base = pipeline.github.default_branch(pipeline.repo)
    pr = pipeline.github.open_pull_request(
        pipeline.repo, head=branch, base=base, title=title, body=body
    )
    return pr.number, pr.url


def step(on_event: EventSink, role: str, text: str) -> None:
    """A plain-words progress line for the run window, for work that has no tool calls."""
    on_event(EventKind.STEP, {"role": role, "text": text})


@contextmanager
def cloned(pipeline: Pipeline, role: str, on_event: EventSink) -> Iterator[Workspace]:
    """A fresh copy of the repo for one box of the pipeline; says how long the clone took
    (each box clones again, so slow clones show up in the timeline)."""
    started = time.monotonic()
    with Workspace.clone(pipeline.repo_url, pipeline.github_token) as workspace:
        step(on_event, role, f"Cloned the repo in {time.monotonic() - started:.0f}s")
        yield workspace


def load_design(
    pipeline: Pipeline, spec: TicketSpec, root: Path, role: Role, on_event: EventSink
) -> Design | None:
    """The ticket's Figma design (its images and icons written into the repo at root),
    or None when the ticket links none."""
    link = design_link(spec)
    if link is None:
        return None
    if pipeline.figma is None:
        raise PipelineStop("The ticket links a Figma design, but no Figma access is set up.")
    step(on_event, role, "Reading the Figma design")
    try:
        design = read_design(pipeline.figma, link, root)
    except FigmaError as error:
        raise PipelineStop(f"Couldn't read the Figma design: {error}") from error
    step(on_event, role, f'Read the design "{design.name}" ({len(design.assets)} images and icons)')
    return design


def planned(plan: Plan) -> set[str]:
    """The paths the approved plan names: the only sensitive files agents may commit."""
    return {change.path for change in plan.changes}


def make_plan(
    pipeline: Pipeline,
    spec: TicketSpec,
    agent_run_id: int,
    feedback: str = "",
    on_event: EventSink = ignore_events,
) -> tuple[Plan, str]:
    """Clone the repo, load (or build) its code graph, and run the planner on it."""
    if pipeline.storage is None or not pipeline.repo_url:
        raise RuntimeError("planning needs the pipeline's storage and repo_url")
    step(on_event, Role.PLANNER, "Cloning the repo")
    with cloned(pipeline, Role.PLANNER, on_event) as workspace:
        step(on_event, Role.PLANNER, "Loading the code map (files, functions, imports)")
        with open_code_graph(
            pipeline.factory, pipeline.storage, pipeline.project_id, workspace
        ) as graph:
            design = load_design(pipeline, spec, workspace.path, Role.PLANNER, on_event)
            step(on_event, Role.PLANNER, "Reading the code to plan the change")
            plan = plan_as_in_production(
                pipeline.router,
                spec,
                workspace,
                graph,
                agent_run_id=agent_run_id,
                feedback=feedback,
                rules=project_rules(pipeline.factory, pipeline.project_id),
                on_event=on_event,
                design=design,
            )
            return plan, graph.commit_sha


def developed(work: Callable[[], DevResult]) -> DevResult:
    """The developer's result; a developer that never produced a valid finish becomes a
    problem for a human (a Jira comment), not a crashed run."""
    try:
        return work()
    except AgentLoopError as exc:
        return DevResult(
            summary="", changed_files=[], problem=f"The developer couldn't finish: {exc}"
        )


def make_code(
    pipeline: Pipeline,
    ticket_key: str,
    spec: TicketSpec,
    plan: Plan,
    commit_sha: str,
    agent_run_id: int,
    on_event: EventSink = ignore_events,
) -> tuple[DevResult, str, str]:
    """Clone at the planned commit and build the plan on agent/<ticket>, one subtask at a
    time (BE before FE, as planned), one commit each; then push.

    If the developer stops with a problem, nothing is pushed and the result carries it.
    """
    if not pipeline.repo_url:
        raise RuntimeError("developing needs the pipeline's repo_url")
    branch = f"agent/{ticket_key}"
    summaries: list[str] = []
    changed: set[str] = set()
    decisions: list[Decision] = []
    risks: list[Risk] = []
    head = ""
    step(on_event, Role.DEVELOPER, "Cloning the repo")
    with cloned(pipeline, Role.DEVELOPER, on_event) as workspace:
        workspace.create_branch(branch, start=commit_sha)
        # Its images and icons go in with the first subtask's commit
        design = load_design(pipeline, spec, workspace.path, Role.DEVELOPER, on_event)
        for number, subtask in enumerate(plan.subtasks, start=1):
            step(
                on_event,
                Role.DEVELOPER,
                f"Building subtask {number} of {len(plan.subtasks)}:"
                f" [{subtask.area}] {subtask.title}",
            )
            dev = developed(
                partial(
                    develop_ticket,
                    pipeline.router,
                    spec,
                    plan,
                    workspace,
                    agent_run_id=agent_run_id,
                    subtask=subtask,
                    rules=project_rules(pipeline.factory, pipeline.project_id),
                    earlier=list(summaries),
                    design=design,
                    on_event=on_event,
                )
            )
            if dev.problem:
                return dev, branch, ""
            label = f"[{subtask.area}] {subtask.title}"
            summaries.append(f"**{label}**\n{dev.summary}")
            changed.update(dev.changed_files)
            decisions += dev.decisions
            risks += dev.risks
            head = (
                workspace.commit_all(
                    f"{ticket_key}: {label}\n\n{dev.summary}", AGENT_AUTHOR, allowed=planned(plan)
                )
                or head
            )
        if not head:
            raise PipelineStop("The developer finished without changing any files.")
        # replace: the branch is ours; a rerun after a crash builds it again from scratch
        step(on_event, Role.DEVELOPER, f"Pushing the branch {branch}")
        workspace.push(branch, replace=True)
    result = DevResult(
        summary="\n\n".join(summaries),
        changed_files=sorted(changed),
        decisions=decisions,
        risks=risks,
    )
    return result, branch, head


def make_review(
    pipeline: Pipeline,
    spec: TicketSpec,
    plan: Plan,
    branch: str,
    base_sha: str,
    dev_summary: str,
    previous: Review | None,
    run_id: int,
    on_event: EventSink = ignore_events,
) -> Review:
    """Clone, switch to the agent's branch, and review it against the planned commit."""
    step(on_event, Role.REVIEWER, f"Reading the changes on {branch}")
    with cloned(pipeline, Role.REVIEWER, on_event) as workspace:
        workspace.checkout(branch)
        design = load_design(pipeline, spec, workspace.path, Role.REVIEWER, on_event)
        return review_changes(
            pipeline.router,
            spec,
            plan,
            workspace,
            base_sha,
            agent_run_id=run_id,
            dev_summary=dev_summary,
            previous=previous,
            rules=project_rules(pipeline.factory, pipeline.project_id),
            design=design,
            on_event=on_event,
            strong_reason=reviewer_tier(plan, 1 if previous is None else 2),
        )


def make_fix(
    pipeline: Pipeline,
    ticket_key: str,
    spec: TicketSpec,
    plan: Plan,
    review: Review,
    branch: str,
    run_id: int,
    on_event: EventSink = ignore_events,
    *,
    base_sha: str = "",
) -> tuple[DevResult, str]:
    """Clone the agent's branch, fix the review's issues, commit on top and push.
    base_sha (the planned commit): the fix's finish must pass the whole gate, like
    verify's, not only the checks (none given: only the checks)."""
    step(on_event, Role.DEVELOPER, f"Fixing {len(review.issues)} review comment(s)")
    with cloned(pipeline, Role.DEVELOPER, on_event) as workspace:
        workspace.checkout(branch)
        tools = RepoTools(workspace, typecheck_after_edit=False)
        deletions = {c.path for c in plan.changes if c.action == "delete"}

        def gate_failures() -> list[str]:
            if error := tools.install():
                return [f"installing the packages failed:\n{error}"]
            return run_gate(tools, workspace, base_sha, deletions).failures

        dev = developed(
            partial(
                develop_ticket,
                pipeline.router,
                spec,
                plan,
                workspace,
                agent_run_id=run_id,
                review=review,
                check=gate_failures if base_sha else None,
                rules=project_rules(pipeline.factory, pipeline.project_id),
                on_event=on_event,
            )
        )
        if dev.problem:
            return dev, ""  # stopped for a human: nothing to commit
        head = workspace.commit_all(
            f"{ticket_key}: review fixes\n\n{dev.summary}", AGENT_AUTHOR, allowed=planned(plan)
        )
        if head is None:
            raise PipelineStop("The developer finished the fixes without changing any files.")
        workspace.push(branch)  # on top of the reviewed commit: the PR shows the fix
    return dev, head


def make_verify(
    pipeline: Pipeline,
    ticket_key: str,
    spec: TicketSpec,
    plan: Plan,
    branch: str,
    base_sha: str,
    start_agent: Callable[[str], AbstractContextManager[int]],
    events: Callable[[int], EventSink],
) -> VerifyResult:
    """Clone the agent's branch and check it before a PR opens (see agents/gate.py):
    1. the gate (lint, typecheck, unit tests, placeholder and secret scans);
    2. if it fails, the fixer agent, whose finish must pass the gate;
    3. the QA agent's browser tests, one or more per criterion.
    Each agent's work is its own commit; then one push.
    """
    started = time.monotonic()
    with Workspace.clone(pipeline.repo_url, pipeline.github_token) as workspace:
        clone_seconds = time.monotonic() - started
        workspace.checkout(branch)
        tools = RepoTools(workspace, typecheck_after_edit=False)
        if error := tools.install():
            # The tail holds the error; redacted, since it goes on the ticket
            raise PipelineStop(
                f"Installing the project's packages failed:\n{redact(error)[-2000:]}"
            )
        deletions = {c.path for c in plan.changes if c.action == "delete"}
        gate = run_gate(tools, workspace, base_sha, deletions)
        fixer_summary = ""
        if not gate.ok:
            latest = [gate]  # the gate as the fixer's finish last ran it

            def gate_failures() -> list[str]:
                latest[0] = run_gate(tools, workspace, base_sha, deletions)
                return latest[0].failures

            with start_agent(Role.FIXER) as run_id:
                dev = developed(
                    partial(
                        develop_ticket,
                        pipeline.router,
                        spec,
                        plan,
                        workspace,
                        agent_run_id=run_id,
                        failures=gate.failures,
                        check=gate_failures,
                        role=Role.FIXER,
                        rules=project_rules(pipeline.factory, pipeline.project_id),
                        on_event=events(run_id),
                    )
                )
            if dev.problem:
                return VerifyResult(checks=gate.passed, problem=dev.problem)
            # The fixer's finish runs the whole gate (check above), so its last result is
            # the gate as it stands. Never report checks as passed that nobody saw pass.
            if not latest[0].ok:
                return VerifyResult(
                    checks=latest[0].passed,
                    problem="The fixer finished, but the final checks still fail:\n"
                    + "\n".join(latest[0].failures),
                )
            gate = latest[0]
            fixer_summary = dev.summary
            workspace.commit_all(
                f"{ticket_key}: fix the final checks\n\n{dev.summary}",
                AGENT_AUTHOR,
                allowed=planned(plan),
            )
        qa = None
        notes = list(gate.notes)
        try:
            if pipeline.skip_qa:
                raise _SkipQa
            with start_agent(Role.QA) as run_id:
                # No agent runs during the clone and the gate: their times show here
                step(
                    events(run_id),
                    Role.QA,
                    f"Cloned the repo in {clone_seconds:.0f}s. {tools.time_summary()}".strip(),
                )
                qa, qa_files, videos = qa_ticket(
                    pipeline.router,
                    spec,
                    plan,
                    workspace,
                    agent_run_id=run_id,
                    rules=project_rules(pipeline.factory, pipeline.project_id),
                    on_event=events(run_id),
                    record_to=workspace.path.parent / "recordings",
                )
                qa = keep_recordings(pipeline, qa, videos)
                # The website's run page shows these: each case, its result, its video
                passed = sum(case.passed is True for case in qa.cases)
                events(run_id)(
                    EventKind.STEP,
                    {
                        "role": Role.QA,
                        "text": f"Tested {len(qa.cases)} cases in the browser: {passed} passed",
                        "tests": [case.model_dump() for case in qa.cases],
                    },
                )
            if qa_files:
                workspace.commit_all(
                    f"{ticket_key}: browser tests\n\n{qa.summary}",
                    AGENT_AUTHOR,
                    allowed=planned(plan),
                )
                # QA's tests came after the gate: its repeats are notes for the reviewer
                after_qa = scan_code(workspace, workspace.diff(base_sha))
                notes = [*after_qa.duplication, *after_qa.notes]
        except _SkipQa:
            pass
        except Exception:
            # QA is evidence, not a gate: whatever stopped it (no valid answer, a bad
            # report, its budget), the built branch still gets its PR, which says QA
            # couldn't finish. (A run that must stop raises RunStopped, not an Exception.)
            logger.warning("%s: QA didn't finish", ticket_key, exc_info=True)
            qa = None
            workspace.discard_changes()
        workspace.push(branch)
        return VerifyResult(
            checks=gate.passed,
            fixer_summary=fixer_summary,
            qa=qa,
            head_sha=workspace.head_sha(),
            notes=notes,
        )


def keep_recordings(pipeline: Pipeline, qa: QaReport, videos: list[Path | None]) -> QaReport:
    """Upload each test case's video and put its link on the case. The link holds a long
    random token: whoever has the PR can watch, nobody can guess another run's videos.
    A failed upload never fails the run: the cases just have no recording."""
    if pipeline.storage is None or not pipeline.recordings_url or not any(videos):
        return qa
    try:
        names = recordings.publish(pipeline.storage, videos, secrets.token_urlsafe(24))
    except Exception:  # storage is evidence, not the work: keep going without videos
        logger.warning("recordings weren't uploaded", exc_info=True)
        return qa
    base = pipeline.recordings_url.rstrip("/")
    cases = [
        case.model_copy(update={"video": f"{base}/{name}" if name else ""})
        for case, name in zip(qa.cases, names, strict=True)
    ]
    return qa.model_copy(update={"cases": cases})


class _SkipQa(Exception):  # noqa: N818  (a jump out of the QA block, not an error)
    pass


class NotMergedError(Exception):
    """Rules are learned only from merged PRs: what a human finally accepted."""


def learn_from_pr(pipeline: Pipeline, number: int) -> list[str]:
    """Turn people's comments on a merged agent PR into rules for this project; return
    the new ones. The model call is charged to the PR's ticket (from its title)."""
    if pipeline.github is None or not pipeline.repo:
        raise RuntimeError("learning needs the pipeline's github client and repo")
    pr = pipeline.github.pull_request(pipeline.repo, number)
    if not pr.merged:
        raise NotMergedError(f"PR #{number} isn't merged")
    key = TICKET_KEY.match(pr.title)
    if key is None:
        raise ValueError(f"PR #{number}'s title doesn't start with a ticket key: {pr.title!r}")
    comments = pipeline.github.human_comments(pipeline.repo, number)
    if not comments:
        return []
    feature_id = ensure_feature(pipeline.factory, pipeline.project_id, key.group(0))
    existing = project_rules(pipeline.factory, pipeline.project_id)
    with agent_run(pipeline.factory, feature_id, Role.LEARNER) as run_id:
        rules = learn_rules(pipeline.router, comments, existing, agent_run_id=run_id)
    pairs = [(r.rule, r.why) for r in rules]
    save_rules(pipeline.factory, pipeline.project_id, pairs, pr.url)
    return [r.rule for r in rules]


def comment_pr(pipeline: Pipeline, number: int, body: str) -> None:
    if pipeline.github is None or not pipeline.repo:
        raise RuntimeError("commenting needs the pipeline's github client and repo")
    pipeline.github.comment_on_pull_request(pipeline.repo, number, body)


class RunStopped(BaseException):
    """The run must stop now, wherever it is. A BaseException, like KeyboardInterrupt, so
    no `except Exception` in an agent or tool can swallow it; run_ticket catches it."""


class LostClaim(RunStopped):  # noqa: N818
    """Another run holds the ticket now (it took over a claim that looked dead)."""


class RunTimedOut(RunStopped):  # noqa: N818
    """The run went past its deadline."""


class Interrupted(RunStopped):  # noqa: N818
    """The worker is shutting down: the run stops and its job goes back on the queue."""


HEARTBEAT_EVERY = 30.0  # seconds between heartbeats while agents work
_clock = time.monotonic  # the lease's clock (tests move it forward)


class Lease:
    """This run's claim on the ticket. beat() renews it and raises RunStopped when the run
    must stop: the claim was lost, the deadline passed, or the worker is shutting down.
    Called from the run's event sinks, so a stop lands at the next box or tool call."""

    def __init__(
        self, factory: sessionmaker[Session], feature_id: int, token: str, deadline: float
    ):
        self.factory, self.feature_id, self.token = factory, feature_id, token
        self._ends = _clock() + deadline
        self._last_beat = _clock()
        self._stopping = False

    def beat(self, *, now: bool = False) -> None:
        if self._stopping:
            raise Interrupted
        if _clock() > self._ends:
            raise RunTimedOut
        if now or _clock() - self._last_beat >= HEARTBEAT_EVERY:
            if not heartbeat(self.factory, self.feature_id, self.token):
                raise Interrupted if self._stopping else LostClaim
            self._last_beat = _clock()

    def interrupt(self) -> None:
        """From the worker's shutdown handler (another thread): give the ticket up at once
        (claimable and resumable), and stop the run at its next event."""
        self._stopping = True
        interrupt(self.factory, self.feature_id, self.token)


_live: set[Lease] = set()
_live_lock = threading.Lock()


def interrupt_live_runs() -> int:
    """Stop every run this process is running (the worker is shutting down); how many."""
    with _live_lock:
        leases = list(_live)
    for lease in leases:
        lease.interrupt()
    return len(leases)


# A run whose last run stopped partway for one of these reasons carries on from its
# checkpoint; any other ending means the next run starts fresh. "running": a dead run's
# claim that this run took over.
RESUMABLE = {"failed", "interrupted", "timed_out", "running"}
# Plain sentences for the run window about why a run ended early. Other errors show only
# their type: their messages may hold details visitors shouldn't see.
BUDGET_MESSAGES: dict[type[BudgetExceededError], str] = {
    VisitorBudgetExceededError: "Today's runs for visitors are used up. Try again tomorrow.",
    DailyBudgetExceededError: "The demo has used today's model budget. Try again tomorrow.",
    AgentBudgetExceededError: "One agent used its whole budget for its turn, so the run stopped.",
    BudgetExceededError: "This ticket used its model budget, so the run stopped.",
}


def thread_id(feature_id: int, attempt: int) -> str:
    """The checkpoint thread of one fresh run of a ticket. The first keeps the old name,
    so runs saved before attempts were counted still resume."""
    return f"feature-{feature_id}" if attempt == 0 else f"feature-{feature_id}-{attempt}"


def run_ticket(
    pipeline: Pipeline,
    ticket_key: str,
    *,
    approve_plan: bool = False,
    plan_decision: PlanDecision | None = None,
    figma_url: str = "",
) -> RunState:
    """Run the graph for one ticket and save where it ended on the ticket's feature.

    If the ticket's last run crashed partway (failed, timed out, interrupted) with the
    same options, this continues from the box that didn't finish. Otherwise it starts a
    fresh run: nothing of an earlier run (its fix rounds, its problem, a rejected plan's
    feedback) carries over.
    approve_plan: pause after planning until a human decides; plan_decision is that
    decision, and resumes the paused run. A paused run given no decision stays paused.
    Raises AlreadyRunningError if another run of the ticket hasn't finished, and
    NotWaitingError for a decision when no plan (or not that plan) is waiting.
    A run that must stop (lost claim, deadline, shutdown) returns outcome "lost_claim",
    "timed_out" or "interrupted"; one out of model budget returns "budget_used".
    """
    if (approve_plan or plan_decision) and pipeline.checkpointer is None:
        raise ValueError("pausing for plan approval needs a checkpointer")
    feature_id = ensure_feature(pipeline.factory, pipeline.project_id, ticket_key)
    logs.set_fields(ticket=ticket_key, feature_id=feature_id)
    before, attempt = feature_state(pipeline.factory, feature_id)
    token = claim_feature(pipeline.factory, feature_id)
    if token is None:
        raise AlreadyRunningError(ticket_key)
    lease = Lease(pipeline.factory, feature_id, token, pipeline.run_deadline)
    with _live_lock:
        _live.add(lease)

    def event(kind: EventKind, data: dict[str, Any]) -> None:
        record_event(pipeline.factory, feature_id, kind, data)

    def set_status(status: str, title: str | None = None) -> None:
        update_feature(pipeline.factory, feature_id, status=status, title=title, run_token=token)

    run = _Run(pipeline, ticket_key, feature_id, lease, event, set_status)
    try:
        return run.drive(before, attempt, approve_plan, plan_decision, figma_url)
    except LostClaim:
        logger.warning("%s: another run took the ticket over; this one stopped", ticket_key)
        return cast(RunState, {"outcome": "lost_claim"})
    except Interrupted:
        event(EventKind.RUN_FAILED, {"error": "interrupted", "message": INTERRUPTED})
        return cast(RunState, {"outcome": "interrupted"})
    except RunTimedOut:
        set_status("timed_out")
        minutes = round(pipeline.run_deadline / 60)
        message = f"The run went past its {minutes}-minute limit, so it stopped."
        event(EventKind.RUN_FAILED, {"error": "timed_out", "message": message})
        return cast(RunState, {"outcome": "timed_out"})
    except NotWaitingError:
        raise
    except BudgetExceededError as exc:
        # A finished run, not a crash: the next run starts fresh, never resumes into it
        set_status("budget_used")
        message = next(m for kind, m in BUDGET_MESSAGES.items() if isinstance(exc, kind))
        event(EventKind.RUN_ENDED, {"outcome": "budget_used", "message": message})
        return cast(RunState, {"outcome": "budget_used"})
    except BaseException as exc:
        # The traceback goes to the logs; the timeline keeps only the error's type
        logger.exception("%s: run failed", ticket_key)
        set_status("failed")
        event(EventKind.RUN_FAILED, {"error": type(exc).__name__})
        raise
    finally:
        with _live_lock:
            _live.discard(lease)


INTERRUPTED = "The server restarted during the run. It carries on from where it stopped."


@dataclass
class _Run:
    """One run_ticket call's graph drive, with its lease and its status writes."""

    pipeline: Pipeline
    ticket_key: str
    feature_id: int
    lease: Lease
    event: Callable[[EventKind, dict[str, Any]], None]
    set_status: Callable[..., None]

    def watched(self, kind: EventKind, data: dict[str, Any], run_id: int | None = None) -> None:
        """An agent's event: renews the lease (or stops the run), then goes on the
        timeline, tagged with its agent run."""
        self.lease.beat()
        record_event(self.pipeline.factory, self.feature_id, kind, data, agent_run_id=run_id)

    def agent_events(self, run_id: int) -> EventSink:
        return lambda kind, data: self.watched(kind, data, run_id)

    def context(self) -> RunContext:
        pipeline, events = self.pipeline, self.agent_events

        def start_agent(role: str) -> AbstractContextManager[int]:
            return agent_run(pipeline.factory, self.feature_id, role)

        return RunContext(
            jira=pipeline.jira,
            router=pipeline.router,
            agent_run=start_agent,
            make_plan=lambda spec, feedback, run_id: make_plan(
                pipeline, spec, run_id, feedback, events(run_id)
            ),
            make_code=lambda key, spec, plan, sha, run_id: make_code(
                pipeline, key, spec, plan, sha, run_id, events(run_id)
            ),
            open_pr=lambda branch, title, body: open_pr(pipeline, branch, title, body),
            make_review=lambda spec, plan, branch, base, summary, previous, run_id: make_review(
                pipeline, spec, plan, branch, base, summary, previous, run_id, events(run_id)
            ),
            make_fix=lambda key, spec, plan, review, branch, run_id, base: make_fix(
                pipeline, key, spec, plan, review, branch, run_id, events(run_id), base_sha=base
            ),
            comment_pr=lambda number, body: comment_pr(pipeline, number, body),
            make_verify=lambda key, spec, plan, branch, base: make_verify(
                pipeline, key, spec, plan, branch, base, start_agent, events
            ),
            run_page=pipeline.run_page.format(ticket=self.ticket_key),
        )

    @staticmethod
    def crashed(saved: Any, before: str) -> bool:
        """The thread's last run stopped partway (state.next lists the boxes still to
        run) for a reason worth resuming from."""
        return saved is not None and bool(saved.next) and before in RESUMABLE

    def drive(
        self,
        before: str,
        attempt: int,
        approve_plan: bool,
        plan_decision: PlanDecision | None,
        figma_url: str,
    ) -> RunState:
        pipeline, ticket_key = self.pipeline, self.ticket_key
        graph = build_graph(pipeline.checkpointer)
        config = _config(self.feature_id, attempt)
        saved = graph.get_state(config) if pipeline.checkpointer is not None else None
        waiting = saved is not None and bool(saved.interrupts)  # paused for a plan decision
        graph_input: RunInput | Command[Any] | None
        if plan_decision is not None and not waiting and self.crashed(saved, before):
            # The decision was taken, then the run stopped (a deploy): its job, back on
            # the queue, carries the run on from where it stopped. No revision check: the
            # API queues decisions only while a plan waits, so only that job gets here
            recount_crashed_fix(graph, config)
            graph_input = None
        elif plan_decision is not None:
            asked = saved.interrupts[0].value if saved is not None and waiting else None
            if not isinstance(asked, dict) or (
                plan_decision.revision is not None
                and plan_decision.revision != asked.get("revision", 0)
            ):  # nothing waits, or the human answered a plan that was replaced since
                self.set_status(before if before != "running" else _status(saved))
                raise NotWaitingError(ticket_key)
            # The answer becomes what interrupt() returns inside await_plan_approval
            graph_input = Command(resume=plan_decision.model_dump(exclude={"revision"}))
            self.event(EventKind.PLAN_DECIDED, plan_decision.model_dump(exclude_none=True))
        elif waiting:
            self.set_status("waiting_for_plan_approval")
            return cast(RunState, saved.values if saved else {})
        elif (
            self.crashed(saved, before)
            and saved is not None
            and saved.values.get("approve_plan", False) == approve_plan
            and saved.values.get("figma_url", "") == figma_url
        ):
            recount_crashed_fix(graph, config)
            graph_input = None  # None tells LangGraph "continue from the checkpoint"
        else:
            if saved is not None and saved.values:  # this thread has a run in it: a new one
                attempt = next_attempt(pipeline.factory, self.feature_id, self.lease.token) or 0
                if not attempt:
                    raise LostClaim
                config = _config(self.feature_id, attempt)
            graph_input = {
                "ticket_key": ticket_key,
                "approve_plan": approve_plan,
                "figma_url": figma_url,
            }
        final: dict[str, Any] = {}
        self.event(EventKind.RUN_STARTED, {"resumed": graph_input is None})
        # "tasks" says a box started (its finish comes as "updates" too); "updates" says
        # which box just finished; "values" is the state after it. durability="sync" saves
        # each box before the next starts, so a crash never redoes a box that finished
        # (and its pushes or comments). Only with a checkpointer: LangGraph fails without.
        for mode, chunk in graph.stream(
            graph_input,
            config,
            context=self.context(),
            stream_mode=["tasks", "updates", "values"],
            durability="sync" if pipeline.checkpointer is not None else None,
        ):
            if mode == "tasks":
                task = cast(dict[str, Any], chunk)
                if "result" not in task:  # a start; results are covered by "updates"
                    self.lease.beat(now=True)
                    self.event(EventKind.NODE_STARTED, {"node": task["name"]})
            elif mode == "updates":
                self.lease.beat(now=True)
                for node in cast(dict[str, Any], chunk):
                    if node == "__interrupt__":  # the pause itself, not a box
                        continue
                    logger.info("%s: finished %s", ticket_key, node)
                    finished: dict[str, Any] = {"node": node}
                    update = cast(dict[str, Any], chunk)[node]
                    if isinstance(update, dict):
                        finished |= _what_the_window_shows(update)
                        if ticket := update.get("ticket"):
                            # The title shows from the start, not only once the run ends
                            self.set_status("running", f"{ticket_key}: {ticket['summary']}")
                    self.event(EventKind.NODE_FINISHED, finished)
            else:
                final = cast(dict[str, Any], chunk)
        paused = graph.get_state(config).interrupts if pipeline.checkpointer is not None else ()
        if paused:
            asked = paused[0].value if isinstance(paused[0].value, dict) else {}
            self.event(
                EventKind.RUN_PAUSED,
                {"waiting_for": "plan_approval", "revision": asked.get("revision", 0)},
            )
        else:
            self.event(EventKind.RUN_ENDED, {"outcome": final["outcome"]})
        self.set_status(final["outcome"], f"{ticket_key}: {final['ticket']['summary']}")
        return cast(RunState, final)


def _config(feature_id: int, attempt: int) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id(feature_id, attempt)}}


def _status(saved: Any) -> str:
    """The feature's status to put back when a call changes nothing."""
    if saved is None or not saved.values:
        return "new"
    return str(saved.values.get("outcome", "failed"))


def _what_the_window_shows(update: dict[str, Any]) -> dict[str, Any]:
    """The few facts from a finished box that the run window prints: the ticket's
    title, the reader's verdict, the PR's address."""
    shown: dict[str, Any] = {}
    if ticket := update.get("ticket"):
        shown["summary"] = ticket["summary"]
    if spec := update.get("spec"):
        shown["ticket_status"] = spec["status"]
        shown["criteria"] = len(spec["acceptance_criteria"])
        shown["questions"] = len(spec["questions"])
        if spec["questions"]:  # the run window shows them, so the author can answer
            shown["asked"] = spec["questions"]
    if update.get("pr_url"):
        shown["pr_url"] = update["pr_url"]
    return shown
