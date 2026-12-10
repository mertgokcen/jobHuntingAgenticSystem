"""Target-company registry (data/target_companies.json) and public ATS fetchers.

Supported ATS APIs (all public, no auth): Greenhouse, Lever, SmartRecruiters, Ashby, Workday.
Companies without a usable API carry a careers_url / domain for the agent to search with WebSearch/WebFetch.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from typing import Any

import httpx

from .config import COMPANIES_FILE
from .security import safe_async_client

HTTP_TIMEOUT = 20.0
UA = {"User-Agent": "Mozilla/5.0 (compatible; jobhunt-agent/0.1)", "Accept": "application/json"}

NL_PLACES = [
    "netherlands",
    "nederland",
    "holland",
    "amsterdam",
    "amstelveen",
    "rotterdam",
    "utrecht",
    "eindhoven",
    "veldhoven",
    "the hague",
    "den haag",
    "hague",
    "delft",
    "leiden",
    "groningen",
    "nijmegen",
    "arnhem",
    "zwolle",
    "breda",
    "tilburg",
    "den bosch",
    "'s-hertogenbosch",
    "s-hertogenbosch",
    "haarlem",
    "hoofddorp",
    "schiphol",
    "almere",
    "apeldoorn",
    "enschede",
    "maastricht",
    "best",
    "drachten",
    "zaandam",
    "diemen",
    "hilversum",
    "amersfoort",
    "nl",
]
_NL_RE = re.compile(r"\b(" + "|".join(re.escape(p) for p in NL_PLACES) + r")\b", re.I)


def in_netherlands(location: str | None) -> bool:
    return bool(location and _NL_RE.search(location))


def strip_html(s: str | None) -> str:
    s = html.unescape(s or "")  # Greenhouse double-escapes its HTML
    s = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.I | re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def snippet(s: str, n: int = 400) -> str:
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " …"


def _match(text: str, terms: list[str]) -> bool:
    low = (text or "").lower()
    return all(t in low for t in terms)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def load_companies() -> list[dict[str, Any]]:
    if not COMPANIES_FILE.exists():
        return []
    return json.loads(COMPANIES_FILE.read_text(encoding="utf-8"))["companies"]


def select_companies(names: list[str] | None = None, sectors: list[str] | None = None) -> list[dict[str, Any]]:
    out = []
    for c in load_companies():
        if c.get("enabled") is False:
            continue
        if names and not any(re.search(rf"\b{re.escape(n.strip())}\b", c["name"], re.I) for n in names):
            continue
        if sectors and c.get("sector", "").lower() not in {s.lower() for s in sectors}:
            continue
        out.append(c)
    return out


# ---------------------------------------------------------------------------
# ATS fetchers: each returns a list of {title, location, url, posted, summary}
# `query` is applied server-side where the API supports it, else client-side.
# ---------------------------------------------------------------------------


async def _greenhouse(c: httpx.AsyncClient, ats: dict, query: str) -> list[dict]:
    r = await c.get(f"https://boards-api.greenhouse.io/v1/boards/{ats['board']}/jobs", params={"content": "true"})
    r.raise_for_status()
    return [
        {
            "title": j.get("title"),
            "location": (j.get("location") or {}).get("name"),
            "url": j.get("absolute_url"),
            "posted": j.get("updated_at"),
            "description": strip_html(j.get("content")),
        }
        for j in r.json().get("jobs", [])
    ]


async def _lever(c: httpx.AsyncClient, ats: dict, query: str) -> list[dict]:
    r = await c.get(f"https://api.lever.co/v0/postings/{ats['board']}", params={"mode": "json"})
    r.raise_for_status()
    return [
        {
            "title": j.get("text"),
            "location": (j.get("categories") or {}).get("location"),
            "url": j.get("hostedUrl"),
            "team": (j.get("categories") or {}).get("team"),
            "description": j.get("descriptionPlain") or "",
        }
        for j in r.json()
    ]


async def _smartrecruiters(c: httpx.AsyncClient, ats: dict, query: str) -> list[dict]:
    params: dict[str, Any] = {"limit": 100}
    if query:
        params["q"] = query
    r = await c.get(f"https://api.smartrecruiters.com/v1/companies/{ats['board']}/postings", params=params)
    r.raise_for_status()
    out = []
    for j in r.json().get("content", []):
        loc = j.get("location") or {}
        out.append(
            {
                "title": j.get("name"),
                "location": ", ".join(x for x in (loc.get("city"), loc.get("country")) if x)
                + (" (remote)" if loc.get("remote") else ""),
                "url": f"https://jobs.smartrecruiters.com/{ats['board']}/{j.get('id')}",
                "posted": j.get("releasedDate"),
                "description": (j.get("function") or {}).get("label") or "",
            }
        )
    return out


async def _ashby(c: httpx.AsyncClient, ats: dict, query: str) -> list[dict]:
    r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{ats['board']}")
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        locs = [j.get("location") or ""] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
        out.append(
            {
                "title": j.get("title"),
                "location": " / ".join(loc for loc in locs if loc) + (" (remote)" if j.get("isRemote") else ""),
                "url": j.get("jobUrl"),
                "posted": j.get("publishedAt"),
                "description": j.get("descriptionPlain") or "",
            }
        )
    return out


async def _workday(c: httpx.AsyncClient, ats: dict, query: str) -> list[dict]:
    base = f"https://{ats['tenant']}.{ats['wd']}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{ats['tenant']}/{ats['site']}/jobs"
    out: list[dict] = []
    for offset in range(0, 100, 20):  # Workday caps page size at 20
        r = await c.post(api, json={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": query or ""})
        r.raise_for_status()
        data = r.json()
        for j in data.get("jobPostings", []):
            out.append(
                {
                    "title": j.get("title"),
                    "location": j.get("locationsText"),
                    "url": f"{base}/en-US/{ats['site']}{j.get('externalPath', '')}",
                    "posted": j.get("postedOn"),
                    "description": "",
                }
            )
        if offset + 20 >= data.get("total", 0):
            break
    return out


FETCHERS = {
    "greenhouse": _greenhouse,
    "lever": _lever,
    "smartrecruiters": _smartrecruiters,
    "ashby": _ashby,
    "workday": _workday,
}


async def fetch_company_jobs(
    client: httpx.AsyncClient, company: dict, query: str, nl_only: bool, limit: int
) -> dict[str, Any]:
    ats = company.get("ats")
    if not ats or ats.get("type") not in FETCHERS:
        return {"company": company["name"], "error": "no API"}
    terms = query.lower().split()
    try:
        jobs = await FETCHERS[ats["type"]](client, ats, query)
    except httpx.HTTPStatusError as e:
        return {"company": company["name"], "error": f"HTTP {e.response.status_code}"}
    except httpx.HTTPError as e:
        return {"company": company["name"], "error": f"{type(e).__name__}"}
    total = len(jobs)
    if nl_only:
        jobs = [j for j in jobs if in_netherlands(j.get("location"))]
    # Workday/SmartRecruiters already searched server-side; filter the rest locally (title first).
    if terms and ats["type"] not in ("workday", "smartrecruiters"):
        jobs = [j for j in jobs if _match(f"{j['title']} {j.get('description', '')}", terms)]
    if terms:  # rank by how many query words appear in the title (server-side searches are fuzzy)
        jobs.sort(key=lambda j: -sum(t in (j["title"] or "").lower() for t in terms))
    for j in jobs:
        j["company"] = company["name"]
        j.pop("description", None)  # titles/location/date/url are enough to triage; fetch details later
    return {"company": company["name"], "total_open_roles": total, "matching": len(jobs), "results": jobs[:limit]}


async def search_companies(companies: list[dict], query: str, nl_only: bool = True, limit: int = 10) -> dict[str, Any]:
    with_api = [c for c in companies if c.get("ats")]
    web_only = [c for c in companies if not c.get("ats")]
    async with safe_async_client(timeout=HTTP_TIMEOUT, headers=UA, follow_redirects=True) as client:
        sem = asyncio.Semaphore(8)

        async def one(c):
            async with sem:
                return await fetch_company_jobs(client, c, query, nl_only, limit)

        results = await asyncio.gather(*[one(c) for c in with_api])
    return {
        "query": query,
        "netherlands_only": nl_only,
        "api_results": [r for r in results if r.get("matching")],
        "no_matches": [r["company"] for r in results if not r.get("error") and not r.get("matching")],
        "errors": {r["company"]: r["error"] for r in results if r.get("error")},
        "search_these_on_the_web": [
            {"company": c["name"], "careers_url": c.get("careers_url"), "domain": c.get("domain")} for c in web_only
        ],
    }


# ---------------------------------------------------------------------------
# Full posting text
# ---------------------------------------------------------------------------


async def fetch_posting_text(url: str) -> str:
    async with safe_async_client(timeout=HTTP_TIMEOUT, headers=UA, follow_redirects=True) as c:
        m = re.match(r"https://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/.*)$", url)
        if m:  # Workday pages are JS-rendered; use the JSON endpoint behind them
            tenant, wd, site, path = m.groups()
            r = await c.get(f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{path}")
            r.raise_for_status()
            info = r.json().get("jobPostingInfo", {})
            return (
                f"{info.get('title', '')}\nLocation: {info.get('location', '')}\nPosted: {info.get('postedOn', '')}\n"
                f"Time type: {info.get('timeType', '')}\n\n{strip_html(info.get('jobDescription'))}"
            )
        m = re.match(r"https://jobs\.smartrecruiters\.com/([^/]+)/(\d+)", url)
        if m:
            r = await c.get(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}")
            r.raise_for_status()
            j = r.json()
            secs = (j.get("jobAd") or {}).get("sections") or {}
            body = "\n\n".join(
                strip_html((secs.get(k) or {}).get("text"))
                for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
            )
            return f"{j.get('name', '')}\nLocation: {(j.get('location') or {}).get('fullLocation', '')}\n\n{body}"
        r = await c.get(url, headers={"Accept": "text/html"})
        r.raise_for_status()
        return strip_html(r.text)
