"""Local persistence: saved jobs (JSON + Excel tracker), candidate profile, resumes, generated docs."""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from . import tracker
from .config import JOBS_FILE, OUTPUT_DIR, PROFILE_FILE, RESUME_DIR, TAILORED_DIR, TRACKER_FILE
from .locking import locked

JOB_STATUSES = tracker.STATUSES
RESUME_SUFFIXES = (".docx", ".pdf", ".md", ".txt")


# ---------- jobs ----------


def _read_json() -> list[dict[str, Any]]:
    return json.loads(JOBS_FILE.read_text(encoding="utf-8")) if JOBS_FILE.exists() else []


@locked
def load_jobs() -> list[dict[str, Any]]:
    jobs = _read_json()
    # Pull in edits made in Excel since our last write.
    if TRACKER_FILE.exists() and (not JOBS_FILE.exists() or TRACKER_FILE.stat().st_mtime > JOBS_FILE.stat().st_mtime):
        before = {j["id"]: (j.get("status"), j.get("decision_reason")) for j in jobs}
        try:
            jobs, changed = tracker.import_edits(jobs)
        except Exception as e:  # noqa: BLE001 - a half-saved/corrupt workbook must not break the app
            print(f"warning: could not read {TRACKER_FILE.name}: {e}", file=sys.stderr)
            changed = False
        if changed:
            _log_excel_decisions(before, jobs)
            _write_jobs(jobs)
        elif JOBS_FILE.exists():
            os.utime(JOBS_FILE)  # mark the workbook as already synced
    return jobs


# Learning-log decision implied by a status change (Excel edits, API PATCH).
DECISION_FOR_STATUS = {
    "applied": "applied",
    "archived": "skipped",
    "rejected": "rejected",
    "interviewing": "interview",
    "offer": "offer",
}


def _log_excel_decisions(before: dict[str, tuple], jobs: list[dict[str, Any]]) -> None:
    """Turn status/reason edits made in Excel into learning-log entries."""
    from . import learning

    for j in jobs:
        old_status, old_reason = before.get(j["id"], (None, None))
        reason, status = j.get("decision_reason"), j.get("status")
        if (
            reason
            and reason != old_reason
            or (status != old_status and status in DECISION_FOR_STATUS and j["id"] in before)
        ):
            decision = DECISION_FOR_STATUS.get(status, "feedback")
            learning.record_decision(decision, reason or "no reason given", j, source="excel")


def _write_jobs(jobs: list[dict[str, Any]]) -> None:
    # Excel first, then JSON, so the JSON is newer unless the user edits the workbook afterwards.
    try:
        tracker.export(jobs)
    except Exception as e:  # noqa: BLE001
        print(f"warning: could not update {TRACKER_FILE.name}: {e}", file=sys.stderr)
    JOBS_FILE.write_text(json.dumps(jobs, indent=2, ensure_ascii=False), encoding="utf-8")


@locked
def save_job(job: dict[str, Any]) -> dict[str, Any]:
    jobs = load_jobs()
    url = (job.get("url") or "").strip()
    if url:
        for existing in jobs:
            if existing.get("url") == url:
                return existing  # already saved, don't duplicate
    record = {
        "id": uuid.uuid4().hex[:8],
        "status": "found",
        "saved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **{k: v for k, v in job.items() if v not in (None, "")},
    }
    jobs.append(record)
    _write_jobs(jobs)
    return record


def get_job(job_id: str) -> dict[str, Any] | None:
    return next((j for j in load_jobs() if j["id"] == job_id), None)


@locked
def update_job(job_id: str, **fields: Any) -> dict[str, Any] | None:
    jobs = load_jobs()
    for j in jobs:
        if j["id"] == job_id:
            j.update({k: v for k, v in fields.items() if v is not None})
            if j.get("status") == "applied" and not j.get("applied_date"):
                j["applied_date"] = date.today().isoformat()
            j["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
            _write_jobs(jobs)
            return j
    return None


@locked
def add_job_document(job_id: str, path: str) -> dict[str, Any] | None:
    """Append a document path to a job in one locked step (no lost update when two agents save at once)."""
    job = get_job(job_id)
    if not job:
        return None
    return update_job(job_id, documents=[*job.get("documents", []), path])


@locked
def rebuild_tracker() -> Path:
    tracker.export(load_jobs())
    if JOBS_FILE.exists():
        os.utime(JOBS_FILE)
    return TRACKER_FILE


# ---------- candidate ----------


def list_base_resumes() -> list[Path]:
    if not RESUME_DIR.is_dir():
        return []
    return sorted(
        p
        for p in RESUME_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in RESUME_SUFFIXES and not p.name.startswith((".", "~$"))
    )


def resume_text(p: Path) -> str:
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(p).pages)
    if suffix == ".docx":
        import docx
        from docx.text.hyperlink import Hyperlink

        lines = []
        for par in docx.Document(p).paragraphs:
            parts = []
            for item in par.iter_inner_content():  # keep hyperlink targets as [text](url)
                if isinstance(item, Hyperlink) and item.url and item.text.strip():
                    parts.append(f"[{item.text}]({item.url})")
                else:
                    parts.append(item.text)
            lines.append("".join(parts))
        return "\n".join(lines)
    return p.read_text(encoding="utf-8")


def find_base_resume(name: str | None) -> Path | None:
    """Resolve a base resume by (partial) filename; default to a 'generic' variant, then the first docx."""
    files = list_base_resumes()
    if name:
        exact = [p for p in files if p.name == name]
        partial = [p for p in files if name.lower() in p.name.lower()]
        if exact or partial:
            return (exact or partial)[0]
    docx_files = [p for p in files if p.suffix.lower() == ".docx"]
    generic = [p for p in docx_files if "generic" in p.name.lower()]
    return (generic or docx_files or files or [None])[0]


def read_profile() -> str:
    return PROFILE_FILE.read_text(encoding="utf-8") if PROFILE_FILE.exists() else ""


# ---------- outputs ----------


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()[:60] or "doc"


def resolve_data_path(stored: str | None) -> Path | None:
    """Map a stored document path to this machine's data folder.

    Paths are saved as absolute paths, so a file written in the container (/app/data/...) has a different path on
    the host, and the other way round. Rebase anything under `resume/tailored/` onto the local TAILORED_DIR and
    refuse paths that end up outside it.
    """
    if not stored:
        return None
    p = Path(stored)
    marker = ("resume", "tailored")
    parts = p.parts
    for i in range(len(parts) - 1):
        if parts[i : i + 2] == marker:
            p = TAILORED_DIR.joinpath(*parts[i + 2 :])
            break
    p = p.resolve()
    return p if p.is_relative_to(TAILORED_DIR.resolve()) else None


def safe_name(s: str, max_len: int = 60) -> str:
    """Readable, filesystem-safe folder/file name: 'Backend / API Engineer' -> 'Backend_API_Engineer'."""
    s = s.replace("&", "and")
    s = re.sub(r"[^\w.\-]+", "_", s, flags=re.UNICODE).strip("._-")
    return re.sub(r"_+", "_", s)[:max_len] or "Unknown"


def tailored_dir(job: dict[str, Any]) -> Path:
    company = safe_name(job.get("company") or "Unknown_Company")
    function = safe_name(job.get("job_function") or job.get("title") or "Role")
    return TAILORED_DIR / company / function


def save_output(folder: str, name: str, content: str, ext: str = "md") -> Path:
    d = OUTPUT_DIR / _slug(folder)
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = d / f"{_slug(name)}-{stamp}.{ext}"
    path.write_text(content, encoding="utf-8")
    return path
