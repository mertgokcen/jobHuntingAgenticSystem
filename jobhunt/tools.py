"""Custom in-process MCP tools shared by all agents.

Tool names exposed to Claude are `mcp__jobhunt__<name>`.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

import httpx
from claude_agent_sdk import create_sdk_mcp_server, tool

from . import companies, followups, learning, storage
from .docx_writer import FORMAT_RULES, markdown_to_docx
from .security import UnsafeURLError, safe_async_client

SERVER_NAME = "jobhunt"
HTTP_TIMEOUT = 20.0
UA = {"User-Agent": "jobhunt-agent/0.1"}


def _ok(data: Any) -> dict[str, Any]:
    text = data if isinstance(data, str) else json.dumps(data, indent=2, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}]}


def _err(msg: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": f"Error: {msg}"}], "is_error": True}


def _strip_html(s: str | None) -> str:
    s = html.unescape(s or "")  # Greenhouse double-escapes its HTML
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def _snippet(s: str, n: int = 500) -> str:
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " …"


def _matches(text: str, terms: list[str]) -> bool:
    low = text.lower()
    return all(t in low for t in terms)


# ---------- job source fetchers ----------


async def _remotive(client: httpx.AsyncClient, query: str, limit: int) -> list[dict]:
    r = await client.get("https://remotive.com/api/remote-jobs", params={"search": query, "limit": limit})
    r.raise_for_status()
    return [
        {
            "source": "remotive",
            "title": j.get("title"),
            "company": j.get("company_name"),
            "location": j.get("candidate_required_location") or "Remote",
            "url": j.get("url"),
            "posted": j.get("publication_date"),
            "salary": j.get("salary") or None,
            "job_type": j.get("job_type"),
            "summary": _snippet(_strip_html(j.get("description"))),
        }
        for j in r.json().get("jobs", [])[:limit]
    ]


async def _arbeitnow(client: httpx.AsyncClient, query: str, location: str, limit: int) -> list[dict]:
    # No server-side search: scan the first few pages and filter locally.
    terms = [t for t in query.lower().split() if t]
    out: list[dict] = []
    for page in (1, 2, 3):
        r = await client.get("https://www.arbeitnow.com/api/job-board-api", params={"page": page})
        r.raise_for_status()
        for j in r.json().get("data", []):
            hay = " ".join([j.get("title", ""), " ".join(j.get("tags", [])), j.get("description", "")])
            if terms and not _matches(hay, terms):
                continue
            if (
                location
                and location.lower() not in (j.get("location") or "").lower()
                and not (location.lower() == "remote" and j.get("remote"))
            ):
                continue
            out.append(
                {
                    "source": "arbeitnow",
                    "title": j.get("title"),
                    "company": j.get("company_name"),
                    "location": j.get("location") + (" (remote)" if j.get("remote") else ""),
                    "url": j.get("url"),
                    "posted": j.get("created_at"),
                    "tags": j.get("tags"),
                    "summary": _snippet(_strip_html(j.get("description"))),
                }
            )
            if len(out) >= limit:
                return out
    return out


@tool(
    "search_job_apis",
    "Search free public job-board APIs (Remotive for remote jobs, Arbeitnow for EU/remote jobs). "
    "Returns title, company, location, URL and a short summary per posting. Use WebFetch on a URL for full details.",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Keywords, e.g. 'python backend' or 'data engineer'"},
            "location": {"type": "string", "description": "Optional location filter, e.g. 'Berlin' or 'remote'"},
            "sources": {
                "type": "array",
                "items": {"type": "string", "enum": ["remotive", "arbeitnow"]},
                "description": "Which sources to query (default: all)",
            },
            "limit": {"type": "integer", "description": "Max results per source (default 15)"},
        },
        "required": ["query"],
    },
)
async def search_job_apis(args: dict[str, Any]) -> dict[str, Any]:
    query = args["query"]
    location = args.get("location") or ""
    sources = args.get("sources") or ["remotive", "arbeitnow"]
    limit = max(1, min(int(args.get("limit") or 15), 50))
    results: list[dict] = []
    errors: list[str] = []
    async with safe_async_client(timeout=HTTP_TIMEOUT, headers=UA, follow_redirects=True) as client:
        if "remotive" in sources:
            try:
                results += await _remotive(client, query, limit)
            except Exception as e:  # noqa: BLE001 - report per-source failures to the agent
                errors.append(f"remotive: {e}")
        if "arbeitnow" in sources:
            try:
                results += await _arbeitnow(client, query, location, limit)
            except Exception as e:  # noqa: BLE001
                errors.append(f"arbeitnow: {e}")
    for e in errors:
        followups.add_issue("search_failed", f"Public job board failed: {e}", agent="system (search_job_apis)")
    return _ok({"count": len(results), "results": results, "errors": errors})


@tool(
    "search_company_board",
    "List open roles at ONE company via its public ATS API. Supports greenhouse/lever/smartrecruiters/ashby "
    "(`board` = company slug) and workday (`tenant`, `wd`, `site`, e.g. philips / wd3 / jobs-and-careers). "
    "For companies in the target list, prefer search_target_companies, which knows their ATS settings.",
    {
        "type": "object",
        "properties": {
            "ats": {"type": "string", "enum": ["greenhouse", "lever", "smartrecruiters", "ashby", "workday"]},
            "board": {"type": "string", "description": "Board token / company slug (non-Workday)"},
            "tenant": {"type": "string"},
            "wd": {"type": "string"},
            "site": {"type": "string"},
            "keyword": {"type": "string", "description": "Optional keyword filter"},
            "netherlands_only": {"type": "boolean", "description": "Keep only Dutch locations (default false)"},
            "limit": {"type": "integer", "description": "Max results (default 25)"},
        },
        "required": ["ats"],
    },
)
async def search_company_board(args: dict[str, Any]) -> dict[str, Any]:
    ats = {k: args[k] for k in ("board", "tenant", "wd", "site") if args.get(k)}
    ats["type"] = args["ats"]
    if ats["type"] == "workday" and not all(k in ats for k in ("tenant", "wd", "site")):
        return _err("workday needs tenant, wd and site")
    if ats["type"] != "workday" and "board" not in ats:
        return _err("board is required")
    company = {"name": args.get("board") or args.get("tenant"), "ats": ats}
    limit = max(1, min(int(args.get("limit") or 25), 100))
    async with safe_async_client(timeout=HTTP_TIMEOUT, headers=companies.UA, follow_redirects=True) as client:
        res = await companies.fetch_company_jobs(
            client, company, args.get("keyword") or "", bool(args.get("netherlands_only")), limit
        )
    if res.get("error"):  # usually the agent guessing a board token: not something for the user to check
        return _err(f"{ats['type']} board returned {res['error']} (wrong token?)")
    return _ok(res)


@tool(
    "search_target_companies",
    "Search the candidate's target-company list (big Dutch employers: banks, fintech, trading, insurance, ASML/"
    "Philips/Brainport high-tech, Booking and other tech, e-commerce, corporates) in one call. Queries every company "
    "with a public ATS API in parallel and returns matching roles. It also returns `search_these_on_the_web`: "
    "companies without an API, with careers_url/domain, to cover with WebSearch (e.g. 'site:<domain> data engineer').",
    {
        "type": "object",
        "properties": {
            "keyword": {
                "type": "string",
                "description": "Role keywords, e.g. 'data engineer' (keep it short: 1-3 words)",
            },
            "sectors": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional: banking, fintech, trading, insurance, hightech, tech, ecommerce, telecom, energy, consumer, transport",
            },
            "companies": {"type": "array", "items": {"type": "string"}, "description": "Optional company names"},
            "netherlands_only": {"type": "boolean", "description": "Default true"},
            "limit_per_company": {"type": "integer", "description": "Default 5"},
        },
        "required": ["keyword"],
    },
)
async def search_target_companies(args: dict[str, Any]) -> dict[str, Any]:
    selected = companies.select_companies(args.get("companies"), args.get("sectors"))
    if not selected:
        return _err("no target companies match; see list_target_companies")
    res = await companies.search_companies(
        selected,
        args["keyword"],
        nl_only=args.get("netherlands_only", True) is not False,
        limit=max(1, min(int(args.get("limit_per_company") or 5), 30)),
    )
    by_name = {c["name"]: c for c in selected}
    for name, err in res["errors"].items():
        c = by_name.get(name, {})
        followups.add_issue(
            "search_failed",
            f"{name} job API failed ({err}) during search",
            company=name,
            url=c.get("careers_url") or (f"https://{c['domain']}" if c.get("domain") else ""),
            manual_check=f"Check {name}'s careers page yourself. If this keeps failing, its ATS settings in "
            "data/target_companies.json may be out of date.",
            agent="system (search_target_companies)",
        )
    return _ok(res)


@tool(
    "list_target_companies",
    "List the target companies (name, sector, HQ, whether they have an API or need a web search).",
    {"type": "object", "properties": {"sector": {"type": "string"}}},
)
async def list_target_companies(args: dict[str, Any]) -> dict[str, Any]:
    rows = companies.select_companies(sectors=[args["sector"]] if args.get("sector") else None)
    return _ok(
        [
            {
                "name": c["name"],
                "sector": c.get("sector"),
                "hq": c.get("hq"),
                "access": c["ats"]["type"] if c.get("ats") else "web",
                "careers_url": c.get("careers_url"),
                "domain": c.get("domain"),
            }
            for c in rows
        ]
    )


@tool(
    "fetch_job_posting",
    "Fetch the full text of a job posting URL. Handles Workday and SmartRecruiters (JS-rendered pages) via "
    "their JSON APIs; other URLs are fetched as HTML and stripped to text. Use this before save_job.",
    {"url": str},
)
async def fetch_job_posting(args: dict[str, Any]) -> dict[str, Any]:
    url = args["url"]
    try:
        text = await companies.fetch_posting_text(url)
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        kind = (
            "posting_unavailable"
            if code in (404, 410)
            else "blocked_or_login_wall"
            if code in (401, 403, 429)
            else "site_unreachable"
        )
        followups.add_site_failure(
            kind,
            url,
            f"HTTP {code}",
            "system (fetch_job_posting)",
            "Open the listed postings in your browser to check whether they still exist.",
        )
        return _err(f"HTTP {code}; try WebFetch instead (logged to issues_to_check.md)")
    except httpx.HTTPError as e:
        if isinstance(e.__cause__, UnsafeURLError):  # internal/non-public address: not a site problem for the user
            return _err(f"{e}. Only public job posting URLs can be fetched.")
        followups.add_site_failure("site_unreachable", url, type(e).__name__, "system (fetch_job_posting)")
        return _err(f"{type(e).__name__}; try WebFetch instead (logged to issues_to_check.md)")
    if len(text) < 200:
        return _err("page returned almost no text (probably rendered by JavaScript); try WebFetch or WebSearch")
    return _ok(text[:8000])  # requirements fit easily; long tails are boilerplate


# ---------- job tracker ----------


@tool(
    "save_job",
    "Save a job posting to the local tracker so other agents can tailor resumes or run interviews for it. "
    "Include the fullest description you have (fetch the posting first). Returns the saved record with its id.",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "company": {"type": "string"},
            "job_function": {
                "type": "string",
                "description": "Short, clean role name used for the tracker and folder names, e.g. 'Backend Engineer' "
                "(drop req ids, locations and parenthetical noise from the title)",
            },
            "url": {"type": "string"},
            "location": {"type": "string"},
            "source": {"type": "string"},
            "salary": {"type": "string"},
            "description": {"type": "string", "description": "Full job description text"},
            "fit_score": {"type": "integer", "description": "0-100 match against the candidate profile"},
            "fit_notes": {"type": "string", "description": "Why it fits / gaps"},
        },
        "required": ["title", "company"],
    },
)
async def save_job_tool(args: dict[str, Any]) -> dict[str, Any]:
    rec = storage.save_job(args)
    return _ok({"saved": True, "id": rec["id"], "title": rec["title"], "company": rec["company"]})


@tool(
    "list_saved_jobs",
    "List jobs in the local tracker (id, title, company, status, fit score). Optionally filter by status.",
    {
        "type": "object",
        "properties": {"status": {"type": "string", "enum": storage.JOB_STATUSES}},
    },
)
async def list_saved_jobs(args: dict[str, Any]) -> dict[str, Any]:
    status = args.get("status")
    jobs = [j for j in storage.load_jobs() if not status or j.get("status") == status]
    keys = (
        "id",
        "title",
        "job_function",
        "company",
        "location",
        "status",
        "applied_date",
        "fit_score",
        "url",
        "resume_path",
        "letter_path",
        "decision_reason",
    )
    return _ok([{k: j.get(k) for k in keys} for j in jobs] or "No saved jobs yet.")


@tool(
    "get_job",
    "Get the saved record for a job id (title, company, URL, short description, status, fit notes). For the full "
    "posting text, read the URL with fetch_job_posting.",
    {"job_id": str},
)
async def get_job_tool(args: dict[str, Any]) -> dict[str, Any]:
    job = storage.get_job(args["job_id"])
    if not job:
        return _err(f"no job with id {args['job_id']}")
    return _ok(job)


@tool(
    "update_job_status",
    "Update a saved job's status, applied date and/or notes. Setting status 'applied' fills the applied date "
    "with today if none is given. Changes are mirrored to the Excel tracker.",
    {
        "type": "object",
        "properties": {
            "job_id": {"type": "string"},
            "status": {"type": "string", "enum": storage.JOB_STATUSES},
            "applied_date": {"type": "string", "description": "YYYY-MM-DD"},
            "notes": {"type": "string"},
        },
        "required": ["job_id"],
    },
)
async def update_job_status(args: dict[str, Any]) -> dict[str, Any]:
    job = storage.update_job(
        args["job_id"], status=args.get("status"), applied_date=args.get("applied_date"), notes=args.get("notes")
    )
    return _ok(job) if job else _err(f"no job with id {args['job_id']}")


# ---------- candidate & documents ----------


@tool(
    "get_candidate_profile",
    "Return the candidate's profile (goals, preferences, constraints) and the full text of every base resume "
    "variant in data/resume/ (e.g. Software, Data, AI, Business Analyst, Generic), each labelled with its filename, "
    "plus the preferences learned from the user's past apply/skip decisions. Pass include_resumes=false to get "
    "only one resume (enough for searching; much smaller).",
    {"type": "object", "properties": {"include_resumes": {"type": "boolean", "description": "Default true"}}},
)
async def get_candidate_profile(args: dict[str, Any]) -> dict[str, Any]:
    profile = storage.read_profile()
    resumes = storage.list_base_resumes()
    if not profile and not resumes:
        return _err(
            "No profile or resume found. Ask the user to fill data/profile.md and put a resume in data/resume/."
        )
    parts = [f"# PROFILE (data/profile.md)\n{profile or '(empty)'}"]
    learned = learning.read_learned()
    if learned.strip():
        parts.append("# LEARNED PREFERENCES (from the user's past decisions; profile.md wins on conflict)\n" + learned)
    if args.get("include_resumes") is False and resumes:
        one = storage.find_base_resume(None)  # the generic variant
        others = [p.name for p in resumes if p != one]
        parts.append(f"# OTHER RESUME VARIANTS (not included): {', '.join(others)}")
        resumes = [one]
    for p in resumes:
        try:
            parts.append(f"# BASE RESUME VARIANT: {p.name}\n{storage.resume_text(p)}")
        except Exception as e:  # noqa: BLE001
            parts.append(f"# BASE RESUME VARIANT: {p.name}\n(could not read: {e})")
    return _ok("\n\n".join(parts))


@tool(
    "save_document",
    "Save a generated document (tailored resume, cover letter, research brief, prep notes) as Markdown under output/. "
    "Returns the file path.",
    {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "description": "e.g. resume, cover-letter, company-research, prep-notes"},
            "content": {"type": "string", "description": "Full Markdown content"},
            "job_id": {"type": "string", "description": "Saved job id this document belongs to, if any"},
        },
        "required": ["kind", "content"],
    },
)
async def save_document(args: dict[str, Any]) -> dict[str, Any]:
    job = storage.get_job(args["job_id"]) if args.get("job_id") else None
    folder = f"{job['company']}-{job['title']}-{job['id']}" if job else "general"
    path = storage.save_output(folder, args["kind"], args["content"])
    if job:
        storage.add_job_document(job["id"], str(path))
    return _ok({"saved_to": str(path)})


async def _save_application_doc(args: dict[str, Any], kind: str) -> dict[str, Any]:
    job = storage.get_job(args["job_id"])
    if not job:
        return _err(f"no job with id {args['job_id']}")
    content = args["content_markdown"].strip()
    if len(content) < 200:
        return _err("content_markdown looks incomplete; send the full document")
    base = storage.find_base_resume(args.get("base_resume"))
    first = next((ln for ln in content.splitlines() if ln.startswith("# ")), "")
    person = storage.safe_name(first[2:]) if first else ""
    label = "Resume" if kind == "resume" else "Motivation_Letter"
    filename = "_".join(x for x in (person, label, storage.safe_name(job.get("company") or "")) if x) + ".docx"
    out_dir = storage.tailored_dir(job)
    try:
        path = markdown_to_docx(content, out_dir / filename, base)
    except Exception as e:  # noqa: BLE001
        return _err(f"could not write docx: {e}")
    (out_dir / filename).with_suffix(".md").write_text(content, encoding="utf-8")  # editable source copy
    field = "resume_path" if kind == "resume" else "letter_path"
    storage.update_job(job["id"], **{field: str(path)})
    return _ok({"saved_to": str(path), "template": base.name if base else None, "tracker_updated": True})


_DOC_SCHEMA = {
    "type": "object",
    "properties": {
        "job_id": {"type": "string"},
        "content_markdown": {"type": "string", "description": "The complete document in the required Markdown format"},
        "base_resume": {
            "type": "string",
            "description": "Filename of the base resume variant to use as the Word styling template (normally "
            "the variant you tailored from)",
        },
    },
    "required": ["job_id", "content_markdown"],
}


@tool(
    "save_tailored_resume",
    "Render the tailored resume to .docx under data/resume/tailored/<Company>/<Job_Function>/ using the base "
    "resume's Word styling, and record its path in the Excel tracker.\n\n" + FORMAT_RULES,
    _DOC_SCHEMA,
)
async def save_tailored_resume(args: dict[str, Any]) -> dict[str, Any]:
    return await _save_application_doc(args, "resume")


@tool(
    "save_motivation_letter",
    "Render the motivation letter to .docx under data/resume/tailored/<Company>/<Job_Function>/ using the base "
    "resume's Word styling, and record its path in the Excel tracker.\n\n" + FORMAT_RULES,
    _DOC_SCHEMA,
)
async def save_motivation_letter(args: dict[str, Any]) -> dict[str, Any]:
    return await _save_application_doc(args, "letter")


# ---------- learning loop ----------


@tool(
    "record_decision",
    "Log a decision the user made and WHY, so the system learns their preferences over time. Use it for applying, "
    "skipping a suggested job, general 'not interested in X' feedback, and outcomes (interview, rejection, offer). "
    "Put the user's reasons in their own words. If a job_id is given, the tracker status is updated to match "
    "(applied/archived/interviewing/rejected/offer).",
    {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": learning.DECISIONS},
            "reasons": {"type": "string", "description": "Why, in the user's words (or 'no reason given')"},
            "job_id": {"type": "string", "description": "Saved job id, if the decision is about one job"},
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Short normalized factors, e.g. 'salary-too-low', 'requires-dutch', 'banking', 'commute', 'ai-role'",
            },
            "applied_date": {"type": "string", "description": "YYYY-MM-DD, for 'applied' if not today"},
        },
        "required": ["decision", "reasons"],
    },
)
async def record_decision(args: dict[str, Any]) -> dict[str, Any]:
    job = None
    if args.get("job_id"):
        job = storage.get_job(args["job_id"])
        if not job:
            return _err(f"no job with id {args['job_id']}")
        status = learning.STATUS_FOR.get(args["decision"])
        job = (
            storage.update_job(
                job["id"],
                status=status,
                decision_reason=args["reasons"],
                applied_date=args.get("applied_date") if args["decision"] == "applied" else None,
            )
            or job
        )
    learning.record_decision(args["decision"], args["reasons"], job, args.get("tags"))
    pending = learning.pending_reflection()
    out: dict[str, Any] = {"logged": True, "decisions_since_last_reflection": pending}
    if job:
        out["tracker_status"] = job.get("status")
    if pending >= learning.REFLECT_EVERY:
        out["action_required"] = (
            "Reflection due: call get_decision_log, then update_learned_preferences with a full rewrite."
        )
    return _ok(out)


@tool(
    "get_decision_log",
    "Return the user's logged decisions (newest last), the current learned preferences, and counts per decision type.",
    {"type": "object", "properties": {"limit": {"type": "integer", "description": "Default 100"}}},
)
async def get_decision_log(args: dict[str, Any]) -> dict[str, Any]:
    return _ok(
        {
            "counts": learning.decision_counts(),
            "decisions": learning.load_decisions(int(args.get("limit") or 100)),
            "current_learned_preferences": learning.read_learned(),
        }
    )


@tool(
    "update_learned_preferences",
    "Rewrite data/learned_preferences.md (the previous version is archived). Send the COMPLETE new document. Keep "
    "these sections: Dealbreakers (hard filters), Strong attractors, Soft preferences, What has worked (outcomes), "
    "Open questions to ask the user. Each bullet should state the preference, then (evidence: N decisions, latest "
    "YYYY-MM-DD; confidence: low|medium|high). Do not generalise from a single decision beyond low confidence. "
    "Remove or weaken items that newer decisions contradict. Never contradict profile.md; list conflicts under Open "
    "questions instead.",
    {
        "type": "object",
        "properties": {
            "content_markdown": {"type": "string"},
            "change_summary": {"type": "string", "description": "One or two sentences: what changed and why"},
        },
        "required": ["content_markdown", "change_summary"],
    },
)
async def update_learned_preferences(args: dict[str, Any]) -> dict[str, Any]:
    content = args["content_markdown"].strip()
    if "Dealbreakers" not in content or len(content) < 150:
        return _err("send the complete document with all sections")
    learning.write_learned(content, args["change_summary"])
    return _ok({"saved": True, "decisions_since_last_reflection": 0})


# ---------- follow-ups for the user ----------


@tool(
    "log_question",
    "Record something you are UNSURE the user would accept, for the user to decide later. Examples: the role needs "
    "on-call, travel, relocation, fluent Dutch, a security clearance, or a contract type the profile doesn't mention; "
    "salary may be below their floor; seniority mismatch; whether to claim a borderline skill on the resume. Don't "
    "block on it: continue with your best assumption and state it in `assumption`. Written to data/open_questions.md.",
    {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "A direct yes/no or short-answer question for the user"},
            "context": {"type": "string", "description": "Why it matters / what the posting says"},
            "assumption": {"type": "string", "description": "What you assumed for now"},
            "job_id": {"type": "string"},
            "agent": {"type": "string", "description": "Your agent name, e.g. job-finder"},
        },
        "required": ["question", "agent"],
    },
)
async def log_question(args: dict[str, Any]) -> dict[str, Any]:
    job = storage.get_job(args["job_id"]) if args.get("job_id") else None
    q = followups.add_question(
        args["question"], args.get("context", ""), args.get("agent", ""), job, args.get("assumption", "")
    )
    return _ok({"logged": q["id"], "file": str(followups.QUESTIONS_MD)})


@tool(
    "report_issue",
    "Record an error or obstacle the user may want to check manually: a careers site or posting that would not open, "
    "a login wall or bot block, a posting that has expired, a search that failed, or missing data. Include the URL "
    "and a concrete manual step. Written to data/issues_to_check.md. (Failures of the jobhunt fetch/search tools are "
    "logged automatically; use this for WebFetch/WebSearch problems and anything else.)",
    {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": followups.ISSUE_KINDS},
            "description": {"type": "string"},
            "url": {"type": "string"},
            "company": {"type": "string"},
            "manual_check": {
                "type": "string",
                "description": "What the user can do, e.g. 'open the page and look for data roles'",
            },
            "job_id": {"type": "string"},
            "agent": {"type": "string"},
        },
        "required": ["kind", "description", "agent"],
    },
)
async def report_issue(args: dict[str, Any]) -> dict[str, Any]:
    job = storage.get_job(args["job_id"]) if args.get("job_id") else None
    i = followups.add_issue(
        args["kind"],
        args["description"],
        args.get("url", ""),
        args.get("company", ""),
        args.get("manual_check", ""),
        args.get("agent", ""),
        job,
    )
    return _ok({"logged": i["id"], "file": str(followups.ISSUES_MD)})


@tool(
    "list_followups",
    "List the open questions for the user and the open issues to check.",
    {},
)
async def list_followups(args: dict[str, Any]) -> dict[str, Any]:
    return _ok({"open_questions": followups.open_questions(), "open_issues": followups.open_issues()})


@tool(
    "answer_question",
    "Store the user's answer to an open question (e.g. Q3). The answer is also logged as a preference decision so "
    "the learning loop picks it up.",
    {"question_id": str, "answer": str},
)
async def answer_question(args: dict[str, Any]) -> dict[str, Any]:
    q = followups.answer_question(args["question_id"], args["answer"])
    if not q:
        return _err(f"no question {args['question_id']}")
    job = storage.get_job(q["job_id"]) if q.get("job_id") else None
    learning.record_decision("feedback", f"Q: {q['question']} → A: {args['answer']}", job, ["answered-question"])
    return _ok({"answered": q["id"], "decisions_since_last_reflection": learning.pending_reflection()})


@tool(
    "close_issue",
    "Mark an issue (e.g. I2) as done, with an optional note.",
    {
        "type": "object",
        "properties": {"issue_id": {"type": "string"}, "note": {"type": "string"}},
        "required": ["issue_id"],
    },
)
async def close_issue(args: dict[str, Any]) -> dict[str, Any]:
    i = followups.close_issue(args["issue_id"], args.get("note", ""))
    return _ok({"closed": i["id"]}) if i else _err(f"no issue {args['issue_id']}")


ALL_TOOLS = [
    search_job_apis,
    search_company_board,
    save_job_tool,
    list_saved_jobs,
    get_job_tool,
    update_job_status,
    get_candidate_profile,
    save_document,
    save_tailored_resume,
    save_motivation_letter,
    search_target_companies,
    list_target_companies,
    fetch_job_posting,
    record_decision,
    get_decision_log,
    update_learned_preferences,
    log_question,
    report_issue,
    list_followups,
    answer_question,
    close_issue,
]

jobhunt_server = create_sdk_mcp_server(name=SERVER_NAME, version="0.1.0", tools=ALL_TOOLS)


def t(name: str) -> str:
    """Fully-qualified tool name as Claude sees it."""
    return f"mcp__{SERVER_NAME}__{name}"
