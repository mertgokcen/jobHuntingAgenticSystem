"""Web interface: server-rendered HTML pages over the same data and tasks as the JSON API.

  GET  /                        jobs, filterable by status
  GET  /ui/jobs/<id>            one job: details, documents, edit form, agent buttons
  POST /ui/jobs/<id>            save the edit form
  GET  /ui/run                  forms to start a job search or company research
  POST /ui/tasks/<kind>         start an agent task (search | research | tailor)
  GET  /ui/tasks                tasks started from these pages
  GET  /ui/tasks/<task_id>      one task; refreshes itself until it finishes
  GET  /ui/followups            open questions and issues the agents left for you

Authentication, rate limits and security headers come from api.create_app. Form posts get a CSRF check there
(the browser must report that the form came from this site). The pages use no JavaScript; the Content-Security-
Policy allows only this site's stylesheet.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from flask import Blueprint, Flask, abort, current_app, g, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from . import config, followups, storage
from .locking import locked

TASK_LABELS = {"search": "Job search", "research": "Company research", "tailor": "Tailored resume and letter"}
RECENT_TASKS = 50
FINISHED = {"SUCCESS", "FAILURE", "REVOKED"}


def register(app: Flask, task_limit) -> None:
    """Add the pages to the app. A new Blueprint per app, so tests can build several apps."""
    from . import api  # the shared helpers live in api; imported here to avoid a circular import

    ui = Blueprint("ui", __name__)
    app.jinja_env.filters["safe_href"] = safe_href
    app.jinja_env.filters["day"] = _day

    @app.context_processor  # app-wide: the error page uses the layout too
    def common():
        return {
            "user": getattr(g, "user", None),
            "sign_out": current_app.config["AUTH_MODE"] == "proxy",
            "task_labels": TASK_LABELS,
        }

    @ui.get("/")
    def jobs():
        status = request.args.get("status") or None
        if status and status not in storage.JOB_STATUSES:
            abort(400, f"status must be one of {storage.JOB_STATUSES}")
        all_jobs = storage.load_jobs()
        counts = Counter(j.get("status") for j in all_jobs)
        shown = [j for j in all_jobs if not status or j.get("status") == status]
        shown.sort(key=lambda j: j.get("saved_at") or "", reverse=True)
        return render_template(
            "jobs.html",
            jobs=shown,
            status=status,
            statuses=storage.JOB_STATUSES,
            counts=counts,
            total=len(all_jobs),
            open_followups=len(followups.open_questions()) + len(followups.open_issues()),
        )

    @ui.get("/ui/jobs/<job_id>")
    def job(job_id: str):
        job = api._job_or_404(job_id)
        docs = {
            kind: bool((p := storage.resolve_data_path(job.get(field))) and p.is_file())
            for kind, field in api.DOC_FIELDS.items()
        }
        return render_template("job.html", job=job, docs=docs, statuses=storage.JOB_STATUSES, max_len=api.MAX_LEN)

    @ui.post("/ui/jobs/<job_id>")
    def save_job(job_id: str):
        job = api._job_or_404(job_id)
        form = request.form
        api.apply_job_update(job, form, source="web")
        if not form.get("notes", "").strip() and job.get("notes"):
            storage.update_job(job_id, notes="")  # an emptied notes box clears the notes
        return redirect(url_for("ui.job", job_id=job_id, saved=1), 303)

    @ui.get("/ui/run")
    def run():
        return render_template("run.html", max_len=api.MAX_LEN)

    @ui.post("/ui/tasks/<kind>")
    @task_limit
    def start_task(kind: str):
        task_id = api.enqueue_task(kind, request.form)
        job_id = request.form.get("job_id") or None
        job = storage.get_job(job_id) if job_id else None
        if kind == "search":
            detail = " in ".join(x for x in (request.form.get("query"), request.form.get("location")) if x)
        elif kind == "research":
            detail = request.form.get("company", "")
        else:
            detail = f"{job.get('company', '')}: {job.get('job_function') or job.get('title', '')}" if job else ""
        record_task(
            {
                "id": task_id,
                "kind": kind,
                "detail": detail.strip()[:200],
                "job_id": job["id"] if job else None,
                "user": g.user,
                "started": datetime.now(UTC).isoformat(timespec="seconds"),
            }
        )
        return redirect(url_for("ui.task", task_id=task_id), 303)

    @ui.get("/ui/tasks")
    def tasks():
        rows = recent_tasks()
        for row in rows:
            row["state"] = api.task_state(row["id"])["state"]
        return render_template("tasks.html", tasks=rows)

    @ui.get("/ui/tasks/<task_id>")
    def task(task_id: str):
        state = api.task_state(task_id)
        info = next((t for t in recent_tasks() if t["id"] == task_id), {})
        return render_template("task.html", task=state, info=info, finished=state["state"] in FINISHED)

    @ui.get("/ui/followups")
    def followups_page():
        return render_template("followups.html", questions=followups.open_questions(), issues=followups.open_issues())

    app.register_blueprint(ui)


def error_page(e: HTTPException):
    return render_template("error.html", error=e), e.code


# ---------------- tasks started from the web pages ----------------
# Celery can't list tasks, so the pages keep their own short list (id, kind and a label; no results).


def _tasks_file():
    return config.DATA_DIR / "web_tasks.json"


def recent_tasks() -> list[dict[str, Any]]:
    path = _tasks_file()
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return rows if isinstance(rows, list) else []


@locked
def record_task(entry: dict[str, Any]) -> None:
    rows = [entry, *recent_tasks()][:RECENT_TASKS]
    _tasks_file().write_text(json.dumps(rows, indent=2), encoding="utf-8")


# ---------------- template filters ----------------


def safe_href(url: Any) -> str | None:
    """Only http(s) links from job data become clickable; a javascript: URL saved by an agent stays plain text."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    return url.strip() if parts.scheme in ("http", "https") and parts.netloc else None


def _day(value: Any) -> str:
    return str(value or "")[:10]
