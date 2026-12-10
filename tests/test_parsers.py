"""Job-source parsing with faked HTTP: no network in tests."""

import asyncio
import json

import httpx
import respx

from jobhunt import companies, tools


def test_strip_html_and_snippet():
    assert tools._strip_html("&lt;p&gt;Hello&lt;/p&gt;<br>World &amp; co") == "Hello\n\nWorld & co"
    assert tools._strip_html("<b>a</b>   b") == "a b"
    assert companies.strip_html("<script>x()</script><p>Hi</p>") == "Hi"
    assert tools._snippet("one two three", 7) == "one …"
    assert tools._snippet("short") == "short"


def test_matches_requires_all_terms():
    assert tools._matches("Senior Python Engineer", ["python", "senior"])
    assert not tools._matches("Senior Java Engineer", ["python"])


def test_in_netherlands():
    assert companies.in_netherlands("Amsterdam, North Holland")
    assert companies.in_netherlands("Veldhoven")
    assert not companies.in_netherlands("Berlin, Germany")
    assert not companies.in_netherlands(None)


async def _with_client(fn, *args):
    async with httpx.AsyncClient() as c:
        return await fn(c, *args)


@respx.mock
def test_remotive_parser():
    respx.get("https://remotive.com/api/remote-jobs").respond(
        json={
            "jobs": [
                {
                    "title": "Python Dev",
                    "company_name": "R",
                    "candidate_required_location": "",
                    "url": "https://r/1",
                    "publication_date": "2026-01-01",
                    "salary": "",
                    "job_type": "full_time",
                    "description": "<p>Build things</p>",
                },
            ]
        }
    )
    jobs = asyncio.run(_with_client(tools._remotive, "python", 5))
    assert jobs == [
        {
            "source": "remotive",
            "title": "Python Dev",
            "company": "R",
            "location": "Remote",
            "url": "https://r/1",
            "posted": "2026-01-01",
            "salary": None,
            "job_type": "full_time",
            "summary": "Build things",
        }
    ]


@respx.mock
def test_arbeitnow_filters_by_terms_and_location():
    page1 = {
        "data": [
            {
                "title": "Data Engineer",
                "tags": ["python"],
                "description": "",
                "location": "Berlin",
                "remote": False,
                "company_name": "A",
                "url": "https://a",
                "created_at": 1,
            },
            {
                "title": "Data Engineer",
                "tags": [],
                "description": "python",
                "location": "Munich",
                "remote": True,
                "company_name": "B",
                "url": "https://b",
                "created_at": 2,
            },
            {
                "title": "Chef",
                "tags": [],
                "description": "",
                "location": "Berlin",
                "remote": False,
                "company_name": "C",
                "url": "https://c",
                "created_at": 3,
            },
        ]
    }
    respx.get("https://www.arbeitnow.com/api/job-board-api").mock(
        side_effect=lambda req: httpx.Response(200, json=page1 if req.url.params["page"] == "1" else {"data": []})
    )
    berlin = asyncio.run(_with_client(tools._arbeitnow, "data python", "berlin", 10))
    assert [j["company"] for j in berlin] == ["A"]
    remote = asyncio.run(_with_client(tools._arbeitnow, "data", "remote", 10))
    assert [j["location"] for j in remote] == ["Munich (remote)"]


@respx.mock
def test_greenhouse_company_search_filters_nl_and_ranks():
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(
        json={
            "jobs": [
                {
                    "title": "Backend Engineer",
                    "location": {"name": "Amsterdam"},
                    "absolute_url": "https://g/1",
                    "content": "&lt;p&gt;python&lt;/p&gt;",
                },
                {
                    "title": "Python Engineer",
                    "location": {"name": "Utrecht"},
                    "absolute_url": "https://g/2",
                    "content": "",
                },
                {
                    "title": "Python Engineer",
                    "location": {"name": "London"},
                    "absolute_url": "https://g/3",
                    "content": "",
                },
            ]
        }
    )
    company = {"name": "Acme", "ats": {"type": "greenhouse", "board": "acme"}}
    res = asyncio.run(_with_client(companies.fetch_company_jobs, company, "python", True, 10))
    assert res["total_open_roles"] == 3
    assert [j["url"] for j in res["results"]] == ["https://g/2", "https://g/1"]  # title match ranked first
    assert all("description" not in j for j in res["results"])


@respx.mock
def test_company_search_reports_http_errors():
    respx.get("https://api.lever.co/v0/postings/gone").respond(404)
    company = {"name": "Gone", "ats": {"type": "lever", "board": "gone"}}
    res = asyncio.run(_with_client(companies.fetch_company_jobs, company, "", False, 10))
    assert res == {"company": "Gone", "error": "HTTP 404"}


@respx.mock
def test_search_job_apis_tool_logs_failures():
    from jobhunt import followups

    respx.get("https://remotive.com/api/remote-jobs").respond(500)
    out = asyncio.run(tools.search_job_apis.handler({"query": "python", "sources": ["remotive"]}))
    payload = json.loads(out["content"][0]["text"])
    assert payload["count"] == 0 and payload["errors"]
    assert followups.open_issues()[0]["kind"] == "search_failed"
