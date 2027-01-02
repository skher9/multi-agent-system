"""Property test for the router's spend accounting under failures (F-25, F-94)."""

from hypothesis import given
from hypothesis import strategies as st

from tests.test_llm_router import run_sequence

KINDS = st.sampled_from(["ok", "408", "in_body", "502", "429", "400"])


@given(st.lists(KINDS, max_size=8), st.integers(0, 50))
def test_router_records_every_billed_attempt(sequence: list[str], spent_inr: int) -> None:
    """Every attempt that may be billed gets a row, and none starts once the recorded
    spend plus its estimate would pass the budget."""
    billed, estimated, started_within_budget = run_sequence(sequence, spent_inr)
    assert billed == estimated
    assert started_within_budget
