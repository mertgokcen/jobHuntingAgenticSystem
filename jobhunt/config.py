"""Paths and model settings.

Environment overrides:
  JOBHUNT_DATA_DIR / JOBHUNT_OUTPUT_DIR / JOBHUNT_LOG_DIR   where state, outputs and session logs live
  JOBHUNT_MODEL / JOBHUNT_EFFORT                            coach, writers and interviewers
  JOBHUNT_SEARCH_MODEL / JOBHUNT_SEARCH_EFFORT              job finder
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _dir(env: str, default: Path) -> Path:
    value = os.environ.get(env)
    return Path(value).expanduser().resolve() if value else default


DATA_DIR = _dir("JOBHUNT_DATA_DIR", ROOT / "data")
OUTPUT_DIR = _dir("JOBHUNT_OUTPUT_DIR", ROOT / "output")
LOG_DIR = _dir("JOBHUNT_LOG_DIR", ROOT / "logs")

RESUME_DIR = DATA_DIR / "resume"
TAILORED_DIR = RESUME_DIR / "tailored"
TRACKER_FILE = DATA_DIR / "job_applications.xlsx"
PROFILE_FILE = DATA_DIR / "profile.md"
JOBS_FILE = DATA_DIR / "jobs.json"
COMPANIES_FILE = DATA_DIR / "target_companies.json"
DECISIONS_FILE = DATA_DIR / "decisions.jsonl"
LEARNED_FILE = DATA_DIR / "learned_preferences.md"
LEARNED_HISTORY_DIR = DATA_DIR / "learned_history"
LEARNING_STATE_FILE = DATA_DIR / "learning_state.json"
LOCK_FILE = DATA_DIR / ".jobhunt.lock"

MODEL = os.environ.get("JOBHUNT_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("JOBHUNT_EFFORT", "high")
# The job finder does high-volume search/triage; a cheaper model fits and saves most of the usage.
SEARCH_MODEL = os.environ.get("JOBHUNT_SEARCH_MODEL", "claude-sonnet-5-5")
SEARCH_EFFORT = os.environ.get("JOBHUNT_SEARCH_EFFORT", "medium")


def ensure_dirs() -> None:
    """Create the data/output folders. Called by each entry point (CLI, API, worker), not on import."""
    for d in (DATA_DIR, RESUME_DIR, TAILORED_DIR, OUTPUT_DIR):
        d.mkdir(parents=True, exist_ok=True)
