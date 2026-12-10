import json
import threading
from datetime import date

from jobhunt import config, storage


def test_save_and_get_job(make_job):
    job = make_job()
    assert len(job["id"]) == 8
    assert job["status"] == "found"
    assert storage.get_job(job["id"])["company"] == "Acme"
    assert json.loads(config.JOBS_FILE.read_text())[0]["id"] == job["id"]
    assert config.TRACKER_FILE.exists()


def test_save_job_dedupes_by_url(make_job):
    a = make_job(url="https://example.com/x")
    b = make_job(url="https://example.com/x", title="Other")
    assert a["id"] == b["id"]
    assert len(storage.load_jobs()) == 1


def test_save_job_drops_empty_fields(make_job):
    job = make_job(salary="", notes=None)
    assert "salary" not in job and "notes" not in job


def test_update_job_fills_applied_date(make_job):
    job = make_job()
    updated = storage.update_job(job["id"], status="applied")
    assert updated["applied_date"] == date.today().isoformat()
    assert "updated_at" in updated


def test_update_job_keeps_given_date_and_ignores_none(make_job):
    job = make_job(notes="keep me")
    updated = storage.update_job(job["id"], status="applied", applied_date="2026-01-02", notes=None)
    assert updated["applied_date"] == "2026-01-02"
    assert updated["notes"] == "keep me"


def test_update_unknown_job_returns_none():
    assert storage.update_job("nope", status="applied") is None


def test_add_job_document_appends(make_job):
    job = make_job()
    storage.add_job_document(job["id"], "/a.md")
    storage.add_job_document(job["id"], "/b.md")
    assert storage.get_job(job["id"])["documents"] == ["/a.md", "/b.md"]


def test_parallel_writers_do_not_lose_jobs():
    """The data lock makes concurrent read-modify-write safe."""
    errors = []

    def worker(n):
        try:
            for i in range(5):
                storage.save_job({"title": "T", "company": "C", "url": f"https://e.com/{n}/{i}"})
        except Exception as e:  # pragma: no cover - surfaced below
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(storage.load_jobs()) == 20


def test_safe_name_and_tailored_dir():
    assert storage.safe_name("Backend / API Engineer") == "Backend_API_Engineer"
    assert storage.safe_name("R&D") == "RandD"
    assert storage.safe_name("///") == "Unknown"
    d = storage.tailored_dir({"company": "ASML", "job_function": "Data Engineer"})
    assert d == config.TAILORED_DIR / "ASML" / "Data_Engineer"


def test_find_base_resume_prefers_name_then_generic():
    for name in ("Resume_Data.docx", "Resume_Generic.docx", "notes.txt"):
        (config.RESUME_DIR / name).write_text("x")
    assert storage.find_base_resume("data").name == "Resume_Data.docx"
    assert storage.find_base_resume(None).name == "Resume_Generic.docx"
    assert storage.find_base_resume("missing").name == "Resume_Generic.docx"


def test_list_base_resumes_skips_temp_files_and_missing_dir():
    (config.RESUME_DIR / "~$lock.docx").write_text("x")
    (config.RESUME_DIR / "cv.md").write_text("x")
    assert [p.name for p in storage.list_base_resumes()] == ["cv.md"]
    import shutil

    shutil.rmtree(config.RESUME_DIR)
    assert storage.list_base_resumes() == []


def test_resolve_data_path_rebases_container_paths():
    target = config.TAILORED_DIR / "Acme" / "Data_Engineer" / "Resume.docx"
    target.parent.mkdir(parents=True)
    target.write_text("x")
    assert storage.resolve_data_path("/app/data/resume/tailored/Acme/Data_Engineer/Resume.docx") == target.resolve()
    assert storage.resolve_data_path(str(target)) == target.resolve()


def test_resolve_data_path_rejects_outside_paths():
    assert storage.resolve_data_path("/etc/passwd") is None
    assert storage.resolve_data_path("/x/resume/tailored/../../../etc/passwd") is None
    assert storage.resolve_data_path(None) is None


def test_save_output_writes_markdown():
    path = storage.save_output("Acme Data", "company research", "# Brief")
    assert path.parent == config.OUTPUT_DIR / "acme-data"
    assert path.read_text() == "# Brief"
