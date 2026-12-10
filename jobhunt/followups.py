"""Follow-up lists for the user, kept separate from the session logs:

- Open questions  (data/open_questions.md):  uncertainties the agents want the user to decide, e.g.
  "This role requires on-call shifts. Is that OK?"
- Issues to check (data/issues_to_check.md): errors the user may want to check manually, e.g.
  "ING careers page could not be opened: <url>"

JSON files are the source of truth; the Markdown files are regenerated on every change for reading.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import DATA_DIR
from .locking import locked

QUESTIONS_JSON = DATA_DIR / "open_questions.json"
QUESTIONS_MD = DATA_DIR / "open_questions.md"
ISSUES_JSON = DATA_DIR / "issues.json"
ISSUES_MD = DATA_DIR / "issues_to_check.md"

ISSUE_KINDS = [
    "site_unreachable",
    "blocked_or_login_wall",
    "posting_unavailable",
    "posting_not_archived",
    "search_failed",
    "data_missing",
    "other",
]


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _load(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _save(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")


def _job_label(r: dict[str, Any]) -> str:
    bits = [r.get("company"), r.get("job_function")]
    label = " · ".join(b for b in bits if b)
    if r.get("job_id"):
        label += f" (job {r['job_id']})"
    return label


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------


@locked
def add_question(
    question: str, context: str = "", agent: str = "", job: dict | None = None, assumption: str = ""
) -> dict[str, Any]:
    rows = _load(QUESTIONS_JSON)
    # Same open question about the same job -> don't duplicate.
    for r in rows:
        if (
            r["status"] == "open"
            and r["question"].strip().lower() == question.strip().lower()
            and r.get("job_id") == (job or {}).get("id")
        ):
            return r
    entry = {
        "id": f"Q{len(rows) + 1}",
        "status": "open",
        "created": _now(),
        "agent": agent,
        "question": question.strip(),
        "context": context.strip(),
        "assumption": assumption.strip(),
    }
    if job:
        entry.update(
            job_id=job.get("id"), company=job.get("company"), job_function=job.get("job_function") or job.get("title")
        )
    rows.append(entry)
    _save(QUESTIONS_JSON, rows)
    render_questions()
    return entry


@locked
def answer_question(qid: str, answer: str) -> dict[str, Any] | None:
    rows = _load(QUESTIONS_JSON)
    for r in rows:
        if r["id"].lower() == qid.lower():
            r.update(status="answered", answer=answer.strip(), answered=_now())
            _save(QUESTIONS_JSON, rows)
            render_questions()
            return r
    return None


def open_questions() -> list[dict[str, Any]]:
    return [r for r in _load(QUESTIONS_JSON) if r["status"] == "open"]


def render_questions() -> None:
    rows = _load(QUESTIONS_JSON)
    opened = [r for r in rows if r["status"] == "open"]
    done = [r for r in rows if r["status"] != "open"]
    out = [
        "# Open Questions",
        "_Things the agents were unsure about and want you to decide. Answer them in the chat, e.g. "
        '"Q3: yes, on-call is fine". Your answers also teach the coach your preferences._',
        "",
    ]
    out.append(f"## Open ({len(opened)})")
    if not opened:
        out.append("- Nothing open.")
    for r in opened:
        out.append(f"### {r['id']} · {r['question']}")
        if _job_label(r):
            out.append(f"- **Job:** {_job_label(r)}")
        if r.get("context"):
            out.append(f"- **Why it matters:** {r['context']}")
        if r.get("assumption"):
            out.append(f"- **Assumed for now:** {r['assumption']}")
        out.append(f"- _Asked by {r.get('agent') or 'agent'} on {r['created']}_")
        out.append("")
    if done:
        out.append(f"## Answered ({len(done)})")
        for r in reversed(done):
            job = f" ({_job_label(r)})" if _job_label(r) else ""
            out.append(f"- **{r['id']}** {r['question']}{job} → **{r.get('answer', '')}** _({r.get('answered', '')})_")
    QUESTIONS_MD.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Issues
# ---------------------------------------------------------------------------


def add_site_failure(kind: str, page_url: str, detail: str, agent: str, manual_check: str = "") -> dict[str, Any]:
    """One issue per website: repeated failures on the same site are merged, with the pages listed."""
    host = urlparse(page_url).netloc or page_url
    return add_issue(
        kind,
        f"Pages on {host} could not be opened ({detail})",
        url=f"https://{host}",
        manual_check=manual_check or f"Open {host} in your browser and check the listed pages yourself.",
        agent=agent,
        example_url=page_url,
    )


@locked
def add_issue(
    kind: str,
    description: str,
    url: str = "",
    company: str = "",
    manual_check: str = "",
    agent: str = "",
    job: dict | None = None,
    example_url: str = "",
) -> dict[str, Any]:
    rows = _load(ISSUES_JSON)
    key = (kind, url or "", (company or "").lower(), "" if url else description[:60].lower())
    for r in rows:
        if (
            r["kind"],
            r.get("url") or "",
            (r.get("company") or "").lower(),
            "" if r.get("url") else r["description"][:60].lower(),
        ) == key:
            r["occurrences"] = r.get("occurrences", 1) + 1
            r["last_seen"] = _now()
            if example_url and example_url not in r.setdefault("examples", []) and len(r["examples"]) < 15:
                r["examples"].append(example_url)
            if r["status"] == "done":
                r["status"] = "open"  # it happened again
            _save(ISSUES_JSON, rows)
            render_issues()
            return r
    entry = {
        "id": f"I{len(rows) + 1}",
        "status": "open",
        "created": _now(),
        "last_seen": _now(),
        "occurrences": 1,
        "kind": kind if kind in ISSUE_KINDS else "other",
        "description": description.strip(),
        "url": url,
        "company": company,
        "manual_check": manual_check.strip(),
        "agent": agent,
    }
    if example_url:
        entry["examples"] = [example_url]
    if job:
        entry.update(
            job_id=job.get("id"),
            company=company or job.get("company"),
            job_function=job.get("job_function") or job.get("title"),
        )
    rows.append(entry)
    _save(ISSUES_JSON, rows)
    render_issues()
    return entry


@locked
def close_issue(iid: str, note: str = "") -> dict[str, Any] | None:
    rows = _load(ISSUES_JSON)
    for r in rows:
        if r["id"].lower() == iid.lower():
            r.update(status="done", closed=_now(), note=note)
            _save(ISSUES_JSON, rows)
            render_issues()
            return r
    return None


def open_issues() -> list[dict[str, Any]]:
    return [r for r in _load(ISSUES_JSON) if r["status"] == "open"]


def render_issues() -> None:
    rows = _load(ISSUES_JSON)
    opened = [r for r in rows if r["status"] == "open"]
    done = [r for r in rows if r["status"] != "open"]
    out = [
        "# Issues to Check",
        "_Errors the agents ran into: pages that wouldn't open, blocked sites, postings that disappeared. "
        "Check these yourself if they matter. Mark one done with `/done I3` in the chat._",
        "",
    ]
    out.append(f"## Open ({len(opened)})")
    if not opened:
        out.append("- Nothing open.")
    for r in opened:
        seen = f", seen {r['occurrences']}×, last {r['last_seen']}" if r.get("occurrences", 1) > 1 else ""
        out.append(f"### {r['id']} · {r['description']}")
        out.append(f"- **Type:** {r['kind']}" + (f" · **Company:** {r['company']}" if r.get("company") else ""))
        if r.get("url"):
            out.append(f"- **Link:** {r['url']}")
        for ex in r.get("examples", []):
            out.append(f"  - {ex}")
        if r.get("job_id"):
            out.append(f"- **Job:** {_job_label(r)}")
        if r.get("manual_check"):
            out.append(f"- **What you can do:** {r['manual_check']}")
        out.append(f"- _Reported by {r.get('agent') or 'system'} on {r['created']}{seen}_")
        out.append("")
    if done:
        out.append(f"## Done ({len(done)})")
        for r in reversed(done):
            note = f" ({r['note']})" if r.get("note") else ""
            out.append(f"- ~~{r['id']} {r['description']}~~{note}")
    ISSUES_MD.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")


@locked
def ensure_files() -> None:
    if not QUESTIONS_MD.exists():
        render_questions()
    if not ISSUES_MD.exists():
        render_issues()
