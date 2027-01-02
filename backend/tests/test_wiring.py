"""open_pipeline(): a real Pipeline from settings, every client closed after (F-49).

The database, checkpointer and outside clients are replaced by recording fakes, so the
test checks the wiring itself: which settings go where, and what is closed.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from pydantic import SecretStr

from api.config import Settings
from orchestrator import wiring
from orchestrator.projects import Credentials
from orchestrator.wiring import NotConfiguredError, open_pipeline

FULL = {
    "database_url": SecretStr("postgresql+psycopg://u:p@db/x"),
    "openrouter_api_key": SecretStr("sk-or-test"),
    "jira_base_url": "https://acme.atlassian.net",
    "jira_email": "me@acme.io",
    "jira_api_token": SecretStr("jira-token"),
    "jira_project_key": "KAN",
    "agent_repo": "skher9/agent-playground",
    "agent_owner_email": "owner@example.com",
    "github_token": SecretStr("ghp_test"),
    "r2_account_id": "acct",
    "r2_access_key_id": SecretStr("key"),
    "r2_secret_access_key": SecretStr("secret"),
    "r2_bucket": "bucket",
    "public_api_url": "https://api.x/",
}


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **{**FULL, **overrides})  # type: ignore[call-arg]


class Closes:
    """A client that remembers how it was made and whether it was closed."""

    made: list["Closes"] = []

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args, self.kwargs, self.closed = args, kwargs, False
        Closes.made.append(self)

    def close(self) -> None:
        self.closed = True


class Jira(Closes): ...


class OpenRouter(Closes): ...


class GitHub(Closes): ...


class Figma(Closes): ...


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    Closes.made = []
    seen: dict[str, Any] = {"e2b": []}

    @contextmanager
    def checkpointer(url: str) -> Iterator[str]:
        seen["checkpoint_url"] = url
        yield "saver"

    def ensure_project(factory: Any, **kwargs: Any) -> int:
        seen["project"] = kwargs
        return 41

    monkeypatch.setattr(wiring, "make_session_factory", lambda url: f"factory:{url}")
    monkeypatch.setattr(wiring, "ensure_project", ensure_project)
    monkeypatch.setattr(wiring, "postgres_checkpointer", checkpointer)
    monkeypatch.setattr(wiring, "r2_from_settings", lambda settings: "r2")
    monkeypatch.setattr(wiring, "JiraClient", Jira)
    monkeypatch.setattr(wiring, "OpenRouterClient", OpenRouter)
    monkeypatch.setattr(wiring, "GitHubClient", GitHub)
    monkeypatch.setattr(wiring, "FigmaClient", Figma)
    monkeypatch.setattr(wiring.sandbox_e2b, "configure", lambda config: seen["e2b"].append(config))
    return seen


def test_open_pipeline_builds_the_demo_pipeline(fakes: dict[str, Any]) -> None:
    with open_pipeline(settings()) as pipeline:
        assert pipeline.project_id == 41
        assert fakes["project"] == {
            "owner_email": "owner@example.com",
            "name": "agent-playground",
            "repo_url": "https://github.com/skher9/agent-playground.git",
        }
        assert pipeline.repo == "skher9/agent-playground"
        assert pipeline.recordings_url == "https://api.x/recordings"
        assert pipeline.figma is None  # no token: tickets with a design can't be built
        assert pipeline.checkpointer == "saver"
        assert pipeline.storage == "r2"  # type: ignore[comparison-overlap]
        assert pipeline.github_token == "ghp_test"
        jira = next(c for c in Closes.made if isinstance(c, Jira))
        assert jira.args == ("https://acme.atlassian.net", "me@acme.io", "jira-token")
    assert fakes["checkpoint_url"] == "postgresql+psycopg://u:p@db/x"
    assert fakes["e2b"] == [None]  # docker: E2B switched off
    assert Closes.made and all(client.closed for client in Closes.made)


def test_database_url_overrides_settings(fakes: dict[str, Any]) -> None:
    with open_pipeline(settings(), database_url="postgresql+psycopg://test/t") as pipeline:
        assert pipeline.factory == "factory:postgresql+psycopg://test/t"  # type: ignore[comparison-overlap]


def test_figma_token_makes_a_figma_client_that_is_closed(fakes: dict[str, Any]) -> None:
    with open_pipeline(settings(figma_token=SecretStr("figd_x"))) as pipeline:
        assert isinstance(pipeline.figma, Figma)
    assert pipeline.figma.closed


def test_no_public_api_url_keeps_no_recordings(fakes: dict[str, Any]) -> None:
    with open_pipeline(settings(public_api_url=None)) as pipeline:
        assert pipeline.recordings_url == ""


def test_missing_settings_are_named(fakes: dict[str, Any]) -> None:
    with (
        pytest.raises(NotConfiguredError, match="OPENROUTER_API_KEY, R2_BUCKET"),
        open_pipeline(settings(openrouter_api_key=None, r2_bucket=None)),
    ):
        pass


def test_open_pipeline_own_project_needs_integrations_key(fakes: dict[str, Any]) -> None:
    with (
        pytest.raises(NotConfiguredError, match="INTEGRATIONS_KEY"),
        open_pipeline(settings(), project_id=5),
    ):
        pass


def test_open_pipeline_own_project_uses_the_users_credentials(
    fakes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    own = Credentials(
        jira_site="https://octo.atlassian.net",
        jira_email="o@octo.io",
        jira_token="their-jira",
        jira_project_key="OCT",
        repo="octo/shop",
        github_token="their-gh",
    )
    monkeypatch.setattr(wiring, "credentials", lambda factory, project_id, box: own)
    key = "x" * 43 + "="  # a Fernet-shaped key; SecretBox isn't exercised by the fake
    monkeypatch.setattr(wiring, "SecretBox", lambda k: ("box", k))
    with open_pipeline(settings(integrations_key=SecretStr(key)), project_id=5) as pipeline:
        assert pipeline.project_id == 5
        assert pipeline.repo == "octo/shop"
        assert pipeline.repo_url == "https://github.com/octo/shop.git"
        assert pipeline.github_token == "their-gh"
        assert "project" not in fakes  # the demo project is never made for an own run
        jira = next(c for c in Closes.made if isinstance(c, Jira))
        assert jira.args == ("https://octo.atlassian.net", "o@octo.io", "their-jira")


def test_open_pipeline_e2b_needs_a_key(fakes: dict[str, Any]) -> None:
    with (
        pytest.raises(NotConfiguredError, match="E2B_API_KEY"),
        open_pipeline(settings(sandbox_backend="e2b")),
    ):
        pass


def test_open_pipeline_e2b_is_configured_with_its_key(fakes: dict[str, Any]) -> None:
    with open_pipeline(settings(sandbox_backend="e2b", e2b_api_key=SecretStr("e2b_k"))):
        pass
    (config,) = fakes["e2b"]
    assert config is not None and config.api_key == "e2b_k"


def test_open_pipeline_closes_clients_when_the_run_raises(fakes: dict[str, Any]) -> None:
    with pytest.raises(RuntimeError, match="the run broke"), open_pipeline(settings()):
        raise RuntimeError("the run broke")
    assert Closes.made and all(client.closed for client in Closes.made)
