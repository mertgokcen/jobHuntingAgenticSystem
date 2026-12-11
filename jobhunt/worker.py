"""Celery app and tasks: long agent runs happen here, not in the API request.

  celery -A jobhunt.worker worker --loglevel=info --concurrency=2

Choices worth knowing:
- No automatic retries. A failed agent run has already spent money; resubmit it yourself if you want another go.
  (The HTTP fetches inside the agents already report failures to the agent, which works around them.)
- Tasks are acknowledged when they start (Celery's default), not when they finish. If a worker dies mid-run the
  task is lost instead of silently re-run and billed twice.
- Hard time limit per task. With Redis as broker it must stay below the visibility timeout, or Redis would hand
  the still-running task to a second worker.
"""

from __future__ import annotations

import asyncio
import os

from celery import Celery, Task

from . import runner
from .config import ensure_dirs
from .security import redis_url

REDIS_URL = redis_url()  # includes the password from the redis_password secret, if set
TIME_LIMIT = int(os.environ.get("JOBHUNT_TASK_TIME_LIMIT", "1800"))  # seconds

celery_app = Celery("jobhunt", broker=REDIS_URL, backend=REDIS_URL)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,  # GET /tasks/<id> shows STARTED, not just PENDING
    task_time_limit=TIME_LIMIT,
    task_soft_time_limit=TIME_LIMIT - 60,
    worker_prefetch_multiplier=1,  # long tasks: don't let one worker hoard queued work
    result_expires=7 * 24 * 3600,
    broker_transport_options={"visibility_timeout": TIME_LIMIT + 600},
    broker_connection_retry_on_startup=True,
)

ensure_dirs()


def _label(task: Task) -> str:
    return f"task_{(task.request.id or 'local')[:8]}"


@celery_app.task(bind=True, name="jobhunt.search_jobs")
def search_jobs(self: Task, query: str, location: str | None = None, notes: str | None = None) -> dict:
    return asyncio.run(runner.search_jobs(query, location, notes, log_label=_label(self)))


@celery_app.task(bind=True, name="jobhunt.research_company")
def research_company(self: Task, company: str, job_id: str | None = None) -> dict:
    return asyncio.run(runner.research_company(company, job_id, log_label=_label(self)))


@celery_app.task(bind=True, name="jobhunt.prepare_application")
def prepare_application(self: Task, job_id: str) -> dict:
    return asyncio.run(runner.prepare_application(job_id, log_label=_label(self)))


TASKS = {
    "search": search_jobs,
    "research": research_company,
    "tailor": prepare_application,
}
