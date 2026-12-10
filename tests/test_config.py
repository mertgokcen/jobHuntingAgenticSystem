from jobhunt import config


def test_paths_follow_environment():
    assert "jobhunt-tests-" in str(config.DATA_DIR)
    assert config.JOBS_FILE.parent == config.DATA_DIR
    assert config.TAILORED_DIR == config.DATA_DIR / "resume" / "tailored"


def test_ensure_dirs_creates_folders():
    import shutil

    shutil.rmtree(config.DATA_DIR)
    config.ensure_dirs()
    assert config.TAILORED_DIR.is_dir()
    assert config.OUTPUT_DIR.is_dir()
