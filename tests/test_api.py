import pytest

from jobhunt import config, learning, storage
from jobhunt.api import create_app


@pytest.fixture
def app():
    return create_app({"TESTING": True})


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def eager_celery(monkeypatch):
    """Run tasks inline with an in-memory result store, and fake the agent work."""
    from jobhunt import runner, worker

    worker.celery_app.conf.update(
        task_always_eager=True,
        task_eager_propagates=False,
        task_store_eager_result=True,
        result_backend="cache+memory://",
        broker_url="memory://",
    )
    worker.celery_app.__dict__.pop("backend", None)  # drop the cached Redis backend
    worker.celery_app._local.__dict__.pop("backend", None)
    calls = []

    async def fake_search(query, location=None, notes=None, log_label=None):
        calls.append(("search", query, location))
        return {"runs": [], "cost_usd": 0.1, "is_error": False}

    async def fake_prepare(job_id, log_label=None):
        calls.append(("tailor", job_id))
        return {"runs": [], "cost_usd": 0.2, "is_error": False}

    async def failing_research(company, job_id=None, log_label=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(runner, "search_jobs", fake_search)
    monkeypatch.setattr(runner, "prepare_application", fake_prepare)
    monkeypatch.setattr(runner, "research_company", failing_research)
    return calls


def test_health(client):
    assert client.get("/health").json == {"status": "ok"}


def test_list_and_filter_jobs(client, make_job):
    a = make_job()
    make_job(company="Beta")
    storage.update_job(a["id"], status="applied")
    assert client.get("/jobs").json["count"] == 2
    applied = client.get("/jobs?status=applied").json
    assert [j["id"] for j in applied["jobs"]] == [a["id"]]
    assert client.get("/jobs?status=bogus").status_code == 400


def test_get_job_and_404(client, make_job):
    job = make_job()
    assert client.get(f"/jobs/{job['id']}").json["company"] == "Acme"
    r = client.get("/jobs/missing")
    assert r.status_code == 404 and r.json["error"] == "Not Found"


def test_patch_status_records_decision(client, make_job):
    job = make_job()
    r = client.patch(f"/jobs/{job['id']}", json={"status": "archived", "reason": "needs Dutch"})
    assert r.status_code == 200
    assert r.json["status"] == "archived" and r.json["decision_reason"] == "needs Dutch"
    last = learning.load_decisions()[-1]
    assert (last["decision"], last["reasons"], last["source"]) == ("skipped", "needs Dutch", "api")


def test_patch_reason_only_is_feedback(client, make_job):
    job = make_job()
    client.patch(f"/jobs/{job['id']}", json={"reason": "love their stack"})
    assert learning.load_decisions()[-1]["decision"] == "feedback"


def test_patch_validation(client, make_job):
    job = make_job()
    assert client.patch(f"/jobs/{job['id']}", json={"status": "hired"}).status_code == 400
    assert client.patch(f"/jobs/{job['id']}", json={"applied_date": "03/01/2026"}).status_code == 400
    assert client.patch(f"/jobs/{job['id']}", json={"unknown": 1}).status_code == 400
    assert client.patch(f"/jobs/{job['id']}", data="not json").status_code == 400
    assert client.patch("/jobs/missing", json={"status": "applied"}).status_code == 404


def test_download_document(client, make_job):
    job = make_job()
    doc = config.TAILORED_DIR / "Acme" / "Data_Engineer" / "Resume.docx"
    doc.parent.mkdir(parents=True)
    doc.write_bytes(b"PK fake docx")
    storage.update_job(job["id"], resume_path="/app/data/resume/tailored/Acme/Data_Engineer/Resume.docx")

    r = client.get(f"/jobs/{job['id']}/documents/resume")
    assert r.status_code == 200 and r.data == b"PK fake docx"
    assert "attachment" in r.headers["Content-Disposition"]
    assert client.get(f"/jobs/{job['id']}/documents/letter").status_code == 404
    assert client.get(f"/jobs/{job['id']}/documents/other").status_code == 404


def test_download_refuses_paths_outside_data(client, make_job):
    job = make_job()
    storage.update_job(job["id"], resume_path="/etc/hosts")
    assert client.get(f"/jobs/{job['id']}/documents/resume").status_code == 404


def test_followups(client):
    from jobhunt import followups

    followups.add_question("Relocation OK?")
    assert client.get("/followups").json["open_questions"][0]["id"] == "Q1"


def test_api_key_required_when_configured(make_job):
    client = create_app({"TESTING": True, "API_KEY": "s3cret"}).test_client()
    assert client.get("/health").status_code == 200  # health stays open for container checks
    assert client.get("/jobs").status_code == 401
    assert client.get("/jobs", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/jobs", headers={"X-API-Key": "s3cret"}).status_code == 200


def test_search_task_runs_and_reports(client, eager_celery):
    r = client.post("/tasks/search", json={"query": "data engineer", "location": "Utrecht"})
    assert r.status_code == 202
    assert r.headers["Location"] == r.json["status_url"]
    assert eager_celery == [("search", "data engineer", "Utrecht")]
    status = client.get(r.json["status_url"]).json
    assert status["state"] == "SUCCESS" and status["result"]["cost_usd"] == 0.1


def test_tailor_task_validates_job(client, eager_celery, make_job):
    assert client.post("/tasks/tailor", json={"job_id": "missing"}).status_code == 404
    assert client.post("/tasks/tailor", json={}).status_code == 400
    job = make_job()
    assert client.post("/tasks/tailor", json={"job_id": job["id"]}).status_code == 202
    assert eager_celery == [("tailor", job["id"])]


def test_failed_task_reports_error(client, eager_celery):
    r = client.post("/tasks/research", json={"company": "Acme"})
    status = client.get(r.json["status_url"]).json
    assert status["state"] == "FAILURE" and "boom" in status["error"]


def test_task_input_validation(client, eager_celery):
    assert client.post("/tasks/search", json={"query": "  "}).status_code == 400
    assert client.post("/tasks/research", json={"company": "Acme", "job_id": "missing"}).status_code == 404
    assert client.post("/tasks/unknown", json={}).status_code == 404
