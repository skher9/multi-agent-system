"""Property test for the reviewer's quote check: an issue must quote the change, or the
lines right next to it (F-37)."""

from hypothesis import given
from hypothesis import strategies as st

from agents.reviewer import NEAR_ADDED_LINES, _near_added  # pyright: ignore[reportPrivateUsage]


@given(
    st.integers(1, 200),
    st.integers(1, 4),
    st.sets(st.integers(1, 220), max_size=10),
)
def test_review_quote_must_be_in_changed_lines(start: int, size: int, added: set[int]) -> None:
    quote = "\n".join(f"line {n}" for n in range(start, start + size))
    span = range(start, start + size)
    near = _near_added(start, quote, added)
    if any(n in span for n in added):
        assert near  # quoting an added line is always about the change
    distance = min((min(abs(n - line) for line in span) for n in added), default=None)
    assert near == (distance is not None and distance <= NEAR_ADDED_LINES)
