import pytest

from jobhunt import config, followups, learning, storage, web
from jobhunt.api import create_app

SAME_SITE = {"Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def client():
    return create_app({"TESTING": True, "AUTH_MODE": "none"}).test_client()


def page(r) -> str:
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    assert r.mimetype == "text/html"
    return r.get_data(as_text=True)


# ---------------- pages ----------------


def test_jobs_page_lists_and_filters(client, make_job):
    a = make_job(company="Acme")
    make_job(company="Beta Corp")
    storage.update_job(a["id"], status="applied")
    html = page(client.get("/"))
    assert "Acme" in html and "Beta Corp" in html
    filtered = page(client.get("/?status=applied"))
    assert "Acme" in filtered and "Beta Corp" not in filtered
    assert client.get("/?status=bogus").status_code == 400


def test_jobs_page_empty_state(client):
    assert "No jobs saved yet" in page(client.get("/"))


def test_job_page_shows_details_and_documents(client, make_job):
    job = make_job(salary="€70k", description="Build pipelines.")
    folder = config.TAILORED_DIR / "acme"
    folder.mkdir(parents=True)
    (folder / "resume.docx").write_bytes(b"docx")
    storage.update_job(job["id"], resume_path=str(folder / "resume.docx"))
    html = page(client.get(f"/ui/jobs/{job['id']}"))
    assert "€70k" in html and "Build pipelines." in html
    assert f"/jobs/{job['id']}/documents/resume" in html
    assert "documents/letter" not in html  # no letter yet
    assert client.get(f"/jobs/{job['id']}/documents/resume").data == b"docx"


def test_unknown_job_gets_html_404(client):
    r = client.get("/ui/jobs/00000000")
    assert r.status_code == 404 and r.mimetype == "text/html"
    assert "no saved job" in r.get_data(as_text=True)


def test_other_pages_render(client, eager_celery):
    followups.add_question("Do you need visa sponsorship?", agent="job-finder")
    followups.add_issue("site_unreachable", "Careers page timed out", url="https://careers.example.com")
    assert "visa sponsorship" in page(client.get("/ui/followups"))
    assert "Careers page timed out" in page(client.get("/ui/followups"))
    assert "Find jobs" in page(client.get("/ui/run"))
    assert "No tasks yet" in page(client.get("/ui/tasks"))


# ---------------- forms ----------------


def test_edit_form_saves_and_records_decision(client, make_job):
    job = make_job()
    r = client.post(
        f"/ui/jobs/{job['id']}",
        data={"status": "rejected", "applied_date": "", "reason": "Needs German", "notes": "call back in May"},
        headers=SAME_SITE,
    )
    assert r.status_code == 303 and r.headers["Location"].endswith(f"/ui/jobs/{job['id']}?saved=1")
    saved = storage.get_job(job["id"])
    assert saved["status"] == "rejected" and saved["notes"] == "call back in May"
    last = learning.load_decisions()[-1]
    assert (last["decision"], last["reasons"], last["source"]) == ("rejected", "Needs German", "web")


def test_emptying_notes_clears_them(client, make_job):
    job = make_job(notes="old")
    client.post(f"/ui/jobs/{job['id']}", data={"status": "found", "notes": ""}, headers=SAME_SITE)
    assert storage.get_job(job["id"])["notes"] == ""


def test_edit_form_validates(client, make_job):
    job = make_job()
    r = client.post(f"/ui/jobs/{job['id']}", data={"status": "hired"}, headers=SAME_SITE)
    assert r.status_code == 400 and r.mimetype == "text/html"
    r = client.post(f"/ui/jobs/{job['id']}", data={"status": "found", "notes": "x" * 2001}, headers=SAME_SITE)
    assert r.status_code == 400


def test_start_search_from_form(client, eager_celery):
    r = client.post("/ui/tasks/search", data={"query": "data engineer", "location": "Amsterdam"}, headers=SAME_SITE)
    assert r.status_code == 303
    task_id = r.headers["Location"].rsplit("/", 1)[1]
    assert eager_celery == [("search", "data engineer", "Amsterdam")]
    html = page(client.get(f"/ui/tasks/{task_id}"))
    assert "Done." in html and "See the jobs it found" in html
    assert 'http-equiv="refresh"' not in html  # finished tasks stop refreshing
    listing = page(client.get("/ui/tasks"))
    assert "data engineer in Amsterdam" in listing and "success" in listing


def test_start_tailor_from_job_page(client, eager_celery, make_job):
    job = make_job()
    r = client.post("/ui/tasks/tailor", data={"job_id": job["id"]}, headers=SAME_SITE)
    assert r.status_code == 303
    assert eager_celery == [("tailor", job["id"])]
    assert web.recent_tasks()[0]["job_id"] == job["id"]


def test_failed_task_page(client, eager_celery):
    r = client.post("/ui/tasks/research", data={"company": "Acme"}, headers=SAME_SITE)
    html = page(client.get(r.headers["Location"]))
    assert "The task failed" in html and "boom" in html


def test_task_form_validation(client, eager_celery):
    assert client.post("/ui/tasks/search", data={"query": ""}, headers=SAME_SITE).status_code == 400
    assert client.post("/ui/tasks/nope", data={}, headers=SAME_SITE).status_code == 404
    assert client.post("/ui/tasks/tailor", data={"job_id": "deadbeef"}, headers=SAME_SITE).status_code == 404
    assert eager_celery == []


def test_recent_task_list_is_capped(client, eager_celery):
    for i in range(web.RECENT_TASKS + 5):
        web.record_task({"id": f"{i:08x}-0000-0000-0000-000000000000", "kind": "search", "detail": "", "started": ""})
    assert len(web.recent_tasks()) == web.RECENT_TASKS


# ---------------- security ----------------


@pytest.mark.parametrize(
    "headers",
    [
        {},  # no browser headers at all: fail closed
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},  # a sibling subdomain is not this site
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ],
)
def test_cross_site_form_posts_are_blocked(client, make_job, eager_celery, headers):
    job = make_job()
    assert client.post(f"/ui/jobs/{job['id']}", data={"status": "archived"}, headers=headers).status_code == 403
    assert client.post("/ui/tasks/search", data={"query": "x"}, headers=headers).status_code == 403
    assert storage.get_job(job["id"])["status"] == "found"
    assert eager_celery == []


def test_same_origin_header_without_fetch_metadata_is_allowed(client, make_job):
    job = make_job()
    r = client.post(f"/ui/jobs/{job['id']}", data={"status": "archived"}, headers={"Origin": "http://localhost"})
    assert r.status_code == 303


def test_json_api_still_requires_json(client, make_job):
    job = make_job()
    assert client.patch(f"/jobs/{job['id']}", data="x", headers=SAME_SITE).status_code == 415


def test_web_and_api_share_the_task_rate_limit(eager_celery):
    client = create_app({"TESTING": True, "AUTH_MODE": "none", "TASK_RATE_LIMIT": "2 per hour"}).test_client()
    codes = [
        client.post("/tasks/search", json={"query": "a"}).status_code,
        client.post("/ui/tasks/search", data={"query": "b"}, headers=SAME_SITE).status_code,
        client.post("/ui/tasks/search", data={"query": "c"}, headers=SAME_SITE).status_code,
        client.post("/tasks/search", json={"query": "d"}).status_code,
    ]
    assert codes == [202, 303, 429, 429]


def test_pages_allow_only_own_stylesheet(client):
    csp = client.get("/").headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "style-src 'self'" in csp and "form-action 'self'" in csp
    assert "script-src" not in csp  # no scripts at all
    css = client.get("/static/style.css")
    assert css.status_code == 200 and css.mimetype == "text/css"
    assert client.get("/jobs").headers["Content-Security-Policy"].startswith("default-src 'none'; frame-ancestors")


def test_agent_and_job_text_is_escaped(client, make_job):
    job = make_job(company="<script>alert(1)</script>", url="javascript:alert(document.cookie)")
    html = page(client.get(f"/ui/jobs/{job['id']}"))
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    assert 'href="javascript:' not in html  # shown as text, not a link


def test_safe_href():
    assert web.safe_href("https://example.com/job/1") == "https://example.com/job/1"
    assert web.safe_href("javascript:alert(1)") is None
    assert web.safe_href(" JaVaScRiPt:alert(1)") is None
    assert web.safe_href("data:text/html,x") is None
    assert web.safe_href("https://") is None
    assert web.safe_href(None) is None


def test_pages_need_login_in_proxy_mode(make_job):
    client = create_app({"TESTING": True, "AUTH_MODE": "proxy", "ALLOWED_USERS": "octocat"}).test_client()
    assert client.get("/").status_code == 401
    assert client.get("/static/style.css").status_code == 401
    assert client.get("/", headers={"X-Forwarded-User": "mallory"}).status_code == 403
    html = page(client.get("/", headers={"X-Forwarded-User": "octocat"}))
    assert "octocat" in html and "/oauth2/sign_out" in html


def test_unknown_url_answers_browsers_with_html_and_scripts_with_json(client):
    assert client.get("/nope", headers={"Accept": "text/html,*/*;q=0.8"}).mimetype == "text/html"
    assert client.get("/nope").is_json
