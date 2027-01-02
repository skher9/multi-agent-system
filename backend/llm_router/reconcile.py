"""Daily check that our llm_calls rows account for what OpenRouter billed the key.

Costs we can't see (an attempt billed after we stopped waiting, a call made outside the
router) show up here as OpenRouter's number running ahead of ours. Logged as a warning
for the operator; nothing is blocked (the per-key credit limit on OpenRouter is the stop).
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from db.models import LlmCall
from services.openrouter import OpenRouterClient

logger = logging.getLogger(__name__)

# Ahead by more than this share (and a few cents, for rounding) is worth a look
TOLERANCE = Decimal("0.2")
SLACK_USD = Decimal("0.05")


@dataclass(frozen=True)
class Reconciliation:
    openrouter_usd: Decimal  # the key's spend today (UTC), per OpenRouter
    recorded_usd: Decimal  # our llm_calls today (UTC), converted back to USD
    limit_usd: Decimal | None  # the key's credit limit; None: no limit set

    @property
    def unaccounted(self) -> bool:
        return self.openrouter_usd > self.recorded_usd * (1 + TOLERANCE) + SLACK_USD


def reconcile(
    client: OpenRouterClient, factory: sessionmaker[Session], usd_to_inr: Decimal
) -> Reconciliation:
    usage = client.key_usage()
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    with factory() as session:
        inr = session.scalar(
            select(func.coalesce(func.sum(LlmCall.cost_inr), 0)).where(
                LlmCall.created_at >= midnight
            )
        )
    result = Reconciliation(usage.daily_usd, Decimal(inr or 0) / usd_to_inr, usage.limit_usd)
    if result.unaccounted:
        logger.warning(
            "OpenRouter billed $%s today, our llm_calls account for $%.4f: some spend is "
            "unrecorded (local benchmarks on the same key also count)",
            result.openrouter_usd,
            result.recorded_usd,
        )
    if result.limit_usd is None:
        logger.warning("the OpenRouter key has no credit limit: set one on the dashboard")
    logger.info(
        "reconciled OpenRouter $%s vs recorded $%.4f", result.openrouter_usd, result.recorded_usd
    )
    return result
