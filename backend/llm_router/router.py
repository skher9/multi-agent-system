"""complete(): the single doorway every agent uses to call a model.

It refuses a call that could take the story past its budget, picks the model for the
role, retries failures that are worth retrying, times the call, converts OpenRouter's USD
cost to ₹, and records one llm_calls row per attempt OpenRouter may bill.
"""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from llm_router.budget import (
    AGENT_BUDGETS_INR,
    RESERVE_EXEMPT,
    REVIEWER_RESERVE_INR,
    STRONG_BUDGET_MULTIPLIER,
    AgentBudgetExceededError,
    AgentSpendLookup,
    BudgetExceededError,
    DailyBudgetExceededError,
    DailySpendLookup,
    SpendLookup,
    VisitorBudgetExceededError,
    VisitorSpendLookup,
)
from llm_router.models import (
    FIXED_MODEL,
    PRICES_USD_PER_M,
    REASONING_EFFORT,
    STRONG_MODEL,
    UNKNOWN_PRICE_USD_PER_M,
    Role,
    model_for,
)
from services.openrouter import ChatResponse, OpenRouterClient, OpenRouterError

logger = logging.getLogger(__name__)

# Waits before each retry. About 40s in total: enough to ride out a provider blip
# (seen live: OpenRouter 502 "upstream error" for a few seconds) without hanging a run.
RETRY_WAITS_SECONDS = (1, 2, 5, 10, 20)
# A timeout is a billed attempt that took CHAT_TIMEOUT_SECONDS (5 min): retry at most two,
# and give up on any call still failing after this long in all.
MAX_TIMEOUT_RETRIES = 2
MAX_CALL_SECONDS = 16 * 60

# Estimates, used before a call and for an attempt billed without a cost: pessimistic on
# purpose. Prompts average ~4 characters a token; 3 errs high.
CHARS_PER_TOKEN = 3
DEFAULT_OUTPUT_TOKENS = 8000  # a call that sets no max_tokens
# One review call, for the reviewer's reserve: its prompt (diff, files, rubric) and
# agents/reviewer.py's MAX_OUTPUT_TOKENS, on the strong model every review uses.
REVIEW_CALL_TOKENS = (60_000, 12_000)

# llm_calls.cost_inr is Numeric(12, 4)
PAISA_PRECISION = Decimal("0.0001")


@dataclass(frozen=True)
class CallRecord:
    """One successful model call, ready to save. Field names match the llm_calls table."""

    agent_run_id: int
    model: str
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    cost_inr: Decimal
    latency_ms: int
    # True: an attempt OpenRouter may have billed without reporting a cost (it timed out,
    # or failed mid-generation); cost_inr is then our pessimistic estimate
    estimated: bool = False


Recorder = Callable[[CallRecord], None]


class LlmRouter:
    def __init__(
        self,
        client: OpenRouterClient,
        record: Recorder,
        usd_to_inr: Decimal,
        story_spend: SpendLookup,
        story_budget_inr: Decimal,
        sleep: Callable[[float], None] = time.sleep,  # tests pass a no-op
        daily_spend: DailySpendLookup | None = None,
        daily_budget_inr: Decimal | None = None,
        agent_spend: AgentSpendLookup | None = None,
        visitor_spend: VisitorSpendLookup | None = None,
        visitor_budget_inr: Decimal | None = None,
        model_override: str | None = None,
        routing: bool = True,
    ) -> None:
        """model_override: one model for every role (escalation keeps its own), for
        comparing models on the benchmark without touching models.py."""
        self._client = client
        self._record = record
        self._usd_to_inr = usd_to_inr
        self._story_spend = story_spend
        self._story_budget_inr = story_budget_inr
        self._sleep = sleep
        self._daily_spend = daily_spend
        self._daily_budget_inr = daily_budget_inr
        self._agent_spend = agent_spend
        self._visitor_spend = visitor_spend
        self._visitor_budget_inr = visitor_budget_inr
        self._model_override = model_override
        self._routing = routing  # False: ignore routing's strong model (benchmark baseline)

    def estimate_inr(self, model: str, input_tokens: int, output_tokens: int) -> Decimal:
        """What a call could cost at most, in ₹, from the listed prices."""
        prompt, completion = PRICES_USD_PER_M.get(model, UNKNOWN_PRICE_USD_PER_M)
        usd = (prompt * input_tokens + completion * output_tokens) / 1_000_000
        return (usd * self._usd_to_inr).quantize(PAISA_PRECISION, rounding=ROUND_HALF_UP)

    def review_reserve_inr(self) -> Decimal:
        return max(REVIEWER_RESERVE_INR, self.estimate_inr(STRONG_MODEL, *REVIEW_CALL_TOKENS))

    def complete(
        self,
        *,
        role: Role,
        messages: list[dict[str, Any]],
        agent_run_id: int,
        escalate: bool = False,
        strong: bool = False,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> ChatResponse:
        strong = strong and self._routing
        cap = AGENT_BUDGETS_INR.get(str(role))
        if cap is not None and strong:
            cap *= STRONG_BUDGET_MULTIPLIER
        model = model_for(role, escalate=escalate, strong=strong)
        if self._model_override and not escalate and not strong and role not in FIXED_MODEL:
            model = self._model_override
        input_tokens = len(json.dumps([messages, tools or []])) // CHARS_PER_TOKEN
        output_tokens = max_tokens or DEFAULT_OUTPUT_TOKENS
        estimate = self.estimate_inr(model, input_tokens, output_tokens)
        first_try = time.monotonic()
        attempt = timeouts = 0
        while True:
            # Before every attempt, retries too: a billed failure counts against the budget
            self._check_budgets(str(role), agent_run_id, estimate, None if escalate else cap)
            started = time.perf_counter()
            try:
                response = self._client.chat(
                    model,
                    messages,
                    tools=tools,
                    response_format=response_format,
                    session_id=f"agent-run-{agent_run_id}",
                    max_tokens=max_tokens,
                    reasoning_effort=None if escalate else REASONING_EFFORT.get(role),
                )
                break
            except OpenRouterError as exc:
                if exc.billed:
                    self._record(
                        CallRecord(
                            agent_run_id=agent_run_id,
                            model=model,
                            input_tokens=input_tokens,
                            cached_tokens=0,
                            output_tokens=output_tokens,
                            cost_inr=estimate,
                            latency_ms=round((time.perf_counter() - started) * 1000),
                            estimated=True,
                        )
                    )
                timeouts += exc.status_code == 408
                if (
                    not exc.retryable
                    or attempt == len(RETRY_WAITS_SECONDS)
                    or timeouts > MAX_TIMEOUT_RETRIES
                    or time.monotonic() - first_try > MAX_CALL_SECONDS
                ):
                    raise
                wait = RETRY_WAITS_SECONDS[attempt]
                logger.warning("%s; retrying %s in %ss", exc, model, wait)
                self._sleep(wait)
                attempt += 1
        latency_ms = round((time.perf_counter() - started) * 1000)

        usage = response.usage
        self._record(
            CallRecord(
                agent_run_id=agent_run_id,
                model=response.model,  # what actually answered (and was billed)
                input_tokens=usage.prompt_tokens,
                cached_tokens=usage.cached_tokens,
                output_tokens=usage.completion_tokens,
                cost_inr=(usage.cost_usd * self._usd_to_inr).quantize(
                    PAISA_PRECISION, rounding=ROUND_HALF_UP
                ),
                latency_ms=latency_ms,
            )
        )
        return response

    def _check_budgets(
        self, role: str, agent_run_id: int, estimate: Decimal, cap: Decimal | None
    ) -> None:
        """Refuse a call that could take spend past a budget: checked with the call's
        estimate, so a call can't start on the last paisa and overshoot by its whole cost.
        Concurrent calls can still overshoot by about one call each; that stays small with
        today's setup (one worker replica, two runs at a time, no model calls in the API)."""
        if self._daily_spend is not None and self._daily_budget_inr is not None:
            today = self._daily_spend()
            if today + estimate > self._daily_budget_inr:
                raise DailyBudgetExceededError(today, self._daily_budget_inr)
        if self._visitor_spend is not None and self._visitor_budget_inr is not None:
            visitors = self._visitor_spend(agent_run_id)  # None: the owner's story
            if visitors is not None and visitors + estimate > self._visitor_budget_inr:
                raise VisitorBudgetExceededError(visitors, self._visitor_budget_inr)
        spent = self._story_spend(agent_run_id)
        reserve = Decimal(0) if role in RESERVE_EXEMPT else self.review_reserve_inr()
        if spent + estimate > self._story_budget_inr - reserve:
            raise BudgetExceededError(spent, self._story_budget_inr)
        if self._agent_spend is not None and cap is not None:
            mine = self._agent_spend(agent_run_id)
            if mine >= cap:
                raise AgentBudgetExceededError(role, mine, cap)
