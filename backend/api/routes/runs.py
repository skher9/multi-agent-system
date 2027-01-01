"""Start a pipeline run for a Jira ticket, answer a run paused for plan approval, or
read a run's timeline for the live run window. The run happens in a worker, not here.

A run works on the demo project (project_id left out) or on the user's own project
(orchestrator/projects.py). Users see the demo's runs and their own, nobody else's.

Check on it with GET /jobs/{job_id}; its result is where the run ended (e.g. "blocked").
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import AfterValidator, BaseModel, StringConstraints
from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from api.auth import CurrentUser, User, current_user, is_owner
from api.config import Settings, get_settings
from api.db import SessionFactory, session_factory
from api.ratelimit import rate_limit
from api.routes.jobs import JobStarted
from db.models import AgentRun, DemoRun, EventKind, Feature, LlmCall, Project, RunEvent, Task
from db.models import User as UserRow
from orchestrator.credits import NoRunsLeftError, queue_job, refund_job, runs_left
from orchestrator.decisions import PlanDecision
from orchestrator.projects import (
    demo_project_id,
    ensure_user,
    integrations,
    own_project,
    record_demo_run,
    runs_visible_to,
    started_demo_run,
    visible_project_ids,
)
from orchestrator.records import STALE_AFTER, ensure_feature, ensure_project, is_running
from services.figma import find_link
from services.jira import TICKET_KEY, JiraClient, text_to_adf
from services.workspace import github_remote
from workers.celery_app import celery_app

# Logged-in website users only (api/auth.py)
router = APIRouter(prefix="/runs", tags=["runs"], dependencies=[Depends(current_user)])


# Checked here too, so a bad key gets a 422 now instead of a failed job later
TicketKey = Annotated[str, StringConstraints(pattern=f"^{TICKET_KEY.pattern}$")]
# Which project: left out = the demo
ProjectId = Annotated[int | None, Query(ge=1)]
# Starting runs (both routes count together) and answering plans, per user
RUN_LIMIT = rate_limit("runs", 10, 60 * 60)
DECISION_LIMIT = rate_limit("plan-decision", 30, 60 * 60)


def _a_figma_link(value: str) -> str:
    link = find_link(value)
    if value and (link is None or link.url != value):
        raise ValueError("not a Figma design link")
    return value


# A Figma frame to build the screen from (agents/design.py); "" = none
FigmaUrl = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=500), AfterValidator(_a_figma_link)
]


class RunRequest(BaseModel):
    ticket: TicketKey
    approve_plan: bool = False  # pause after planning until a human decides
    figma_url: FigmaUrl = ""
    project_id: int | None = None  # the user's own project; None = the demo


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[RUN_LIMIT])
def start_run(body: RunRequest, user: CurrentUser) -> JobStarted:
    """Queue a run of an existing ticket. 202 = accepted, not finished. Each run uses one
    of the account's free runs (403 when none are left), and a ticket already running
    or waiting for a plan decision gets 409. On the user's own project, the ticket must
    be in their Jira project, and their runs share a daily budget (429 past it). On the
    demo, a ticket can be run only by the account that wrote it (POST /runs/new); the
    owner may run any."""
    if body.project_id is not None:
        _check_own_run(user, body.project_id, body.ticket)
    factory = session_factory()  # opened after the request is validated: a bad one gets 422
    user_id = ensure_user(factory, user.id, user.email)
    with factory() as session:
        project_id = body.project_id or demo_project(factory, session, get_settings())
        if body.project_id is None and not is_owner(user):
            if not started_demo_run(session, user_id, body.ticket):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "demo tickets belong to the account that wrote them: describe your "
                    "change to start your own",
                )
        if is_running(session, project_id, body.ticket):
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"{body.ticket} is already running: watch it live"
            )
        waiting = _status_of(session, project_id, body.ticket)
        if waiting == "waiting_for_plan_approval":
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{body.ticket} has a plan waiting for your answer: approve, revise or reject it",
            )
        # Its job is back on the queue: no second run or charge (unless that job was lost:
        # an interrupted ticket quiet for STALE_AFTER runs again, like a dead "running")
        if waiting == "interrupted" and _recent(session, project_id, body.ticket):
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"{body.ticket} is resuming by itself: watch it live"
            )
    args = [body.ticket, body.approve_plan, body.figma_url, body.project_id]
    job_id = queue(factory, user_id, user, project_id, body.ticket, "run_ticket", args)
    return JobStarted(job_id=job_id)


class NewTicketRequest(BaseModel):
    """A change to the demo app, described the way you'd write a ticket."""

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=120)]
    details: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=20, max_length=4000)
    ]
    approve_plan: bool = False
    figma_url: FigmaUrl = ""


class TicketStarted(JobStarted):
    ticket: str  # the Jira key made for it, e.g. KAN-21


VISITOR_LABEL = "visitor-request"


@router.post("/new", status_code=status.HTTP_202_ACCEPTED, dependencies=[RUN_LIMIT])
def new_ticket_run(body: NewTicketRequest, user: CurrentUser) -> TicketStarted:
    """Write a new ticket on the demo project and run it. The ticket, its run and its pull
    request are this account's alone. Uses one free run (403 when none are left)."""
    settings = get_settings()
    factory = session_factory()
    user_id = ensure_user(factory, user.id, user.email)
    # Checked before the ticket is written, so a "no runs left" leaves no ticket behind
    if not is_owner(user):
        check_visitor_budget(factory, settings)
        if runs_left(factory, user_id, settings.free_runs) <= 0:
            raise _no_runs_left(settings.free_runs)
    with factory() as session:
        project_id = demo_project(factory, session, settings)
    jira = demo_jira(settings)
    try:
        ticket = jira.create_ticket(
            demo_project_key(settings),
            body.title,
            text_to_adf(f"{body.details}\n\nWritten by a visitor on Agent Dev Team."),
            [VISITOR_LABEL],
        )
    finally:
        jira.close()
    record_demo_run(factory, user_id, ticket)  # theirs, before anything can show it
    args = [ticket, body.approve_plan, body.figma_url, None]
    job_id = queue(factory, user_id, user, project_id, ticket, "run_ticket", args)
    return TicketStarted(job_id=job_id, ticket=ticket)


def queue(
    factory: sessionmaker[Session],
    user_id: int,
    user: User,
    project_id: int,
    ticket: str,
    task: str,
    args: list[Any],
    *,
    charge: bool = True,
) -> str:
    """Queue a job for the ticket and return its id. With charge, it uses one of the
    account's free runs (403 when none are left; the owner has no limit), given back by
    the worker if nothing gets built, or here if the job can't be queued.

    The job id is made here and recorded on the ticket first: a job the ticket no longer
    names (a double click queued another) is dropped by the worker (workers/tasks.py)."""
    settings = get_settings()
    free_runs = settings.free_runs
    limit = free_runs if charge and not is_owner(user) else None
    if limit is not None:
        check_visitor_budget(factory, settings)
    job_id = str(uuid.uuid4())
    feature_id = ensure_feature(factory, project_id, ticket)
    try:
        queue_job(factory, feature_id, job_id, user_id=user_id, free_runs=limit)
    except NoRunsLeftError:
        raise _no_runs_left(free_runs) from None
    try:
        celery_app.send_task(task, args=args, task_id=job_id)
    except Exception:
        refund_job(factory, job_id)
        raise
    return job_id


def check_visitor_budget(factory: sessionmaker[Session], settings: Settings) -> None:
    """429 once visitors' runs have spent their share of the day's model budget, so
    visitors can't use up the owner's runs too."""
    if visitor_spend_today(factory, settings) >= settings.visitor_daily_budget_inr:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Today's runs for visitors are used up. Watch a replay, or come back tomorrow",
        )


def _no_runs_left(free_runs: int) -> HTTPException:
    return HTTPException(
        status.HTTP_403_FORBIDDEN,
        f"You've used your {free_runs} free runs. Watch the replay, or ask for more",
    )


def demo_project(factory: sessionmaker[Session], session: Session, settings: Settings) -> int:
    """The demo project's id, made now if no run has made it yet (503 when the demo
    isn't set up)."""
    found = demo_project_id(session, settings)
    if found is not None:
        return found
    if not (settings.agent_repo and settings.agent_owner_email):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the demo isn't set up")
    return ensure_project(
        factory,
        owner_email=settings.agent_owner_email,
        name=settings.agent_repo.split("/")[1],
        repo_url=github_remote(settings.agent_repo),
    )


def _recent(session: Session, project_id: int, ticket: str) -> bool:
    changed = session.scalar(
        select(Feature.updated_at).where(
            Feature.project_id == project_id, Feature.jira_key == ticket
        )
    )
    return changed is not None and changed >= datetime.now(UTC) - STALE_AFTER


def _status_of(session: Session, project_id: int, ticket: str) -> str | None:
    return session.scalar(
        select(Feature.status).where(Feature.project_id == project_id, Feature.jira_key == ticket)
    )


def demo_jira(settings: Settings) -> JiraClient:
    """The demo project's Jira, with the service's own credentials."""
    if not (settings.jira_base_url and settings.jira_email and settings.jira_api_token):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the demo Jira isn't set up")
    return JiraClient(
        settings.jira_base_url, settings.jira_email, settings.jira_api_token.get_secret_value()
    )


def demo_project_key(settings: Settings) -> str:
    if not settings.jira_project_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the demo Jira isn't set up")
    return settings.jira_project_key


def _check_own_run(user: User, project_id: int, ticket: str) -> None:
    factory = session_factory()  # only own projects need the database here
    user_id = ensure_user(factory, user.id, user.email)
    with factory() as session:
        project = own_project(session, user_id)
        connected = integrations(session, user_id)
        if project is None or project.id != project_id or len(connected) < 2:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "connect your Jira and GitHub in Settings first"
            )
        key = project.jira_project_key
        if ticket.split("-")[0] != key:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"{ticket} isn't in your Jira project {key}"
            )
        budget = get_settings().user_daily_budget_inr
        if _spent_today(session, user_id) >= budget:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "you've reached today's run limit for your project; try again tomorrow",
            )


def visitor_spend_today(factory: sessionmaker[Session], settings: Settings) -> Decimal:
    """Model spend in the last 24 hours on every run not the owner's: runs on other users'
    projects, and demo tickets a visitor wrote."""
    owner = select(UserRow.id).where(
        func.lower(UserRow.email) == (settings.agent_owner_email or "").lower()
    )
    a_visitors_ticket = exists().where(
        DemoRun.ticket == Feature.jira_key, DemoRun.user_id.not_in(owner)
    )
    with factory() as session:
        return Decimal(
            session.scalar(
                select(func.coalesce(func.sum(LlmCall.cost_inr), 0))
                .join(AgentRun, LlmCall.agent_run_id == AgentRun.id)
                .join(Task, AgentRun.task_id == Task.id)
                .join(Feature, Task.feature_id == Feature.id)
                .join(Project, Feature.project_id == Project.id)
                .where(
                    LlmCall.created_at >= func.now() - timedelta(hours=24),
                    ~and_(Project.user_id.in_(owner), ~a_visitors_ticket),
                )
            )
            or 0
        )


def _spent_today(session: Session, user_id: int) -> Decimal:
    """Model spend on the user's own projects, last 24 hours."""
    since = func.now() - timedelta(hours=24)
    return Decimal(
        session.scalar(
            select(func.coalesce(func.sum(LlmCall.cost_inr), 0))
            .join(AgentRun, LlmCall.agent_run_id == AgentRun.id)
            .join(Task, AgentRun.task_id == Task.id)
            .join(Feature, Task.feature_id == Feature.id)
            .join(Project, Feature.project_id == Project.id)
            .where(Project.user_id == user_id, LlmCall.created_at >= since)
        )
        or 0
    )


MAX_EVENTS = 500  # per request; the browser asks again with `after`
RECENT_RUNS = 20


class RunSummary(BaseModel):
    ticket: str
    project_id: int
    demo: bool  # on the demo project, not the user's own
    title: str
    # running, in_review, ready_to_merge, needs_human, blocked, failed, timed_out,
    # budget_used, interrupted, stalled (see shown_status)...
    status: str
    pr_url: str | None
    node: str | None  # the pipeline box the run last entered (graph.py), for its stage
    started_at: datetime
    updated_at: datetime


@router.get("")
def recent_runs(user: CurrentUser, factory: SessionFactory) -> list[RunSummary]:
    """The user's latest runs, newest first: their own projects', and the demo runs they
    started."""
    user_id = ensure_user(factory, user.id, user.email)
    settings = get_settings()
    with factory() as session:
        demo = demo_project_id(session, settings)
        features = session.scalars(
            select(Feature)
            .where(
                Feature.jira_key.is_not(None),
                Feature.project_id.in_(visible_project_ids(session, user_id, demo)),
                runs_visible_to(user_id, demo, owner=is_owner(user)),
            )
            .order_by(Feature.updated_at.desc())
            .limit(RECENT_RUNS)
        ).all()
        ids = [f.id for f in features]
        # Each feature's newest PR by event id: not max() of the text, where pull/9 > pull/12
        prs = dict(
            session.execute(
                select(RunEvent.feature_id, RunEvent.data["pr_url"].astext)
                .where(RunEvent.feature_id.in_(ids), RunEvent.data.has_key("pr_url"))
                .order_by(RunEvent.feature_id, RunEvent.id.desc())
                .distinct(RunEvent.feature_id)
            ).all()
        )
        latest_box = (
            select(func.max(RunEvent.id))
            .where(RunEvent.feature_id.in_(ids), RunEvent.kind == EventKind.NODE_STARTED)
            .group_by(RunEvent.feature_id)
        )
        nodes = dict(
            session.execute(
                select(RunEvent.feature_id, RunEvent.data["node"].astext).where(
                    RunEvent.id.in_(latest_box)
                )
            ).all()
        )
        return [
            RunSummary(
                ticket=f.jira_key or "",
                project_id=f.project_id,
                demo=f.project_id == demo,
                title=f.title.removeprefix(f"{f.jira_key}: "),
                status=shown_status(f),
                pr_url=prs.get(f.id),
                node=nodes.get(f.id),
                started_at=f.created_at,
                updated_at=f.updated_at,
            )
            for f in features
        ]


class EventOut(BaseModel):
    id: int
    kind: str
    data: dict[str, Any]
    agent_run_id: int | None
    created_at: datetime


class ProjectLinks(BaseModel):
    """Where a run's work lives, so the run window can link to it."""

    repo: str | None  # owner/name
    repo_url: str | None
    jira_site: str | None
    jira_project: str | None
    board_url: str | None


class RunTimeline(BaseModel):
    ticket: str
    project_id: int
    demo: bool
    title: str
    ticket_url: str | None
    branch_url: str | None  # once the developer has pushed (agent/<ticket>)
    project: ProjectLinks
    status: str  # the feature's status, e.g. running, in_review, ready_to_merge
    pr_url: str | None
    events: list[EventOut]  # newer than `after`, oldest first


def shown_status(feature: Feature) -> str:
    """The feature's status, except a "running" that stopped heartbeating long ago shows
    as "stalled": its worker died, and the next run takes it over."""
    if feature.status == "running" and feature.updated_at < datetime.now(UTC) - STALE_AFTER:
        return "stalled"
    return feature.status


def project_links(jira_project: str | None = None) -> ProjectLinks:
    """The demo project's GitHub repo and Jira board, from settings."""
    settings = get_settings()
    site = (settings.jira_base_url or "").rstrip("/") or None
    return links(settings.agent_repo, site, settings.jira_project_key or jira_project)


def own_links(project: Project) -> ProjectLinks:
    """A user's own project's repo and board, from its row."""
    repo = (project.code_repo_url or "").removeprefix("https://github.com/").removesuffix(".git")
    return links(repo or None, project.jira_site, project.jira_project_key)


def links(repo: str | None, site: str | None, key: str | None) -> ProjectLinks:
    return ProjectLinks(
        repo=repo,
        repo_url=f"https://github.com/{repo}" if repo else None,
        jira_site=site,
        jira_project=key,
        board_url=f"{site}/jira/software/projects/{key}/boards" if site and key else None,
    )


@router.get("/{ticket}/events")
def run_events(
    ticket: Annotated[str, Path(pattern=f"^{TICKET_KEY.pattern}$")],
    user: CurrentUser,
    factory: SessionFactory,
    project_id: ProjectId = None,
    after: Annotated[int, Query(ge=0)] = 0,
) -> RunTimeline:
    """A ticket's run timeline, for the live run window. Poll with `after` = the last
    event id you have, and only newer events come back."""
    user_id = ensure_user(factory, user.id, user.email)
    with factory() as session:
        project, demo = _visible(session, user_id, project_id)
        feature = session.scalars(
            select(Feature).where(Feature.project_id == project, Feature.jira_key == ticket)
        ).first()
        if feature is None or (
            demo and not is_owner(user) and not started_demo_run(session, user_id, ticket)
        ):  # someone else's demo run looks the same as no run
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no run for {ticket} yet")
        rows = session.scalars(
            select(RunEvent)
            .where(RunEvent.feature_id == feature.id, RunEvent.id > after)
            .order_by(RunEvent.id)
            .limit(MAX_EVENTS)
        ).all()
        # The open_pr box records the PR's address when it finishes
        pr_url = session.scalar(
            select(RunEvent.data["pr_url"].astext)
            .where(RunEvent.feature_id == feature.id, RunEvent.data.has_key("pr_url"))
            .order_by(RunEvent.id.desc())
            .limit(1)
        )
        found = (
            project_links(ticket.split("-")[0])
            if demo
            else own_links(session.get_one(Project, project))
        )
        if demo and not is_owner(user):  # the demo's Jira is the owner's: not for visitors
            found = found.model_copy(update={"jira_site": None, "board_url": None})
        developed = session.scalar(
            select(func.count())
            .select_from(RunEvent)
            .where(
                RunEvent.feature_id == feature.id,
                RunEvent.kind == EventKind.NODE_FINISHED,
                RunEvent.data["node"].astext == "develop",
            )
        )
        return RunTimeline(
            ticket=ticket,
            title=feature.title.removeprefix(f"{ticket}: "),
            project_id=project,
            demo=demo,
            ticket_url=f"{found.jira_site}/browse/{ticket}" if found.jira_site else None,
            branch_url=f"{found.repo_url}/tree/agent/{ticket}"
            if found.repo_url and developed
            else None,
            project=found,
            status=shown_status(feature),
            pr_url=pr_url,
            events=[
                EventOut(
                    id=row.id,
                    kind=row.kind,
                    data=row.data,
                    agent_run_id=row.agent_run_id,
                    created_at=row.created_at,
                )
                for row in rows
            ],
        )


@router.post(
    "/{ticket}/plan-decision", status_code=status.HTTP_202_ACCEPTED, dependencies=[DECISION_LIMIT]
)
def decide_plan(
    ticket: Annotated[str, Path(pattern=f"^{TICKET_KEY.pattern}$")],
    body: PlanDecision,
    user: CurrentUser,
    project_id: ProjectId = None,
) -> JobStarted:
    """Answer a run paused for plan approval: approve, revise (with feedback) or reject.
    404 unless the ticket's run is waiting for one. Uses no free run (the run did).
    The job's result is "not_waiting" if the plan was answered or replaced meanwhile."""
    factory = session_factory()
    user_id = ensure_user(factory, user.id, user.email)
    with factory() as session:
        project, demo = _visible(session, user_id, project_id)
        if demo and not is_owner(user) and not started_demo_run(session, user_id, ticket):
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no run for {ticket} yet")
        if _status_of(session, project, ticket) != "waiting_for_plan_approval":
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no plan for {ticket} is waiting")
    args = [ticket, body.model_dump(exclude_none=True), project_id]
    job_id = queue(factory, user_id, user, project, ticket, "decide_plan", args, charge=False)
    return JobStarted(job_id=job_id)


def _visible(session: Session, user_id: int, project_id: int | None) -> tuple[int, bool]:
    """The project a request names (None = the demo), as (id, is it the demo).
    404 for a project the user may not see, same as for one that doesn't exist."""
    settings = get_settings()
    demo = demo_project_id(session, settings)
    wanted = project_id or demo
    if wanted is None or wanted not in visible_project_ids(session, user_id, demo):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such project")
    return wanted, wanted == demo
