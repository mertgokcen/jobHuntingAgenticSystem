from openpyxl import load_workbook

from jobhunt import config, learning, storage, tracker


def _sheet():
    wb = load_workbook(config.TRACKER_FILE)
    return wb, wb["Applications"]


def _col(ws, header):
    return [c.value for c in ws[1]].index(header) + 1


def test_export_writes_one_row_per_job(make_job):
    make_job()
    make_job(company="Beta")
    _, ws = _sheet()
    assert ws.max_row == 3
    assert ws.cell(2, _col(ws, "Company")).value == "Acme"
    assert ws.cell(2, _col(ws, "Job Function")).value == "Data Engineer"


def test_edit_in_excel_is_imported_and_logged(make_job):
    job = make_job()
    wb, ws = _sheet()
    ws.cell(2, _col(ws, "Status")).value = "archived"
    ws.cell(2, _col(ws, "Decision Reason")).value = "requires fluent Dutch"
    wb.save(config.TRACKER_FILE)
    import os
    import time

    future = time.time() + 5
    os.utime(config.TRACKER_FILE, (future, future))  # workbook newer than jobs.json

    reloaded = storage.get_job(job["id"])
    assert reloaded["status"] == "archived"
    assert reloaded["decision_reason"] == "requires fluent Dutch"
    decisions = learning.load_decisions()
    assert decisions[-1]["decision"] == "skipped"
    assert decisions[-1]["source"] == "excel"


def test_row_added_by_hand_becomes_a_job(make_job):
    make_job()
    jobs = storage.load_jobs()
    wb, ws = _sheet()
    ws.cell(3, _col(ws, "Company")).value = "Manual BV"
    ws.cell(3, _col(ws, "Job Function")).value = "Analyst"
    ws.cell(3, _col(ws, "Applied Date")).value = "2026-03-01"
    wb.save(config.TRACKER_FILE)

    jobs, changed = tracker.import_edits(jobs)
    assert changed
    manual = next(j for j in jobs if j["company"] == "Manual BV")
    assert manual["status"] == "applied"
    assert manual["applied_date"] == "2026-03-01"
    assert manual["source"] == "manual (Excel)"


def test_title_fallback_is_not_an_edit(make_job):
    job = make_job(job_function=None)
    jobs = storage.load_jobs()
    jobs, changed = tracker.import_edits(jobs)
    assert not changed
    assert "job_function" not in next(j for j in jobs if j["id"] == job["id"])


def test_as_date_parses_strings():
    assert str(tracker._as_date("2026-02-03T10:00:00")) == "2026-02-03"
    assert tracker._as_date("not a date") is None
    assert tracker._as_date(None) is None
