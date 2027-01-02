import ast
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest

from llm_router.budget import (
    AGENT_BUDGETS_INR,
    AgentBudgetExceededError,
    BudgetExceededError,
    DailyBudgetExceededError,
    VisitorBudgetExceededError,
)
from llm_router.models import Role
from llm_router.router import CallRecord, LlmRouter
from services.openrouter import OpenRouterClient, OpenRouterError

BACKEND_DIR = Path(__file__).resolve().parent.parent


def reply(cost: float = 0.001, model: str = "deepseek/deepseek-v4.1-flash") -> dict[str, Any]:
    return {
        "model": model,
        "choices": [{"finish_reason": "stop", "message": {"content": "done"}}],
        "usage": {
            "prompt_tokens": 1200,
            "completion_tokens": 30,
            "cost": cost,
            "prompt_tokens_details": {"cached_tokens": 1000},
        },
    }


def make_router(
    handler: Callable[[httpx2.Request], httpx2.Response],
    spent_inr: Decimal = Decimal("0"),
) -> tuple[LlmRouter, list[CallRecord], list[float]]:
    records: list[CallRecord] = []
    waits: list[float] = []
    client = OpenRouterClient("fake-key", transport=httpx2.MockTransport(handler))
    router = LlmRouter(
        client,
        records.append,
        Decimal("96.5"),
        story_spend=lambda _run_id: spent_inr,
        story_budget_inr=Decimal("50"),
        sleep=waits.append,
    )
    return router, records, waits


def test_refuses_calls_once_story_budget_is_used() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("no model call should be made over budget")

    router, records, _ = make_router(handler, spent_inr=Decimal("50.0000"))
    with pytest.raises(BudgetExceededError) as exc_info:
        router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert exc_info.value.spent_inr == Decimal("50.0000")
    assert records == []


def test_allows_calls_whose_estimate_fits() -> None:
    # A reviewer call with no messages and 1000 output tokens: a few paise
    router, records, _ = make_router(
        lambda _: httpx2.Response(200, json=reply()), spent_inr=Decimal("49.5")
    )
    router.complete(role=Role.REVIEWER, messages=[], agent_run_id=1, max_tokens=1000)
    assert len(records) == 1


def test_refuses_a_call_whose_estimate_would_cross_the_budget() -> None:
    """Checked with the call's estimate, not after: no starting on the last paisa."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("no model call should be made")

    router, _, _ = make_router(handler, spent_inr=Decimal("49.9"))
    with pytest.raises(BudgetExceededError):
        router.complete(role=Role.REVIEWER, messages=[], agent_run_id=1, max_tokens=12000)


def test_other_roles_leave_the_reviewer_its_reserve() -> None:
    """The review is the last check: other roles stop short of the budget by the reserve."""
    router, records, _ = make_router(lambda _: httpx2.Response(200, json=reply()))
    reserve = router.review_reserve_inr()
    spent = Decimal("50") - reserve
    router, records, _ = make_router(lambda _: httpx2.Response(200, json=reply()), spent)
    with pytest.raises(BudgetExceededError):
        router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1, max_tokens=100)
    router.complete(role=Role.REVIEWER, messages=[], agent_run_id=1, max_tokens=100)
    assert len(records) == 1


def test_reserve_grows_with_a_dear_review_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """When one review call is estimated above the fixed reserve, the reserve is that."""
    from llm_router import router as router_module

    monkeypatch.setattr(router_module, "REVIEW_CALL_TOKENS", (2_000_000, 12_000))
    router, _, _ = make_router(lambda _: httpx2.Response(200, json=reply()))
    reserve = router.review_reserve_inr()
    assert reserve > Decimal("16")  # 2M tokens on V4 Pro: about ₹250
    assert reserve == router.estimate_inr("deepseek/deepseek-v4-pro", 2_000_000, 12_000)


def daily_router(spent_today: Decimal) -> tuple[LlmRouter, list[CallRecord]]:
    records: list[CallRecord] = []
    client = OpenRouterClient(
        "fake-key", transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=reply()))
    )
    router = LlmRouter(
        client,
        records.append,
        Decimal("96.5"),
        story_spend=lambda _run_id: Decimal("0"),
        story_budget_inr=Decimal("50"),
        daily_spend=lambda: spent_today,
        daily_budget_inr=Decimal("300"),
    )
    return router, records


def test_refuses_calls_once_daily_budget_is_used() -> None:
    router, records = daily_router(Decimal("299.95"))  # plus the call's estimate: over
    with pytest.raises(DailyBudgetExceededError, match="daily budget used"):
        router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert records == []


def test_daily_budget_stop_is_a_budget_stop() -> None:
    # Code that already handles a story budget stop handles the daily one too
    assert issubclass(DailyBudgetExceededError, BudgetExceededError)


def test_allows_calls_under_daily_budget() -> None:
    router, records = daily_router(Decimal("299"))
    router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert len(records) == 1


def test_a_visitors_run_stops_at_the_visitor_share_even_after_queueing() -> None:
    """The API refuses new visitor runs past the cap; a run queued before it (or resumed)
    stops here, at its next call, so visitors can't spend the owner's share [P2-6]."""
    client = OpenRouterClient(
        "fake-key", transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=reply()))
    )
    records: list[CallRecord] = []
    router = LlmRouter(
        client,
        records.append,
        Decimal("96.5"),
        story_spend=lambda _run_id: Decimal("0"),
        story_budget_inr=Decimal("50"),
        visitor_spend=lambda run_id: None if run_id == 1 else Decimal("150"),  # 1: owner's
        visitor_budget_inr=Decimal("150"),
    )
    with pytest.raises(VisitorBudgetExceededError):
        router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=2)
    router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert len(records) == 1
    assert issubclass(VisitorBudgetExceededError, DailyBudgetExceededError)  # budget_used


def test_picks_model_by_role_and_sends_run_session() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=reply())

    router, _, _ = make_router(handler)
    router.complete(role=Role.TICKET_READER, messages=[], agent_run_id=7)
    router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=7, escalate=True)

    assert sent[0]["model"] == "deepseek/deepseek-v4.1-flash"
    assert sent[0]["session_id"] == "agent-run-7"
    assert sent[1]["model"] == "deepseek/deepseek-v4-pro"


def test_records_tokens_and_cost_in_rupees() -> None:
    router, records, _ = make_router(lambda _: httpx2.Response(200, json=reply(cost=0.001)))
    router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=7)

    [record] = records
    assert record.agent_run_id == 7
    assert record.model == "deepseek/deepseek-v4.1-flash"
    assert record.input_tokens == 1200
    assert record.cached_tokens == 1000
    assert record.output_tokens == 30
    assert record.cost_inr == Decimal("0.0965")  # $0.001 x ₹96.5
    assert record.latency_ms >= 0


def test_cost_is_rounded_to_four_decimal_places() -> None:
    router, records, _ = make_router(lambda _: httpx2.Response(200, json=reply(cost=0.0000017)))
    router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    # 0.0000017 x 96.5 = 0.00016405 -> 0.0002
    assert records[0].cost_inr == Decimal("0.0002")


def test_retries_temporary_errors_then_succeeds() -> None:
    statuses = iter([429, 503, 200])

    def handler(_: httpx2.Request) -> httpx2.Response:
        status = next(statuses)
        if status == 200:
            return httpx2.Response(200, json=reply())
        return httpx2.Response(status, json={"error": {"code": status, "message": "busy"}})

    router, records, waits = make_router(handler)
    result = router.complete(role=Role.REVIEWER, messages=[], agent_run_id=1)

    assert result.content == "done"
    assert waits == [1, 2]
    assert len(records) == 1  # failed attempts aren't billed, so they aren't recorded


def test_gives_up_after_five_retries() -> None:
    calls = 0

    def handler(_: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(502, json={"error": {"code": 502, "message": "down"}})

    router, records, waits = make_router(handler)
    with pytest.raises(OpenRouterError):
        router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert calls == 6
    assert waits == [1, 2, 5, 10, 20]
    assert records == []


def test_does_not_retry_errors_that_would_fail_again() -> None:
    calls = 0

    def handler(_: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(402, json={"error": {"code": 402, "message": "no credits"}})

    router, _, waits = make_router(handler)
    with pytest.raises(OpenRouterError, match="no credits"):
        router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert calls == 1
    assert waits == []


def test_only_the_router_calls_models() -> None:
    """Every model call must go through llm_router, or its cost is never logged."""
    allowed = {BACKEND_DIR / "llm_router", BACKEND_DIR / "services" / "openrouter.py"}
    offenders = []
    for path in BACKEND_DIR.rglob("*.py"):
        parts = path.relative_to(BACKEND_DIR).parts
        if parts[0] in {".venv", "tests"} or any(path.is_relative_to(a) for a in allowed):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute) and node.attr == "chat":
                offenders.append(f"{path.relative_to(BACKEND_DIR)}:{node.lineno}")
    assert offenders == [], f"model calls outside llm_router: {offenders}"


def billed_timeouts_then_ok(timeouts: int) -> Callable[[httpx2.Request], httpx2.Response]:
    count = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal count
        count += 1
        if count <= timeouts:
            raise httpx2.ReadTimeout("slow", request=request)
        return httpx2.Response(200, json=reply())

    return handler


def test_timed_out_attempts_are_recorded() -> None:
    """A timeout may still be billed: each gets a pessimistic row, so the budget sees it."""
    router, records, _ = make_router(billed_timeouts_then_ok(2))
    router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1, max_tokens=1000)
    assert len(records) == 3
    assert [r.estimated for r in records] == [True, True, False]
    assert records[0].cost_inr == router.estimate_inr("deepseek/deepseek-v4.1-flash", 2, 1000)
    assert records[0].output_tokens == 1000


def test_a_third_timeout_gives_up() -> None:
    router, records, _ = make_router(billed_timeouts_then_ok(5))
    with pytest.raises(OpenRouterError) as exc_info:
        router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert exc_info.value.status_code == 408
    assert len(records) == 3  # three billed attempts, all recorded


def test_unbilled_errors_are_not_recorded() -> None:
    """A 502 before generation starts costs nothing, so it adds no row."""
    statuses = iter([502, 200])

    def handler(_: httpx2.Request) -> httpx2.Response:
        status = next(statuses)
        if status == 200:
            return httpx2.Response(200, json=reply())
        return httpx2.Response(status, json={"error": {"code": status, "message": "down"}})

    router, records, _ = make_router(handler)
    router.complete(role=Role.DEVELOPER, messages=[], agent_run_id=1)
    assert [r.estimated for r in records] == [False]


def run_sequence(sequence: list[str], spent_inr: int) -> tuple[int, int, bool]:
    """One reviewer call against a scripted failure sequence.
    -> (billed attempts, estimated rows, every attempt started within budget)."""
    spent = Decimal(spent_inr)
    billed = 0
    started_within = True
    budget = Decimal("50")

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal billed, started_within
        started_within &= spent + estimate <= budget
        kind = sequence.pop(0) if sequence else "ok"
        if kind == "ok":
            return httpx2.Response(200, json=reply())
        if kind == "408":
            billed += 1
            raise httpx2.ReadTimeout("slow", request=request)
        if kind == "in_body":
            billed += 1
            return httpx2.Response(200, json={"error": {"code": 502, "message": "died"}})
        code = int(kind)
        return httpx2.Response(code, json={"error": {"code": code, "message": "no"}})

    records: list[CallRecord] = []

    def record(call: CallRecord) -> None:
        nonlocal spent
        records.append(call)
        spent += call.cost_inr

    router = LlmRouter(
        OpenRouterClient("fake-key", transport=httpx2.MockTransport(handler)),
        record,
        Decimal("96.5"),
        story_spend=lambda _run_id: spent,
        story_budget_inr=budget,
        sleep=lambda _s: None,
    )
    estimate = router.estimate_inr("deepseek/deepseek-v4.1-flash", 2, 4000)
    try:
        router.complete(role=Role.REVIEWER, messages=[], agent_run_id=1, max_tokens=4000)
    except (OpenRouterError, BudgetExceededError):
        pass
    return billed, sum(r.estimated for r in records), started_within


def test_router_records_every_billed_attempt() -> None:
    """Random failure sequences: every attempt that may be billed is recorded, and no
    attempt starts once recorded spend plus its estimate passes the budget (seeded, so a
    failure reproduces)."""
    import random

    rng = random.Random(25)  # noqa: S311  (test data, not security)
    kinds = ["ok", "408", "in_body", "502", "429", "400"]
    for _ in range(300):
        sequence = [rng.choice(kinds) for _ in range(8)]
        billed, estimated, within = run_sequence(sequence, rng.randint(0, 50))
        assert billed == estimated
        assert within


def test_qa_has_a_per_turn_cap() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("no model call past QA's cap")

    client = OpenRouterClient("fake-key", transport=httpx2.MockTransport(handler))
    router = LlmRouter(
        client,
        lambda _call: None,
        Decimal("96.5"),
        story_spend=lambda _run_id: Decimal("12"),
        story_budget_inr=Decimal("50"),
        agent_spend=lambda _run_id: AGENT_BUDGETS_INR["qa"],
    )
    with pytest.raises(AgentBudgetExceededError, match="qa budget used"):
        router.complete(role=Role.QA, messages=[], agent_run_id=1)
