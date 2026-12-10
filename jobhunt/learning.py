"""Learning loop: log the user's decisions (and why), and keep a living summary of learned preferences.

- data/decisions.jsonl         append-only log of every decision with reasons and a job snapshot
- data/learned_preferences.md  the coach's current understanding, rewritten during reflection
- data/learned_history/        previous versions of learned_preferences.md
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .config import DECISIONS_FILE, LEARNED_FILE, LEARNED_HISTORY_DIR, LEARNING_STATE_FILE
from .locking import locked

DECISIONS = [
    "applied",  # user applied
    "skipped",  # user decided not to apply to a found/suggested job
    "not_interested",  # feedback on a suggestion or a whole category ("no consulting roles")
    "withdrew",  # pulled out of a process
    "interview",  # got an interview invite (outcome)
    "rejected",  # company rejected the user (outcome)
    "offer",  # got an offer (outcome)
    "accepted_offer",
    "declined_offer",
    "feedback",  # any other preference statement ("I'd rather not commute to Amsterdam daily")
]
# Tracker status implied by a decision.
STATUS_FOR = {
    "applied": "applied",
    "skipped": "archived",
    "not_interested": "archived",
    "withdrew": "archived",
    "interview": "interviewing",
    "rejected": "rejected",
    "offer": "offer",
    "accepted_offer": "offer",
    "declined_offer": "archived",
}
REFLECT_EVERY = 3  # decisions between automatic reflection prompts

SNAPSHOT_FIELDS = (
    "company",
    "job_function",
    "title",
    "location",
    "fit_score",
    "salary",
    "source",
    "url",
    "resume_path",
)

LEARNED_TEMPLATE = """# Learned Preferences
_Maintained by the career coach from your decisions. Your explicit profile (profile.md) always wins over this file._

## Dealbreakers (hard filters)
- (none learned yet)

## Strong attractors
- (none learned yet)

## Soft preferences
- (none learned yet)

## What has worked (outcomes)
- (no outcomes yet)

## Open questions to ask the user
- (none)
"""


def _state() -> dict[str, Any]:
    return json.loads(LEARNING_STATE_FILE.read_text()) if LEARNING_STATE_FILE.exists() else {"reflected_at_count": 0}


def _save_state(state: dict[str, Any]) -> None:
    LEARNING_STATE_FILE.write_text(json.dumps(state, indent=2))


def load_decisions(limit: int | None = None) -> list[dict[str, Any]]:
    if not DECISIONS_FILE.exists():
        return []
    rows = [json.loads(line) for line in DECISIONS_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows[-limit:] if limit else rows


def pending_reflection() -> int:
    return len(load_decisions()) - _state().get("reflected_at_count", 0)


@locked
def record_decision(
    decision: str,
    reasons: str,
    job: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    source: str = "chat",
) -> dict[str, Any]:
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "decision": decision,
        "reasons": reasons.strip() or "no reason given",
        "tags": tags or [],
        "source": source,
    }
    if job:
        entry["job_id"] = job.get("id")
        entry["job"] = {k: job[k] for k in SNAPSHOT_FIELDS if job.get(k) not in (None, "")}
    with DECISIONS_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def read_learned() -> str:
    return LEARNED_FILE.read_text(encoding="utf-8") if LEARNED_FILE.exists() else ""


@locked
def write_learned(content: str, change_summary: str) -> None:
    if LEARNED_FILE.exists():
        LEARNED_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        (LEARNED_HISTORY_DIR / f"learned_preferences-{stamp}.md").write_text(read_learned(), encoding="utf-8")
    LEARNED_FILE.write_text(content.rstrip() + "\n", encoding="utf-8")
    state = _state()
    state["reflected_at_count"] = len(load_decisions())
    state.setdefault("changes", []).append(
        {"ts": datetime.now().isoformat(timespec="seconds"), "summary": change_summary}
    )
    state["changes"] = state["changes"][-50:]
    _save_state(state)


@locked
def ensure_learned_file() -> None:
    if not LEARNED_FILE.exists():
        LEARNED_FILE.write_text(LEARNED_TEMPLATE, encoding="utf-8")


def decision_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for d in load_decisions():
        counts[d["decision"]] = counts.get(d["decision"], 0) + 1
    return counts
