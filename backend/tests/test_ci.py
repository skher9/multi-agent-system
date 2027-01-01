"""CI must run the database tests, not skip them (F-12).

Credits, ownership, run records, resuming and the budget SQL are tested only against a
real Postgres. Locally they skip without DATABASE_URL_TEST; in CI a skip would hide a
broken query behind a green run, so CI without the test database fails here.
"""

import os

from tests.conftest import TEST_DB_URL


def test_db_tests_do_not_skip_in_ci() -> None:
    if os.environ.get("CI") == "true":
        assert TEST_DB_URL is not None, "CI has no DATABASE_URL_TEST: every DB test skipped"
