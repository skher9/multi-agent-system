"""Budget guards, checked before every model call.

- Story: a story run stops once its model calls have cost the budget (₹50 by default).
  A story is one feature, so every task under it (developer, reviewer, fixes) shares it.
- Daily: all runs together stop once the last 24 hours cost the daily budget. Not shown
  to visitors; it keeps a public demo from running up the bill.
- Visitors: runs that aren't the owner's stop once visitors' runs together cost their
  share of the day (visitor_daily_budget_inr), so visitors can't use up the owner's too.
"""

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import ColumnElement, and_, exists, func, select
from sqlalchemy.orm import Session, sessionmaker

from db.models import AgentRun, DemoRun, Feature, LlmCall, Project, SandboxUsage, Task, User

# Given an agent run, return ₹ already spent on its whole story.
SpendLookup = Callable[[int], Decimal]
# ₹ spent by every run in the last 24 hours.
DailySpendLookup = Callable[[], Decimal]
# ₹ spent by one agent run (one agent's turn).
AgentSpendLookup = Callable[[int], Decimal]
# Given an agent run: None if its story is the owner's, else ₹ visitors spent in 24 hours.
VisitorSpendLookup = Callable[[int], Decimal | None]

# Per-turn caps by role, from the base-1 benchmark: about twice what a good run spent
AGENT_BUDGETS_INR: dict[str, Decimal] = {
    "planner": Decimal("6"),
    "developer": Decimal("15"),
    "fixer": Decimal("8"),
    # Every review runs on the strong model (x3 below: ₹24). On the benchmark a review of
    # a 320-line change cost ₹16; a review cut off by its cap fails the whole run.
    "reviewer": Decimal("8"),
    # A strong outside model, experiments only (experiments/grade.py, the one place this
    # cap is applied): measured ₹13.89 a PR on quality-3, ₹46.58 the most (sonar-2)
    "grader": Decimal("60"),
    # QA is the longest loop (write, run, fix browser tests). It added about ₹6 a ticket on
    # the benchmark (₹7.71 with QA, ₹1.37 without); a runaway turn must not eat the rest.
    "qa": Decimal("12"),
}
# A turn on the strong model (routing) costs more per token: its cap is this much higher
STRONG_BUDGET_MULTIPLIER = Decimal("3")
# Kept back from every other role so the review, the last check before a human, can always
# run: a review of a 320-line change cost ₹16 on the benchmark. The router uses the larger
# of this and its estimate of one review call.
REVIEWER_RESERVE_INR = Decimal("16")
# Roles the reserve doesn't apply to: the reviewer itself, and the grader (after the PR)
RESERVE_EXEMPT = frozenset({"reviewer", "grader"})


class BudgetExceededError(Exception):
    def __init__(self, spent_inr: Decimal, budget_inr: Decimal) -> None:
        super().__init__(f"story budget used: ₹{spent_inr} of ₹{budget_inr}")
        self.spent_inr = spent_inr
        self.budget_inr = budget_inr


class AgentBudgetExceededError(BudgetExceededError):
    """One agent's turn cost more than its role's cap: stop a runaway before it eats the
    whole story budget (in the baseline, one developer spent ₹45 of ₹50)."""

    def __init__(self, role: str, spent_inr: Decimal, budget_inr: Decimal) -> None:
        super().__init__(spent_inr, budget_inr)
        self.args = (f"{role} budget used: ₹{spent_inr} of ₹{budget_inr} for this turn",)


class DailyBudgetExceededError(BudgetExceededError):
    def __init__(self, spent_inr: Decimal, budget_inr: Decimal) -> None:
        super().__init__(spent_inr, budget_inr)
        self.args = (f"daily budget used: ₹{spent_inr} of ₹{budget_inr} in 24 hours",)


class VisitorBudgetExceededError(DailyBudgetExceededError):
    """Visitors' runs used their share of the day's model budget."""

    def __init__(self, spent_inr: Decimal, budget_inr: Decimal) -> None:
        super().__init__(spent_inr, budget_inr)
        self.args = (f"visitors' daily share used: ₹{spent_inr} of ₹{budget_inr} in 24 hours",)


class SandboxBudgetExceededError(DailyBudgetExceededError):
    """The last 24 hours of cloud sandboxes used the daily sandbox minutes."""

    def __init__(self, minutes: Decimal, budget_minutes: Decimal) -> None:
        super().__init__(minutes, budget_minutes)
        self.args = (f"daily sandbox time used: {minutes} of {budget_minutes} minutes",)


class DbSandboxMeter:
    """services.sandbox_e2b's meter: one sandbox_usage row per sandbox, and no new sandbox
    once the last 24 hours reach daily_minutes (E2B has no spend limit of its own)."""

    def __init__(self, factory: sessionmaker[Session], daily_minutes: Decimal) -> None:
        self._factory = factory
        self._daily_minutes = daily_minutes

    def minutes_today(self) -> Decimal:
        since = func.now() - timedelta(hours=24)
        total = select(func.coalesce(func.sum(SandboxUsage.seconds), 0)).where(
            SandboxUsage.created_at >= since
        )
        with self._factory() as session:
            return (Decimal(session.scalar(total) or 0) / 60).quantize(Decimal("0.1"))

    def check(self) -> None:
        minutes = self.minutes_today()
        if minutes >= self._daily_minutes:
            raise SandboxBudgetExceededError(minutes, self._daily_minutes)

    def started(self, seconds: float) -> int:
        with self._factory.begin() as session:
            row = SandboxUsage(seconds=Decimal(str(round(seconds, 1))))
            session.add(row)
            session.flush()
            return row.id

    def ran(self, usage_id: int, seconds: float) -> None:
        with self._factory.begin() as session:
            session.get_one(SandboxUsage, usage_id).seconds = Decimal(str(round(seconds, 1)))


def db_story_spend(session_factory: sessionmaker[Session]) -> SpendLookup:
    def spent(agent_run_id: int) -> Decimal:
        # The feature this run belongs to: agent_run -> task -> feature_id
        feature_id = (
            select(Task.feature_id)
            .join(AgentRun, AgentRun.task_id == Task.id)
            .where(AgentRun.id == agent_run_id)
            .scalar_subquery()
        )
        # Sum every call made by any run of any task in that feature
        total = (
            select(func.coalesce(func.sum(LlmCall.cost_inr), 0))
            .join(AgentRun, LlmCall.agent_run_id == AgentRun.id)
            .join(Task, AgentRun.task_id == Task.id)
            .where(Task.feature_id == feature_id)
        )
        with session_factory() as session:
            return Decimal(session.scalar(total) or 0)

    return spent


def db_daily_spend(session_factory: sessionmaker[Session]) -> DailySpendLookup:
    def spent() -> Decimal:
        since = func.now() - timedelta(hours=24)  # the database's clock, like created_at
        total = select(func.coalesce(func.sum(LlmCall.cost_inr), 0)).where(
            LlmCall.created_at >= since
        )
        with session_factory() as session:
            return Decimal(session.scalar(total) or 0)

    return spent


def db_agent_spend(session_factory: sessionmaker[Session]) -> AgentSpendLookup:
    def spent(agent_run_id: int) -> Decimal:
        total = select(func.coalesce(func.sum(LlmCall.cost_inr), 0)).where(
            LlmCall.agent_run_id == agent_run_id
        )
        with session_factory() as session:
            return Decimal(session.scalar(total) or 0)

    return spent


def _a_visitors_story(owner_email: str | None) -> ColumnElement[bool]:
    """True for a feature that isn't the owner's: another user's project, or a demo
    ticket a visitor wrote (on the owner's demo project). Joins Feature and Project."""
    owner = select(User.id).where(func.lower(User.email) == (owner_email or "").lower())
    a_visitors_ticket = exists().where(
        DemoRun.ticket == Feature.jira_key, DemoRun.user_id.not_in(owner)
    )
    return ~and_(Project.user_id.in_(owner), ~a_visitors_ticket)


def visitor_spend_today(session_factory: sessionmaker[Session], owner_email: str | None) -> Decimal:
    """Model spend in the last 24 hours on every story that isn't the owner's."""
    total = (
        select(func.coalesce(func.sum(LlmCall.cost_inr), 0))
        .join(AgentRun, LlmCall.agent_run_id == AgentRun.id)
        .join(Task, AgentRun.task_id == Task.id)
        .join(Feature, Task.feature_id == Feature.id)
        .join(Project, Feature.project_id == Project.id)
        .where(
            LlmCall.created_at >= func.now() - timedelta(hours=24),
            _a_visitors_story(owner_email),
        )
    )
    with session_factory() as session:
        return Decimal(session.scalar(total) or 0)


def db_visitor_spend(
    session_factory: sessionmaker[Session], owner_email: str | None
) -> VisitorSpendLookup:
    def spent(agent_run_id: int) -> Decimal | None:
        visitors = (
            select(_a_visitors_story(owner_email))
            .select_from(AgentRun)
            .join(Task, AgentRun.task_id == Task.id)
            .join(Feature, Task.feature_id == Feature.id)
            .join(Project, Feature.project_id == Project.id)
            .where(AgentRun.id == agent_run_id)
        )
        with session_factory() as session:
            if not session.scalar(visitors):
                return None
        return visitor_spend_today(session_factory, owner_email)

    return spent
