from jobhunt import config, followups


def test_add_question_dedupes_and_renders():
    job = {"id": "abc12345", "company": "Acme", "job_function": "Data Engineer"}
    q1 = followups.add_question("On-call OK?", "posting mentions on-call", "job-finder", job, "assumed yes")
    q2 = followups.add_question("on-call ok? ", agent="other", job=job)
    assert q1["id"] == q2["id"] == "Q1"
    md = (config.DATA_DIR / "open_questions.md").read_text()
    assert "Q1 · On-call OK?" in md
    assert "Acme · Data Engineer (job abc12345)" in md


def test_answer_question_closes_it():
    followups.add_question("Travel OK?")
    answered = followups.answer_question("q1", "yes")
    assert answered["status"] == "answered"
    assert followups.open_questions() == []
    assert followups.answer_question("Q9", "x") is None


def test_issues_merge_per_site_and_reopen():
    a = followups.add_site_failure("blocked_or_login_wall", "https://ing.com/a", "HTTP 403", "system")
    b = followups.add_site_failure("blocked_or_login_wall", "https://ing.com/b", "HTTP 403", "system")
    assert a["id"] == b["id"]
    assert b["occurrences"] == 2
    assert b["examples"] == ["https://ing.com/a", "https://ing.com/b"]

    followups.close_issue(a["id"], "checked")
    assert followups.open_issues() == []
    followups.add_site_failure("blocked_or_login_wall", "https://ing.com/c", "HTTP 403", "system")
    assert len(followups.open_issues()) == 1  # happened again -> reopened


def test_unknown_issue_kind_becomes_other():
    assert followups.add_issue("weird", "something")["kind"] == "other"


def test_ensure_files_creates_markdown():
    followups.ensure_files()
    assert (config.DATA_DIR / "open_questions.md").exists()
    assert (config.DATA_DIR / "issues_to_check.md").exists()
