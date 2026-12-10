"""Small HTTP API over the tracker, with agent runs handed to the Celery worker.

  flask --app jobhunt.api run --port 8000           # development (macOS AirPlay already uses 5000)
  gunicorn -b 127.0.0.1:8000 "jobhunt.api:create_app()"

This serves your resume and personal data. Keep it on localhost. If you expose it anywhere, set JOBHUNT_API_KEY
and send it as the X-API-Key header.

  GET   /health
  GET   /jobs?status=applied
  GET   /jobs/<id>
  PATCH /jobs/<id>                       {"status", "reason", "applied_date", "notes"}
  GET   /jobs/<id>/documents/<resume|letter>
  GET   /followups
  POST  /tasks/search                    {"query", "location"?, "notes"?}
  POST  /tasks/research                  {"company", "job_id"?}
  POST  /tasks/tailor                    {"job_id"}
  GET   /tasks/<task_id>
"""

from __future__ import annotations

import hmac
import os
from datetime import date
from typing import Any

from celery.result import AsyncResult
from flask import Flask, abort, jsonify, request, send_file, url_for
from werkzeug.exceptions import HTTPException

from . import followups, learning, storage
from .config import ensure_dirs

DOC_FIELDS = {"resume": "resume_path", "letter": "letter_path"}
EDITABLE = ("status", "reason", "applied_date", "notes")


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(API_KEY=os.environ.get("JOBHUNT_API_KEY") or None)
    if test_config:
        app.config.update(test_config)
    ensure_dirs()

    @app.before_request
    def require_api_key():
        key = app.config.get("API_KEY")
        if key and request.endpoint != "health":
            given = request.headers.get("X-API-Key", "")
            if not hmac.compare_digest(given.encode(), key.encode()):
                abort(401, "missing or wrong X-API-Key")

    @app.errorhandler(HTTPException)
    def json_errors(e: HTTPException):
        return jsonify(error=e.name, detail=e.description), e.code

    # ---------------- jobs ----------------

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/jobs")
    def list_jobs():
        status = request.args.get("status")
        if status and status not in storage.JOB_STATUSES:
            abort(400, f"status must be one of {storage.JOB_STATUSES}")
        jobs = [j for j in storage.load_jobs() if not status or j.get("status") == status]
        return {"count": len(jobs), "jobs": jobs}

    @app.get("/jobs/<job_id>")
    def get_job(job_id: str):
        return _job_or_404(job_id)

    @app.patch("/jobs/<job_id>")
    def update_job(job_id: str):
        job = _job_or_404(job_id)
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not any(k in body for k in EDITABLE):
            abort(400, f"send a JSON object with any of {list(EDITABLE)}")
        status = body.get("status")
        if status is not None and status not in storage.JOB_STATUSES:
            abort(400, f"status must be one of {storage.JOB_STATUSES}")
        applied = body.get("applied_date")
        if applied is not None:
            try:
                date.fromisoformat(applied)
            except (TypeError, ValueError):
                abort(400, "applied_date must be YYYY-MM-DD")
        reason = (body.get("reason") or "").strip() or None

        updated = storage.update_job(
            job_id, status=status, decision_reason=reason, applied_date=applied, notes=body.get("notes")
        )
        if status and status != job.get("status") and status in storage.DECISION_FOR_STATUS:
            learning.record_decision(
                storage.DECISION_FOR_STATUS[status], reason or "no reason given", updated, source="api"
            )
        elif reason:
            learning.record_decision("feedback", reason, updated, source="api")
        return updated

    @app.get("/jobs/<job_id>/documents/<kind>")
    def download_document(job_id: str, kind: str):
        if kind not in DOC_FIELDS:
            abort(404, f"kind must be one of {list(DOC_FIELDS)}")
        job = _job_or_404(job_id)
        path = storage.resolve_data_path(job.get(DOC_FIELDS[kind]))
        if not path or not path.is_file():
            abort(404, f"no {kind} document for job {job_id} yet")
        return send_file(path, as_attachment=True, download_name=path.name)

    @app.get("/followups")
    def list_followups():
        return {"open_questions": followups.open_questions(), "open_issues": followups.open_issues()}

    # ---------------- background agent tasks ----------------

    @app.post("/tasks/<kind>")
    def start_task(kind: str):
        from .worker import TASKS  # imported here so the read-only routes work without Celery configured

        if kind not in TASKS:
            abort(404, f"task kind must be one of {sorted(TASKS)}")
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            abort(400, "send a JSON object")
        if kind == "search":
            kwargs = {"query": _required(body, "query"), "location": body.get("location"), "notes": body.get("notes")}
        elif kind == "research":
            job_id = body.get("job_id")
            if job_id:
                _job_or_404(job_id)
            kwargs = {"company": _required(body, "company"), "job_id": job_id}
        else:
            kwargs = {"job_id": _job_or_404(_required(body, "job_id"))["id"]}
        result = TASKS[kind].delay(**kwargs)
        status_url = url_for("task_status", task_id=result.id)
        return {"task_id": result.id, "kind": kind, "status_url": status_url}, 202, {"Location": status_url}

    @app.get("/tasks/<task_id>")
    def task_status(task_id: str):
        from .worker import celery_app

        res = AsyncResult(task_id, app=celery_app)
        # Celery reports unknown ids as PENDING too; it can't tell "queued" from "never existed".
        out: dict[str, Any] = {"task_id": task_id, "state": res.state}
        if res.state == "SUCCESS":
            out["result"] = res.result
        elif res.state == "FAILURE":
            out["error"] = f"{type(res.result).__name__}: {res.result}"
        return out

    return app


def _job_or_404(job_id: str) -> dict[str, Any]:
    job = storage.get_job(job_id)
    if not job:
        abort(404, f"no saved job with id {job_id}")
    return job


def _required(body: dict[str, Any], field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value.strip():
        abort(400, f"'{field}' is required")
    return value.strip()
