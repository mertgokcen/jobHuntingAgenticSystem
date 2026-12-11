"""Small HTTP API over the tracker, with agent runs handed to the Celery worker, plus the web interface
(jobhunt/web.py: HTML pages at / and /ui/...).

  JOBHUNT_AUTH=none flask --app jobhunt.api run --port 8000      # local development only
  docker compose up                                              # behind oauth2-proxy with GitHub login

Secure by default: the app refuses to start without an authentication mode.

  JOBHUNT_AUTH=proxy    Behind oauth2-proxy (docker-compose.yml). The proxy does the GitHub login; the app trusts
                        X-Forwarded-User only because it is reachable from the proxy alone (internal network),
                        and checks it against JOBHUNT_ALLOWED_USERS again.
  JOBHUNT_AUTH=api_key  Every route except /health needs the X-API-Key header (key from the jobhunt_api_key
                        secret file or JOBHUNT_API_KEY). Picked automatically when a key is set.
  JOBHUNT_AUTH=none     No authentication. Local development only; a warning is logged.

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
import logging
import os
import re
from datetime import date
from typing import Any
from urllib.parse import urlsplit

from celery.result import AsyncResult
from flask import Flask, abort, g, jsonify, request, send_file, url_for
from flask_limiter import Limiter
from werkzeug.exceptions import HTTPException

from . import followups, learning, storage, web
from .config import ensure_dirs
from .security import redis_url, secret

DOC_FIELDS = {"resume": "resume_path", "letter": "letter_path"}
EDITABLE = ("status", "reason", "applied_date", "notes")
AUTH_MODES = ("proxy", "api_key", "none")
MUTATING = ("POST", "PATCH", "PUT", "DELETE")

# Input limits. Text sent here ends up in agent prompts and files, so it is capped (and capping also shrinks
# what a prompt-injection payload can carry).
MAX_BODY_BYTES = 64 * 1024
MAX_LEN = {"query": 200, "location": 100, "company": 200, "notes": 2000, "reason": 2000}
JOB_ID_RE = re.compile(r"[0-9a-f]{8}")
TASK_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}
# The web pages need their own stylesheet and forms that post back to this site; still no scripts at all.
UI_CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)

audit = logging.getLogger("jobhunt.audit")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _log_safe(value: object, limit: int = 200) -> str:
    """Make a client-controlled value safe for one log line: no line breaks or control characters, capped length.

    Without this, a path like /jobs%0a2026-01-01 jobhunt.audit user=admin ... would forge an audit entry.
    """
    text = str(value).replace("\r", "\\r").replace("\n", "\\n")
    return _CONTROL_CHARS.sub("?", text)[:limit]


def _settings() -> dict[str, Any]:
    """Defaults from the environment and secret files; create_app(test_config) can override any of them."""
    return {
        "AUTH_MODE": os.environ.get("JOBHUNT_AUTH", "").strip().lower() or None,
        "API_KEY": secret("JOBHUNT_API_KEY"),
        "ALLOWED_USERS": os.environ.get("JOBHUNT_ALLOWED_USERS", ""),
        # Shared across gunicorn workers when Redis is configured; per-process memory otherwise.
        "RATELIMIT_STORAGE_URI": redis_url() if os.environ.get("REDIS_URL") else "memory://",
        "DEFAULT_RATE_LIMIT": os.environ.get("JOBHUNT_RATE_LIMIT", "300 per minute"),
        # Agent runs cost money: cap how many can be started.
        "TASK_RATE_LIMIT": os.environ.get("JOBHUNT_TASK_RATE_LIMIT", "20 per hour"),
        "MAX_CONTENT_LENGTH": MAX_BODY_BYTES,
    }


def _resolve_auth(cfg: dict[str, Any]) -> tuple[str, set[str]]:
    """Pick the auth mode and fail closed on anything incomplete."""
    mode = cfg.get("AUTH_MODE") or ("api_key" if cfg.get("API_KEY") else None)
    if mode is None:
        raise RuntimeError(
            "No API authentication configured. Use JOBHUNT_AUTH=proxy behind oauth2-proxy (docker compose), "
            "set an API key (jobhunt_api_key secret or JOBHUNT_API_KEY), or JOBHUNT_AUTH=none for local development."
        )
    if mode not in AUTH_MODES:
        raise RuntimeError(f"JOBHUNT_AUTH must be one of {AUTH_MODES}, got {mode!r}")
    allowed = {u.strip().lower() for u in str(cfg.get("ALLOWED_USERS") or "").split(",") if u.strip()}
    if mode == "proxy" and not allowed:
        raise RuntimeError("JOBHUNT_AUTH=proxy needs JOBHUNT_ALLOWED_USERS (GitHub usernames or emails)")
    if mode == "api_key" and not cfg.get("API_KEY"):
        raise RuntimeError("JOBHUNT_AUTH=api_key needs a key (jobhunt_api_key secret or JOBHUNT_API_KEY)")
    return mode, allowed


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(_settings())
    if test_config:
        app.config.update(test_config)
    mode, allowed_users = _resolve_auth(app.config)
    app.config["AUTH_MODE"] = mode
    if not audit.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
        audit.addHandler(handler)
        audit.setLevel(logging.INFO)
    if mode == "none":
        app.logger.warning("JOBHUNT_AUTH=none: the API has no authentication. Use this for local development only.")
    ensure_dirs()

    # ---------------- authentication (runs before the rate limiter, so limits are per user) ----------------

    @app.before_request
    def authenticate():
        g.user = None
        if request.endpoint == "health":
            return
        if mode == "proxy":
            user = (request.headers.get("X-Forwarded-User") or "").strip()
            email = (request.headers.get("X-Forwarded-Email") or "").strip()
            if not user and not email:
                abort(401, "not signed in")
            if not {user.lower(), email.lower()} & allowed_users:
                audit.warning(
                    "denied user=%s email=%s path=%s", _log_safe(user), _log_safe(email), _log_safe(request.path)
                )
                abort(403, "this account is not allowed")
            g.user = user or email
        elif mode == "api_key":
            given = request.headers.get("X-API-Key", "")
            if not hmac.compare_digest(given.encode(), app.config["API_KEY"].encode()):
                audit.warning(
                    "denied bad-api-key ip=%s path=%s", _log_safe(request.remote_addr), _log_safe(request.path)
                )
                abort(401, "missing or wrong X-API-Key")
            g.user = "api-key"
        else:
            g.user = "anonymous"
        if request.method in MUTATING:
            if request.blueprint == "ui":
                # The web forms are plain HTML forms, so they get a CSRF check: the browser must say the request
                # came from a page on this site.
                if not _same_origin():
                    audit.warning("blocked cross-site form user=%s path=%s", _log_safe(g.user), _log_safe(request.path))
                    abort(403, "cross-site form submission blocked")
            elif not request.is_json:
                # JSON API: an HTML form on another site can't send JSON without a CORS preflight (CSRF).
                abort(415, "send Content-Type: application/json")

    limiter = Limiter(
        key_func=lambda: f"user:{g.user}" if getattr(g, "user", None) else f"ip:{request.remote_addr}",
        app=app,
        default_limits=[lambda: app.config["DEFAULT_RATE_LIMIT"]],
        storage_uri=app.config["RATELIMIT_STORAGE_URI"],
        key_prefix="jobhunt-ratelimit",
        headers_enabled=True,
    )

    @app.after_request
    def harden_response(response):
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.blueprint == "ui" or request.endpoint == "static":
            response.headers["Content-Security-Policy"] = UI_CSP
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.endpoint != "health":
            audit.info(
                "user=%s %s %s -> %s",
                _log_safe(getattr(g, "user", None)),
                _log_safe(request.method),
                _log_safe(request.path),
                response.status_code,
            )
        return response

    @app.errorhandler(HTTPException)
    def json_errors(e: HTTPException):
        # Unhandled exceptions arrive here as a generic 500: no stack traces or internals in the response.
        if _wants_html():
            return web.error_page(e)
        return jsonify(error=e.name, detail=e.description), e.code

    # ---------------- jobs ----------------

    @app.get("/health")
    @limiter.exempt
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
        body = _json_object()
        if not any(k in body for k in EDITABLE):
            abort(400, f"send any of {list(EDITABLE)}")
        return apply_job_update(_job_or_404(job_id), body, source="api")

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

    # Agent runs cost money. The limit is shared with the web form that starts tasks, so the two together
    # can't start more than TASK_RATE_LIMIT.
    task_limit = limiter.shared_limit(lambda: app.config["TASK_RATE_LIMIT"], scope="agent-tasks")

    @app.post("/tasks/<kind>")
    @task_limit
    def start_task(kind: str):
        task_id = enqueue_task(kind, _json_object())
        status_url = url_for("task_status", task_id=task_id)
        return {"task_id": task_id, "kind": kind, "status_url": status_url}, 202, {"Location": status_url}

    @app.get("/tasks/<task_id>")
    def task_status(task_id: str):
        return task_state(task_id)

    web.register(app, task_limit)
    return app


# ---------------- shared by the JSON routes and the web pages ----------------


def apply_job_update(job: dict[str, Any], body: Any, source: str) -> dict[str, Any]:
    """Validate and save edits to a job; status changes and reasons also feed the learning log."""
    status = body.get("status") or None
    if status is not None and status not in storage.JOB_STATUSES:
        abort(400, f"status must be one of {storage.JOB_STATUSES}")
    applied = body.get("applied_date") or None
    if applied is not None:
        try:
            date.fromisoformat(applied)
        except (TypeError, ValueError):
            abort(400, "applied_date must be YYYY-MM-DD")
    reason = _text(body, "reason")
    notes = _text(body, "notes")

    updated = storage.update_job(job["id"], status=status, decision_reason=reason, applied_date=applied, notes=notes)
    if status and status != job.get("status") and status in storage.DECISION_FOR_STATUS:
        learning.record_decision(
            storage.DECISION_FOR_STATUS[status], reason or "no reason given", updated, source=source
        )
    elif reason:
        learning.record_decision("feedback", reason, updated, source=source)
    return updated


def enqueue_task(kind: str, body: Any) -> str:
    """Validate the input for an agent task, hand it to the worker and return the task id."""
    from .worker import TASKS  # imported here so the read-only routes work without Celery configured

    if kind not in TASKS:
        abort(404, f"task kind must be one of {sorted(TASKS)}")
    if kind == "search":
        kwargs = {
            "query": _text(body, "query", required=True),
            "location": _text(body, "location"),
            "notes": _text(body, "notes"),
        }
    elif kind == "research":
        job_id = body.get("job_id") or None
        if job_id:
            _job_or_404(job_id)
        kwargs = {"company": _text(body, "company", required=True), "job_id": job_id}
    else:
        job_id = body.get("job_id")
        if not job_id:
            abort(400, "'job_id' is required")
        kwargs = {"job_id": _job_or_404(job_id)["id"]}
    return TASKS[kind].delay(**kwargs).id


def task_state(task_id: str) -> dict[str, Any]:
    if not TASK_ID_RE.fullmatch(task_id):
        abort(404, "unknown task id")
    from .worker import celery_app

    res = AsyncResult(task_id, app=celery_app)
    # Celery reports unknown ids as PENDING too; it can't tell "queued" from "never existed".
    out: dict[str, Any] = {"task_id": task_id, "state": res.state}
    if res.state == "SUCCESS":
        out["result"] = res.result
    elif res.state == "FAILURE":
        out["error"] = f"{type(res.result).__name__}: {str(res.result)[:300]}"
    return out


def _same_origin() -> bool:
    """CSRF check for form posts (OWASP: verify origin with standard headers).

    Browsers set Sec-Fetch-Site and Origin themselves and pages can't forge them. Requests with neither header
    (not a browser form) are refused, so this fails closed.
    """
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        return site == "same-origin"
    origin = request.headers.get("Origin")
    if origin and origin != "null":
        return urlsplit(origin).netloc == request.host
    return False


def _wants_html() -> bool:
    if request.blueprint == "ui":
        return True
    if request.endpoint is None:  # unknown URL: answer a browser with a page, anything else with JSON
        return request.accept_mimetypes.best_match(["application/json", "text/html"]) == "text/html"
    return False


def _job_or_404(job_id: Any) -> dict[str, Any]:
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        abort(404, "job ids are 8 lowercase hex characters")
    job = storage.get_job(job_id)
    if not job:
        abort(404, f"no saved job with id {job_id}")
    return job


def _json_object() -> dict[str, Any]:
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, "send a JSON object")
    return body


def _text(body: dict[str, Any], field: str, required: bool = False) -> str | None:
    value = body.get(field)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            abort(400, f"'{field}' is required")
        return None
    if not isinstance(value, str):
        abort(400, f"'{field}' must be a string")
    value = value.strip()
    if len(value) > MAX_LEN[field]:
        abort(400, f"'{field}' is longer than {MAX_LEN[field]} characters")
    return value
