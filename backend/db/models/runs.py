"""Observability: what each agent did and what every model call cost.

tasks -> agent_runs -> llm_calls
features -> run_events (the run's timeline: boxes, tool calls, the outcome)

The LLM router writes one llm_calls row per call. Cost per story, per agent, or per
model is then a SQL query, which is how the ₹50 budget guard and the M4 cost
dashboard will work.
"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Numeric, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, IdMixin, TimestampMixin


class AgentRun(IdMixin, TimestampMixin, Base):
    """One agent working one task. A retried task gets a new run."""

    __tablename__ = "agent_runs"

    task_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(100))  # pinned model version, e.g. from router config
    status: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LlmCall(IdMixin, TimestampMixin, Base):
    __tablename__ = "llm_calls"
    # The daily budget sums the last 24 hours before every model call
    __table_args__ = (Index("ix_llm_calls_created_at", "created_at"),)

    agent_run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int]
    # Part of input_tokens served from the prompt cache (much cheaper).
    # Tracking it shows whether the stable-prefix prompt design is working.
    cached_tokens: Mapped[int] = mapped_column(default=0, server_default="0")
    output_tokens: Mapped[int]
    # Money is never a float: 0.1 + 0.2 != 0.3 in floating point.
    # Numeric(12, 4) holds up to ₹99,999,999.9999 exactly.
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    latency_ms: Mapped[int]
    # True: an attempt OpenRouter may have billed without a cost (a timeout, a failure
    # mid-generation); cost_inr is the router's pessimistic estimate
    estimated: Mapped[bool] = mapped_column(default=False, server_default="false")


class EventKind(StrEnum):
    """What a run_events row is about. Stored as plain text (not a database enum), so a
    new kind needs no migration."""

    RUN_STARTED = "run_started"  # data: resumed (continuing a crashed run)
    NODE_STARTED = "node_started"  # data: node
    NODE_FINISHED = "node_finished"  # data: node, pr_url (open_pr only)
    TOOL_CALL = "tool_call"  # data: role, tool, n, limit, arguments (shortened), code (file writes)
    FINISH_REJECTED = "finish_rejected"  # data: role, error (shortened)
    AGENT_FINISHED = "agent_finished"  # data: role, tool_calls
    STEP = "step"  # data: role, text: plain-words progress between tool calls ("Cloning the repo")
    AGENT_THOUGHT = "agent_thought"  # data: role, text (the model's reasoning, shortened)
    RUN_PAUSED = "run_paused"  # data: waiting_for ("plan_approval"), revision
    PLAN_DECIDED = "plan_decided"  # data: decision, feedback, revision (if given)
    RUN_ENDED = "run_ended"  # data: outcome, message (a plain sentence, budget_used only)
    # data: error (the exception's type, or timed_out / interrupted / redelivered), and for
    # those a plain-words message
    RUN_FAILED = "run_failed"


class RunEvent(IdMixin, TimestampMixin, Base):
    """One thing that happened in a run, in order: a box started or finished, an agent
    called a tool, a finish was rejected, the run ended. The website reads these to show
    a run live and to replay it afterwards.
    """

    __tablename__ = "run_events"
    # The timeline of one feature, oldest first: WHERE feature_id = ? ORDER BY id
    __table_args__ = (Index("ix_run_events_feature_id_id", "feature_id", "id"),)

    feature_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("features.id", ondelete="CASCADE")
    )
    # Set for events inside an agent's turn (tool calls); empty for the run's own events
    agent_run_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))  # an EventKind
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")


class DemoRun(IdMixin, TimestampMixin, Base):
    """Who started a run on the shared demo project. Demo tickets belong to the demo, not
    to a person, so this is how each account sees only the demo runs it started."""

    __tablename__ = "demo_runs"
    __table_args__ = (Index("ix_demo_runs_user_id_ticket", "user_id", "ticket"),)

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    ticket: Mapped[str] = mapped_column(String(32))  # Jira key, e.g. KAN-12


class SandboxUsage(IdMixin, TimestampMixin, Base):
    """One cloud sandbox's life (E2B bills per second alive), for the daily sandbox cap.
    Booked pessimistically when it starts and corrected when it is killed."""

    __tablename__ = "sandbox_usage"
    __table_args__ = (Index("ix_sandbox_usage_created_at", "created_at"),)

    seconds: Mapped[Decimal] = mapped_column(Numeric(10, 1))
