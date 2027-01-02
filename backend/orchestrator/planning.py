"""plan_as_in_production(): the planner call the pipeline makes, shared with the evals.

The eval must measure the planner the way runs use it: with routing's choice of model
(big tickets go to the strong one) and the project's rules. One function for both, so
a change to either can't leave the eval measuring something production no longer does.
"""

from agents.code_graph import CodeGraphFiles
from agents.design import Design
from agents.loop import EventSink, ignore_events
from agents.planner import Plan, plan_ticket
from agents.ticket_reader import TicketSpec
from llm_router.router import LlmRouter
from orchestrator.routing import planner_tier
from services.workspace import Workspace


def plan_as_in_production(
    router: LlmRouter,
    spec: TicketSpec,
    workspace: Workspace,
    graph: CodeGraphFiles,
    *,
    agent_run_id: int,
    rules: list[str],
    feedback: str = "",
    on_event: EventSink = ignore_events,
    design: Design | None = None,
) -> Plan:
    return plan_ticket(
        router,
        spec,
        workspace,
        graph,
        agent_run_id=agent_run_id,
        feedback=feedback,
        rules=rules,
        on_event=on_event,
        strong_reason=planner_tier(spec),
        design=design,
    )
