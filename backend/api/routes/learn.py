"""Learn from a merged agent PR: people's review comments become rules the agents follow
on later tickets. The work happens in a worker.

The job's result is the new rules, or "not_merged" if the PR isn't merged yet.
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from api.auth import CurrentUser, is_owner
from api.ratelimit import rate_limit
from api.routes.jobs import JobStarted
from workers.celery_app import celery_app

# Learned rules steer every later run on the demo repo, so only its owner may add them
router = APIRouter(prefix="/learn", tags=["learn"])


class LearnRequest(BaseModel):
    pr: int = Field(ge=1, description="Pull request number in the agent's repo")


@router.post(
    "", status_code=status.HTTP_202_ACCEPTED, dependencies=[rate_limit("learn", 10, 60 * 60)]
)
def learn(body: LearnRequest, user: CurrentUser) -> JobStarted:
    if not is_owner(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the owner can teach the agents")
    job = celery_app.send_task("learn_from_pr", args=[body.pr])
    return JobStarted(job_id=job.id)
