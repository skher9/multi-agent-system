"""Run the whole pipeline on one real Jira ticket, in the foreground. SPENDS REAL CREDITS
(stops at the ₹50 story budget) and acts for real: Jira subtasks and comments, a pushed
branch and a PR on AGENT_REPO.

    cd backend && uv run python -m orchestrator.try_run KAN-4               # test database
    cd backend && uv run python -m orchestrator.try_run KAN-4 --production  # the live one

Records go to the Neon test branch (DATABASE_URL_TEST) unless --production is given:
backend/.env's DATABASE_URL is production, and a script shouldn't reach it by default.
Needs Docker with the mas-sandbox image and npm-proxy, or SANDBOX_BACKEND=e2b.
"""

import argparse
import logging

from api.config import get_settings
from orchestrator.runner import run_ticket
from orchestrator.wiring import open_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one Jira ticket through the pipeline.")
    parser.add_argument("ticket", help="Jira key, e.g. KAN-4")
    parser.add_argument(
        "--production",
        action="store_true",
        help="record in the production database (DATABASE_URL) instead of the test branch",
    )
    args = parser.parse_args()
    settings = get_settings()
    database = settings.database_url if args.production else settings.database_url_test
    if database is None:
        raise SystemExit(
            "DATABASE_URL is not set" if args.production else "DATABASE_URL_TEST is not set"
        )

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    # httpx2 logs every request line; keep the output to our own progress
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    with open_pipeline(settings, database_url=database.get_secret_value()) as pipeline:
        final = run_ticket(pipeline, args.ticket)
    print(f"\n=== {args.ticket}: {final['outcome']}")
    for key in ("subtask_keys", "branch", "pr_url", "reviews", "fixes"):
        if key in final:
            print(f"{key}: {final[key]}")


if __name__ == "__main__":
    main()
