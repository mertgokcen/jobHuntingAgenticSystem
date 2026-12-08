"""Paths and model settings. Override the model with JOBHUNT_MODEL."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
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
OUTPUT_DIR = ROOT / "output"

MODEL = os.environ.get("JOBHUNT_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("JOBHUNT_EFFORT", "high")
# The job finder does high-volume search/triage; a cheaper model fits and saves most of the usage.
SEARCH_MODEL = os.environ.get("JOBHUNT_SEARCH_MODEL", "claude-sonnet-5-5")
SEARCH_EFFORT = os.environ.get("JOBHUNT_SEARCH_EFFORT", "medium")

for d in (DATA_DIR, RESUME_DIR, TAILORED_DIR, OUTPUT_DIR):
    d.mkdir(parents=True, exist_ok=True)
