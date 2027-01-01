"""App settings, loaded from backend/.env (or real environment variables).

Every value is optional so the app can start before all accounts exist.
A missing value shows up as "not configured" in /health instead of a crash.
Secrets use SecretStr so they never appear in logs, errors, or repr().
"""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",  # ignore unknown variables instead of failing
    )

    # Browser origins allowed to call the API (the Next.js dev server; the live site in production)
    cors_origins: list[str] = ["http://localhost:3000"]
    # The website whose login tokens the API accepts (api/auth.py), e.g.
    # https://agent-dev-team-jade.vercel.app. Unset = protected endpoints refuse everyone.
    website_url: str | None = None
    # This API's own public address, e.g. https://api-production-fb5a3f25.up.railway.app.
    # PRs link to QA's recordings under it (/recordings). Unset = recordings aren't kept.
    public_api_url: str | None = None

    # Neon Postgres (connection strings contain the password)
    database_url: SecretStr | None = None
    database_url_test: SecretStr | None = None
    # Neon's direct (unpooled) endpoint for migrations on main (alembic/env.py); optional
    database_url_direct: SecretStr | None = None

    # Redis: local only, no password
    redis_url: str = "redis://localhost:6379/0"

    # Cloudflare R2
    r2_account_id: str | None = None
    r2_access_key_id: SecretStr | None = None
    r2_secret_access_key: SecretStr | None = None
    r2_bucket: str | None = None

    # GitHub agent organization
    github_token: SecretStr | None = None
    github_org: str | None = None

    # OpenRouter
    openrouter_api_key: SecretStr | None = None

    # Figma: reads designs linked from tickets (a personal access token, file read scope)
    figma_token: SecretStr | None = None

    # Where agent code runs: "docker" (local, default) or "e2b" (cloud microVMs, for
    # hosts without Docker such as Railway). E2B needs its API key.
    sandbox_backend: Literal["docker", "e2b"] = "docker"
    e2b_api_key: SecretStr | None = None
    # Which sandbox image: set by scripts/deploy-backend.sh --sandbox to that build's name
    e2b_template: str = "mas-sandbox"

    # Jira Cloud: where v1 tickets come from (basic auth: account email + API token)
    jira_base_url: str | None = None  # e.g. https://your-site.atlassian.net
    jira_email: str | None = None
    jira_api_token: SecretStr | None = None

    # v1 pipeline: the one repo agents work on, and who owns its project in the database
    agent_repo: str | None = None  # GitHub owner/name, e.g. skher9/agent-playground
    agent_owner_email: str | None = None
    agent_owner_auth_id: str | None = None  # the owner's login user id (JWT sub); wins over email
    # The Jira project the demo's tickets live in, e.g. KAN (for board links)
    jira_project_key: str | None = None

    # Encrypts the Jira and GitHub tokens users connect (services/secret_box.py).
    # Unset = users can't connect their own project; the demo still works.
    integrations_key: SecretStr | None = None

    # Log lines: "json" (Railway: one object per line, filterable by run) or "text"
    log_format: Literal["json", "text"] = "text"

    # LLM costs. OpenRouter bills in USD; we log and limit in ₹.
    # Rate from the Services doc (July 2026); update by hand when it drifts.
    usd_to_inr: Decimal = Decimal("96.5")
    # Budget guard: a story run (one feature, all its tasks together) stops past this.
    story_budget_inr: Decimal = Decimal("50")
    # All runs together, last 24 hours. Hidden from visitors; protects the bill.
    daily_budget_inr: Decimal = Decimal("300")
    # Runs on one user's own projects, last 24 hours, so one user can't use up the
    # daily budget the demo needs.
    user_daily_budget_inr: Decimal = Decimal("100")
    # Every account but the owner's, together, last 24 hours: the rest of daily_budget_inr
    # stays for the owner's own runs and demos, however busy the site gets
    visitor_daily_budget_inr: Decimal = Decimal("150")
    # Cloud sandbox minutes (E2B) for all runs together, last 24 hours. E2B bills each
    # second a sandbox is alive (~₹0.6 an hour at 2 vCPU) and offers no spend limit.
    daily_sandbox_minutes: Decimal = Decimal("300")
    # Runs each account may start (orchestrator/credits.py); AGENT_OWNER_EMAIL has no limit
    free_runs: int = 3


@lru_cache
def get_settings() -> Settings:
    """Read settings once and reuse them (the .env file is parsed a single time)."""
    return Settings()
