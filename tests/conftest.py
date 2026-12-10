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


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)
