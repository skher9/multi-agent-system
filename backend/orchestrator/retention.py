"""Old runs' checkpoints are deleted: a run's saved state is only needed to resume it.

Checkpoints are the biggest thing in the database (every node's full state, for every
run), and Neon's free plan has 1 GB. A thread (one run's checkpoints) untouched for
RETENTION_DAYS is finished or abandoned: its timeline (run_events) and outcome stay.
Runs daily from the worker (workers/heartbeat.py). Recordings in R2 expire on their own
(a bucket lifecycle rule on recordings/, 90 days); the sample replay's videos are kept
under kept/, which never expires.
"""

import logging

from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30

# A checkpoint's own timestamp: LangGraph's tables have no column for it
STALE_THREADS = text(
    "SELECT thread_id FROM checkpoints GROUP BY thread_id "
    "HAVING max((checkpoint->>'ts')::timestamptz) < now() - make_interval(days => :days)"
)


def delete_stale_checkpoints(
    factory: sessionmaker[Session], saver: PostgresSaver, days: int = RETENTION_DAYS
) -> int:
    """Delete every thread whose newest checkpoint is older than `days`; how many."""
    with factory() as session:
        threads = list(session.scalars(STALE_THREADS, {"days": days}))
    for thread_id in threads:
        saver.delete_thread(thread_id)
    logger.info("deleted the checkpoints of %d threads older than %d days", len(threads), days)
    return len(threads)
