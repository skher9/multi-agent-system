"""Property test: the reader's JSON comes back however the model wraps it (F-92)."""

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agents.ticket_reader import TicketSpec, _strip_fences
from tests.test_ticket_reader import BLOCKED, READY

PROSE = st.sampled_from(["", "Here is the spec:", "Sure!\n", "Done."])
FENCE = st.sampled_from(["", "```", "```json", "```JSON"])
NEWLINE = st.sampled_from(["", "\n"])


def wrapped(spec: dict[str, object], before: str, fence: str, nl: str, after: str) -> str:
    body = json.dumps(spec)
    close = "```" if fence else ""
    return f"{before}{nl}{fence}{nl}{body}{nl}{close}{nl}{after}"


@given(st.sampled_from([READY, BLOCKED]), FENCE)
def test_fenced_json_on_its_own_lines_is_read(spec: dict[str, object], fence: str) -> None:
    assert TicketSpec.model_validate_json(_strip_fences(wrapped(spec, "", fence, "\n", ""))) == (
        TicketSpec.model_validate(spec)
    )


@pytest.mark.xfail(strict=True, reason="P2-17 (F-92): prose around the JSON breaks the reader")
@given(st.sampled_from([READY, BLOCKED]), PROSE, FENCE, NEWLINE, PROSE)
def test_strip_fences_extracts_json(
    spec: dict[str, object], before: str, fence: str, nl: str, after: str
) -> None:
    text = _strip_fences(wrapped(spec, before, fence, nl, after))
    assert TicketSpec.model_validate_json(text) == TicketSpec.model_validate(spec)
