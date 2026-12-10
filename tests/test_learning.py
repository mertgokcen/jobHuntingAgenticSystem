from jobhunt import config, learning


def test_record_decision_snapshots_job():
    job = {"id": "j1", "company": "Acme", "title": "DE", "description": "long text not kept", "fit_score": 70}
    entry = learning.record_decision("skipped", "  too far  ", job, ["commute"])
    assert entry["reasons"] == "too far"
    assert entry["job"] == {"company": "Acme", "title": "DE", "fit_score": 70}
    assert learning.load_decisions() == [entry]


def test_counts_and_pending_reflection():
    for d in ("applied", "skipped", "skipped"):
        learning.record_decision(d, "r")
    assert learning.decision_counts() == {"applied": 1, "skipped": 2}
    assert learning.pending_reflection() == 3
    learning.write_learned("# Learned\n- x", "first")
    assert learning.pending_reflection() == 0


def test_write_learned_keeps_history():
    learning.ensure_learned_file()
    learning.write_learned("# v2", "update")
    assert learning.read_learned() == "# v2\n"
    history = list(config.LEARNED_HISTORY_DIR.glob("*.md"))
    assert len(history) == 1
    assert "Learned Preferences" in history[0].read_text()
