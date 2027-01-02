"""The benchmark's reproducibility settings (F-57, F-58): pinned provider and sampling
reach OpenRouter, and the provider that answered is recorded. No model calls."""

import json

import httpx2

from experiments import bench
from services.openrouter import OpenRouterClient, RecordingClient
from tests.test_openrouter import chat_reply


def test_pinned_provider_and_sampling_reach_openrouter() -> None:
    sent: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=chat_reply(provider="DeepInfra"))

    client = RecordingClient(
        "k",
        transport=httpx2.MockTransport(handler),
        provider={"order": ["DeepInfra"], "allow_fallbacks": False},
        sampling={"temperature": 0, "seed": 7},
    )
    client.chat("deepseek/x", [{"role": "user", "content": "hi"}])
    client.chat("deepseek/x", [{"role": "user", "content": "hi"}])
    assert sent[0]["provider"] == {
        "require_parameters": True,
        "order": ["DeepInfra"],
        "allow_fallbacks": False,
    }
    assert (sent[0]["temperature"], sent[0]["seed"]) == (0, 7)
    assert client.answered == {"minimax/minimax-m3 @ DeepInfra": 2}


def test_runs_send_no_bench_settings() -> None:
    sent: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=chat_reply())

    reply = OpenRouterClient("k", transport=httpx2.MockTransport(handler)).chat("m", [])
    assert sent[0]["provider"] == {"require_parameters": True}
    assert "temperature" not in sent[0] and "seed" not in sent[0]
    assert reply.provider == ""


def test_the_playground_is_pinned_to_a_full_sha() -> None:
    assert len(bench.PLAYGROUND_SHA) == 40 and int(bench.PLAYGROUND_SHA, 16)
