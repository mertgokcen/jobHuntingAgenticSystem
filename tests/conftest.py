"""Point every path at a throwaway folder BEFORE jobhunt is imported, so tests never touch real data."""

import os
import shutil
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="jobhunt-tests-"))
os.environ["JOBHUNT_DATA_DIR"] = str(_TMP / "data")
os.environ["JOBHUNT_OUTPUT_DIR"] = str(_TMP / "output")
os.environ["JOBHUNT_LOG_DIR"] = str(_TMP / "logs")
os.environ.pop("JOBHUNT_API_KEY", None)

import pytest  # noqa: E402

from jobhunt import config  # noqa: E402


@pytest.fixture(autouse=True)
def clean_data_dirs():
    """Every test starts with empty data/output/log folders."""
    for d in (config.DATA_DIR, config.OUTPUT_DIR, config.LOG_DIR):
        shutil.rmtree(d, ignore_errors=True)
    config.ensure_dirs()
    yield


# Hostnames the fake resolver maps to private addresses; everything else resolves to a public one.
FAKE_DNS = {"internal.test": "10.0.0.5", "metadata.test": "169.254.169.254", "rebind.test": "127.0.0.1"}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """The outbound URL guard resolves hostnames; tests must not depend on real DNS."""
    from jobhunt import security

    monkeypatch.setattr(security, "resolve", lambda host, port: [FAKE_DNS.get(host, "93.184.216.34")])


@pytest.fixture(autouse=True)
def no_secret_files(monkeypatch, tmp_path):
    """Point the secrets folder at an empty temp dir so a developer's real /run/secrets never leaks in."""
    from jobhunt import security

    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    monkeypatch.setattr(security, "SECRETS_DIR", secrets_dir)
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "REDIS_PASSWORD", "REDIS_URL", "JOBHUNT_AUTH"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(f"{name}_FILE", raising=False)
    return secrets_dir


@pytest.fixture
def make_job():
    from jobhunt import storage

    def _make(**overrides):
        job = {
            "title": "Senior Data Engineer (m/f/d)",
            "job_function": "Data Engineer",
            "company": "Acme",
            "url": f"https://example.com/jobs/{len(storage.load_jobs()) + 1}",
            "location": "Amsterdam",
            "fit_score": 80,
        }
        job.update(overrides)
        return storage.save_job(job)

    return _make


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


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)
