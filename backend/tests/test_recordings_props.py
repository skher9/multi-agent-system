"""Property test: QA's Playwright report comes from the sandbox, so any JSON in it must
read as tests or as "no report", never crash the run (F-07)."""

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agents.recordings import REPORT, read_report

JSON = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=5)),
    lambda children: st.one_of(
        st.lists(children, max_size=3),
        st.dictionaries(
            st.sampled_from(["suites", "specs", "tests", "results", "title", "status"]),
            children,
            max_size=3,
        ),
    ),
    max_leaves=12,
)


@pytest.mark.xfail(strict=True, reason="P1-5 (F-07): a malformed report raises")
@given(JSON)
def test_read_report_never_raises_on_arbitrary_json(
    tmp_path_factory: pytest.TempPathFactory, report: Any
) -> None:
    folder: Path = tmp_path_factory.mktemp("rec")
    (folder / REPORT).write_text(json.dumps(report))
    found = read_report(folder)
    assert found is None or isinstance(found, list)
