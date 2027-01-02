"""Property test for the agent loop's idle count: only replies without a tool call in a
row end a turn, however they are spread (F-89)."""

from hypothesis import given
from hypothesis import strategies as st

from agents.loop import MAX_IDLE_ROUNDS
from tests.test_agent_loop import Script, call, reply


@given(st.lists(st.integers(0, MAX_IDLE_ROUNDS), min_size=1, max_size=6))
def test_loop_idle_resets(idles: list[int]) -> None:
    """Runs of up to MAX_IDLE_ROUNDS idle replies, each ended by a tool call, then finish."""
    replies = []
    for i, count in enumerate(idles):
        replies += [reply(content="thinking...")] * count
        replies.append(reply(call("read_file", {"path": f"f{i}.ts"}, f"c{i}")))
    script = Script(*replies, reply(call("finish", {"summary": "done"})))
    assert script.run(max_tool_calls=40).summary == "done"
    assert len(script.tool_calls) == len(idles)
