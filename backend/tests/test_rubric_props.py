"""Property tests for find_quote: where a reviewer's quoted code starts in a file."""

from hypothesis import assume, given
from hypothesis import strategies as st

from agents.rubric import MIN_QUOTE_CHARS, find_quote

LINE = st.text(alphabet=st.sampled_from("abcdefgh (){};=\t "), min_size=0, max_size=20)


def squeeze(text: str) -> str:
    return " ".join(text.split())


@given(st.lists(LINE, min_size=1, max_size=30), st.data())
def test_find_quote_line_is_correct(lines: list[str], data: st.DataObject) -> None:
    start = data.draw(st.integers(0, len(lines) - 1))
    size = data.draw(st.integers(1, min(3, len(lines) - start)))
    quote = "\n".join(lines[start : start + size])
    assume(len(squeeze(quote)) >= MIN_QUOTE_CHARS)
    found = find_quote("\n".join(lines), quote)
    # The quote's first line with text (blank lines before it don't count), or an
    # earlier identical passage
    first = start + next(i for i, line in enumerate(lines[start:]) if line.strip())
    assert 1 <= found <= first + 1
    text_from = squeeze("\n".join(lines[found - 1 :]))
    assert squeeze(quote) in text_from


@given(st.lists(LINE, max_size=20))
def test_a_quote_that_is_not_there_is_zero(lines: list[str]) -> None:
    assert find_quote("\n".join(lines), "zzzz zzzz zzzz") == 0
