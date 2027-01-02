"""The pipeline for one ticket, as a LangGraph graph.

    fetch_ticket -> read_ticket -> blocked? -> post_questions -> end
                                      |
                                    ready -> plan -> conflicts? -> post_conflicts -> end
                                              ^         |
                                              |        none (approve_plan? -> post_plan
                                            revise          -> await_plan_approval -> reject -> end)
                                                        |
                                                     approve -> create_subtasks -> develop
                                                          develop -> verify -> open_pr
    (plan, develop, verify and fix each go to post_problem -> end if a human must look,
     and so does a plan sent back more than MAX_REVISIONS times)
                                                                                    |
                     end <- post_review <- approved / out of fixes <- review <- link_pr <- open_pr
                                                                         |
                                                              changes -> count_fix -> fix
                                                              (then review again; max 2)

Each box is a node: a function that gets the run's state and returns only the keys it
changes. Routing is plain code (route_after_reader). Agents decide; nodes that act on the
outside world (like posting to Jira) are separate, so actions stay visible in the graph.

The run ends "ready_to_merge" (reviewer approved) or "needs_human" (issues left after
MAX_FIXES rounds). Merging stays a human decision.

With approve_plan, the run also pauses after planning: the plan goes on the ticket and
await_plan_approval stops the graph (LangGraph's interrupt) until a human answers
approve, revise (with feedback: the planner plans again) or reject. Pausing needs a
checkpointer, since the answer arrives in a later run that resumes from it.
"""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from typing import Any, Literal, NotRequired, TypedDict

import httpx2
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from agents.developer import DevResult
from agents.gate import VerifyResult
from agents.planner import Plan, conflicts_comment, plan_comment, subtask_description
from agents.reviewer import Review, review_markdown
from agents.ticket_reader import TicketSpec, questions_comment, read_ticket, with_design_link
from llm_router.router import LlmRouter
from orchestrator.decisions import PlanDecision
from orchestrator.handback import pr_body, pr_comment, pr_risks, pr_title, problem_comment
from services.jira import JiraClient, JiraTicket

logger = logging.getLogger(__name__)

# A node returns only the keys it changes; LangGraph merges them into RunState.
Update = dict[str, Any]
# Marks the subtasks we create, so a resumed run finds them instead of making duplicates.
SUBTASK_LABEL = "mas-agent"
STALE_LABEL = "mas-agent-stale"  # a subtask an earlier plan made and the current one dropped
MAX_FIXES = 2  # review -> fix rounds before a human takes over
MAX_REVISIONS = 3  # plans a human may send back before a human takes over the ticket


class PipelineStop(Exception):  # noqa: N818  (a stop for a human, not a crash)
    """The work can't go on as set up (no Figma access, nothing was changed, the install
    failed): the node that hit it hands the message to post_problem, which tells the
    ticket, instead of the run crashing."""


class RunInput(TypedDict):
    """What a run starts with."""

    ticket_key: str
    approve_plan: NotRequired[bool]  # pause for a human to approve the plan (default: no)
    figma_url: NotRequired[str]  # a design given with the run, not in the ticket ("" = none)


class RunState(RunInput):
    """Everything the run knows so far. Plain dicts and strings only, so a checkpoint
    can save it to the database and load it back after a crash.

    Each key is filled in by the node that runs before the nodes that read it.
    """

    ticket: dict[str, Any]  # a JiraTicket as a dict
    spec: dict[str, Any]  # a TicketSpec as a dict
    outcome: str  # where the run ended: "blocked", "waiting_for_developer", ...
    comment_id: str  # the Jira comment holding the reader's or planner's questions
    plan: dict[str, Any]  # a Plan as a dict
    commit_sha: str  # the commit the plan was made on; the developer builds on it
    subtask_keys: list[str]  # Jira subtasks created from the plan, e.g. ["KAN-12"]
    branch: str  # where the developer's commit was pushed, e.g. "agent/KAN-4"
    head_sha: str  # the developer's commit
    dev: dict[str, Any]  # the build's DevResult as a dict: summary, changed files, problem
    fix_dev: dict[str, Any]  # the latest fix round's DevResult
    verify: dict[str, Any]  # the VerifyResult: gate, fixer, QA report
    pr_number: int
    pr_url: str
    review: dict[str, Any]  # the latest Review as a dict
    reviews: int  # how many reviews so far
    fixes: int  # how many fix rounds so far
    plan_decision: dict[str, Any]  # the latest PlanDecision as a dict
    plan_feedback: str  # a human's feedback on the previous plan, for the planner
    revisions: int  # how many times a human sent the plan back
    # Why the run stopped for a human, set by the node that stopped (plan, develop, verify,
    # fix, await_plan_approval); "" while all is well. post_problem posts only this.
    problem: str


@dataclass(frozen=True)
class RunContext:
    """Tools the nodes use. Not part of the state: clients can't (and shouldn't) be saved."""

    jira: JiraClient
    router: LlmRouter
    # `with agent_run("ticket_reader") as run_id:` records one agent's turn,
    # marking it done or failed when the block ends (see records.agent_run)
    agent_run: Callable[[str], AbstractContextManager[int]]
    # make_plan(spec, feedback on the previous plan, agent_run_id) -> (plan, commit sha):
    # clones the repo, loads its code graph and runs the planner (see runner.py).
    # A function so tests can fake it.
    make_plan: Callable[[TicketSpec, str, int], tuple[Plan, str]]
    # make_code(ticket_key, spec, plan, commit_sha, agent_run_id) -> (dev result, branch,
    # head sha): clones, builds the plan on a new branch, commits and pushes (runner.py)
    make_code: Callable[[str, TicketSpec, Plan, str, int], tuple[DevResult, str, str]]
    # open_pr(branch, title, body) -> (number, url); returns the open PR if there is one
    open_pr: Callable[[str, str, str], tuple[int, str]]
    # make_review(spec, plan, branch, base_sha, developer summary, previous review,
    # agent_run_id) -> Review
    make_review: Callable[[TicketSpec, Plan, str, str, str, Review | None, int], Review]
    # make_fix(ticket_key, spec, plan, review, branch, agent_run_id, base sha) -> (dev
    # result, head sha): the developer fixes the issues on the branch, then commits and
    # pushes; its finish must pass the same gate as verify (checks and scans since base)
    make_fix: Callable[[str, TicketSpec, Plan, Review, str, int, str], tuple[DevResult, str]]
    # comment_pr(number, markdown): posts on the PR's conversation
    comment_pr: Callable[[int, str], None]
    # make_verify(ticket_key, spec, plan, branch, base_sha) -> VerifyResult: the gate on the
    # finished branch, the fixer if it fails, then QA's browser tests; commits and pushes.
    # Records its own agent runs (fixer, qa), since it may start one or two.
    make_verify: Callable[[str, TicketSpec, Plan, str, str], VerifyResult]
    # The run's page on the website, where a human answers a paused plan ("" = none)
    run_page: str = ""


def fetch_ticket(state: RunState, runtime: Runtime[RunContext]) -> Update:
    ticket = runtime.context.jira.get_ticket(state["ticket_key"])
    return {"ticket": asdict(ticket)}


def read(state: RunState, runtime: Runtime[RunContext]) -> Update:
    ctx = runtime.context
    with ctx.agent_run("ticket_reader") as run_id:
        ticket = JiraTicket(**state["ticket"])
        spec = read_ticket(ctx.router, ticket, agent_run_id=run_id)
        spec = with_design_link(spec, ticket, state.get("figma_url", ""))
    return {"spec": spec.model_dump()}


def route_after_reader(state: RunState) -> Literal["post_questions", "plan"]:
    return "post_questions" if state["spec"]["status"] == "blocked" else "plan"


def post_questions(state: RunState, runtime: Runtime[RunContext]) -> Update:
    spec = TicketSpec.model_validate(state["spec"])
    comment_id = runtime.context.jira.add_comment(state["ticket_key"], questions_comment(spec))
    return {"outcome": "blocked", "comment_id": comment_id}


def plan(state: RunState, runtime: Runtime[RunContext]) -> Update:
    ctx = runtime.context
    try:
        with ctx.agent_run("planner") as run_id:
            result, commit_sha = ctx.make_plan(
                TicketSpec.model_validate(state["spec"]), state.get("plan_feedback", ""), run_id
            )
    except PipelineStop as stop:
        return {"problem": str(stop)}
    return {"plan": result.model_dump(), "commit_sha": commit_sha, "problem": ""}


def route_after_plan(
    state: RunState,
) -> Literal["post_problem", "post_conflicts", "post_plan", "create_subtasks"]:
    if state.get("problem"):
        return "post_problem"
    if state["plan"]["conflicts"]:
        return "post_conflicts"
    return "post_plan" if state.get("approve_plan") else "create_subtasks"


def post_plan(state: RunState, runtime: Runtime[RunContext]) -> Update:
    """Put the plan on the ticket for a human to approve. Separate from the pause, because
    a paused node runs again from the top when the answer comes: this posts only once."""
    comment = plan_comment(Plan.model_validate(state["plan"]), runtime.context.run_page)
    comment_id = runtime.context.jira.add_comment(state["ticket_key"], comment)
    return {"outcome": "waiting_for_plan_approval", "comment_id": comment_id}


def await_plan_approval(state: RunState) -> Update:
    """Stop here until a human answers. interrupt() saves the run and ends it; resuming
    with Command(resume={"decision": ...}) makes interrupt() return that answer."""
    revisions = state.get("revisions", 0)
    # The revision number lets a decision about an older plan be refused (runner.py)
    asked = {"waiting_for": "plan_approval", "revision": revisions}
    answer = PlanDecision.model_validate(interrupt(asked))
    update: Update = {"plan_decision": answer.model_dump(), "plan_feedback": answer.feedback}
    if answer.decision == "reject":
        update["outcome"] = "plan_rejected"
    elif answer.decision == "revise":
        update["revisions"] = revisions + 1
        if revisions + 1 > MAX_REVISIONS:
            update["problem"] = (
                f"The plan was sent back {MAX_REVISIONS} times and still isn't right."
                " A human should pick the ticket up from here."
            )
    return update


def route_after_approval(
    state: RunState,
) -> Literal["post_problem", "create_subtasks", "plan", "__end__"]:
    if state.get("problem"):
        return "post_problem"
    decision = state["plan_decision"]["decision"]
    if decision == "approve":
        return "create_subtasks"
    return "plan" if decision == "revise" else "__end__"  # END is that string


def post_conflicts(state: RunState, runtime: Runtime[RunContext]) -> Update:
    comment = conflicts_comment(Plan.model_validate(state["plan"]))
    comment_id = runtime.context.jira.add_comment(state["ticket_key"], comment)
    return {"outcome": "blocked", "comment_id": comment_id}


def create_subtasks(state: RunState, runtime: Runtime[RunContext]) -> Update:
    """One Jira subtask per planned subtask. Ones that already exist (an earlier run
    crashed partway through) are reused, matched by summary; same titles get a number so
    each has its own. Subtasks from an earlier plan that this one dropped are relabelled
    STALE_LABEL, so the ticket shows only the current plan's."""
    jira, parent = runtime.context.jira, state["ticket_key"]
    existing = jira.find_subtasks(parent, SUBTASK_LABEL)
    keys = []
    seen: dict[str, int] = {}
    for subtask in Plan.model_validate(state["plan"]).subtasks:
        summary = f"[{subtask.area}] {subtask.title}"
        seen[summary] = seen.get(summary, 0) + 1
        if seen[summary] > 1:
            summary += f" ({seen[summary]})"
        key = existing.pop(summary, None) or jira.create_subtask(
            parent, summary, subtask_description(subtask), [SUBTASK_LABEL]
        )
        keys.append(key)
    for stale in existing.values():
        try:
            jira.relabel(stale, SUBTASK_LABEL, STALE_LABEL)
        except httpx2.HTTPError:  # a label is tidying, not the work: never stop the run
            logger.warning("couldn't mark %s stale", stale, exc_info=True)
    return {"subtask_keys": keys}


def develop(state: RunState, runtime: Runtime[RunContext]) -> Update:
    ctx = runtime.context
    try:
        with ctx.agent_run("developer") as run_id:
            dev, branch, head_sha = ctx.make_code(
                state["ticket_key"],
                TicketSpec.model_validate(state["spec"]),
                Plan.model_validate(state["plan"]),
                state["commit_sha"],
                run_id,
            )
    except PipelineStop as stop:
        return {"problem": str(stop)}
    return {
        "dev": dev.model_dump(),
        "branch": branch,
        "head_sha": head_sha,
        "outcome": "pushed",
        "problem": dev.problem or "",
    }


def route_after_develop(state: RunState) -> Literal["post_problem", "verify"]:
    return "post_problem" if state.get("problem") else "verify"


def verify(state: RunState, runtime: Runtime[RunContext]) -> Update:
    """Check the finished branch before anyone sees it: gate, fixer, QA."""
    try:
        result = runtime.context.make_verify(
            state["ticket_key"],
            TicketSpec.model_validate(state["spec"]),
            Plan.model_validate(state["plan"]),
            state["branch"],
            state["commit_sha"],
        )
    except PipelineStop as stop:
        return {"problem": str(stop)}
    update: Update = {"verify": result.model_dump(), "problem": result.problem or ""}
    return update if result.problem else {**update, "head_sha": result.head_sha}


def route_after_verify(state: RunState) -> Literal["post_problem", "open_pr"]:
    return "post_problem" if state.get("problem") else "open_pr"


def post_problem(state: RunState, runtime: Runtime[RunContext]) -> Update:
    """The work can't be finished as planned: tell the ticket why. Only the problem of
    the node that just stopped, never an older one still in the state."""
    comment = problem_comment(state["problem"])
    comment_id = runtime.context.jira.add_comment(state["ticket_key"], comment)
    return {"outcome": "needs_human", "comment_id": comment_id}


def open_pr(state: RunState, runtime: Runtime[RunContext]) -> Update:
    """Open the PR, then link it from the ticket."""
    ctx, key = runtime.context, state["ticket_key"]
    spec = TicketSpec.model_validate(state["spec"])
    body = pr_body(
        ctx.jira.browse_url(key),
        spec,
        Plan.model_validate(state["plan"]),
        DevResult.model_validate(state["dev"]),
        state["subtask_keys"],
        VerifyResult.model_validate(state["verify"]) if "verify" in state else None,
    )
    number, url = ctx.open_pr(state["branch"], pr_title(key, spec), body)
    return {"pr_number": number, "pr_url": url, "outcome": "in_review"}


def link_pr(state: RunState, runtime: Runtime[RunContext]) -> Update:
    """Link the PR from the ticket. Its own node: a failed comment resumes here
    without reopening the PR, and a saved PR isn't commented on twice."""
    runtime.context.jira.add_comment(state["ticket_key"], pr_comment(state["pr_url"]))
    return {}


def review(state: RunState, runtime: Runtime[RunContext]) -> Update:
    ctx = runtime.context
    with ctx.agent_run("reviewer") as run_id:
        previous = state.get("review")
        # The developer's summaries only, never its conversation: an independent review
        summary = state["dev"]["summary"]
        qa = state.get("verify", {}).get("qa")
        if qa and qa["bugs"]:
            bugs = "\n".join(f"- criterion {b['criterion']}: {b['problem']}" for b in qa["bugs"])
            summary += f"\n\nBrowser tests (QA agent) found app bugs:\n{bugs}"
        if notes := state.get("verify", {}).get("notes"):
            summary += (
                "\n\nThe checks noticed small repeated blocks (allowed, but judge them):\n"
                + "\n".join(f"- {n}" for n in notes)
            )
        risks = pr_risks(Plan.model_validate(state["plan"]), DevResult.model_validate(state["dev"]))
        if risks:
            summary += "\n\nCheck these spots closely first:\n" + "\n".join(
                f"- {r.where}: {r.what}" for r in risks
            )
        if "fix_dev" in state:
            summary += f"\n\nLatest fixes:\n{state['fix_dev']['summary']}"
            summary += f"\n\n{FIX_CHECKS_NOTE}"
        result = ctx.make_review(
            TicketSpec.model_validate(state["spec"]),
            Plan.model_validate(state["plan"]),
            state["branch"],
            state["commit_sha"],
            summary,
            Review.model_validate(previous) if previous else None,
            run_id,
        )
    return {"review": result.model_dump(), "reviews": state.get("reviews", 0) + 1}


# What the reviewer is told about a fix round's checks, so round 2 knows what ran
FIX_CHECKS_NOTE = (
    "After the fixes, lint, typecheck, unit tests, the build (when the repo has a build "
    "script) and the placeholder and secret scans ran again and passed. The browser "
    "tests did not run again."
)


def route_after_review(state: RunState) -> Literal["count_fix", "post_review"]:
    wants_changes = state["review"]["verdict"] == "changes_requested"
    return "count_fix" if wants_changes and state.get("fixes", 0) < MAX_FIXES else "post_review"


def count_fix(state: RunState) -> Update:
    """Count the fix round before it runs (and pushes); see recount_crashed_fix."""
    return {"fixes": state.get("fixes", 0) + 1}


def recount_crashed_fix(
    graph: CompiledStateGraph[Any, Any, Any, Any], config: RunnableConfig
) -> None:
    """Before resuming a run that crashed in `fix`: send it back through the review's
    routing, so the redo counts as a new round (the crashed try may have pushed) and a
    run out of rounds goes to post_review instead of pushing again."""
    if graph.get_state(config).next == ("fix",):
        graph.update_state(config, {}, as_node="review")


def fix(state: RunState, runtime: Runtime[RunContext]) -> Update:
    ctx = runtime.context
    try:
        with ctx.agent_run("developer") as run_id:
            dev, head_sha = ctx.make_fix(
                state["ticket_key"],
                TicketSpec.model_validate(state["spec"]),
                Plan.model_validate(state["plan"]),
                Review.model_validate(state["review"]),
                state["branch"],
                run_id,
                state["commit_sha"],
            )
    except PipelineStop as stop:
        return {"problem": str(stop)}
    update: Update = {"fix_dev": dev.model_dump(), "problem": dev.problem or ""}
    return update if dev.problem else {**update, "head_sha": head_sha}


def route_after_fix(state: RunState) -> Literal["post_problem", "review"]:
    return "post_problem" if state.get("problem") else "review"


def post_review(state: RunState, runtime: Runtime[RunContext]) -> Update:
    """The final review goes on the PR; the run ends with or without approval."""
    result = Review.model_validate(state["review"])
    runtime.context.comment_pr(state["pr_number"], review_markdown(result, state["reviews"]))
    approved = result.verdict == "approve"
    return {"outcome": "ready_to_merge" if approved else "needs_human"}


def build_graph(
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> CompiledStateGraph[RunState, RunContext, RunInput, RunState]:
    builder = StateGraph(RunState, context_schema=RunContext, input_schema=RunInput)
    builder.add_node("fetch_ticket", fetch_ticket)
    builder.add_node("read_ticket", read)
    builder.add_node("post_questions", post_questions)
    builder.add_node("plan", plan)
    builder.add_node("post_conflicts", post_conflicts)
    builder.add_node("post_plan", post_plan)
    builder.add_node("await_plan_approval", await_plan_approval)
    builder.add_node("create_subtasks", create_subtasks)
    builder.add_node("develop", develop)
    builder.add_node("verify", verify)
    builder.add_node("open_pr", open_pr)
    builder.add_node("post_problem", post_problem)
    builder.add_node("review", review)
    builder.add_node("link_pr", link_pr)
    builder.add_node("count_fix", count_fix)
    builder.add_node("fix", fix)
    builder.add_node("post_review", post_review)

    builder.add_edge(START, "fetch_ticket")
    builder.add_edge("fetch_ticket", "read_ticket")
    builder.add_conditional_edges("read_ticket", route_after_reader)
    builder.add_edge("post_questions", END)
    builder.add_conditional_edges("plan", route_after_plan)
    builder.add_edge("post_conflicts", END)
    builder.add_edge("post_plan", "await_plan_approval")
    builder.add_conditional_edges("await_plan_approval", route_after_approval)
    builder.add_edge("create_subtasks", "develop")
    builder.add_conditional_edges("develop", route_after_develop)
    builder.add_conditional_edges("verify", route_after_verify)
    builder.add_edge("post_problem", END)
    builder.add_edge("open_pr", "link_pr")
    builder.add_edge("link_pr", "review")
    builder.add_edge("count_fix", "fix")
    builder.add_conditional_edges("review", route_after_review)
    builder.add_conditional_edges("fix", route_after_fix)
    builder.add_edge("post_review", END)
    # The checkpointer saves the state after every node, so a run can resume (step 2).
    return builder.compile(checkpointer=checkpointer)
