"""Security controls: secrets, the agents' Read guard, and the outbound URL (SSRF) guard."""

import asyncio
import os

import httpx
import pytest
import respx

from jobhunt import config, security, tools

# ---------------- secrets ----------------


def test_secret_prefers_file_env_then_secrets_dir_then_env(no_secret_files, monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    assert security.secret("ANTHROPIC_API_KEY") == "from-env"

    (no_secret_files / "anthropic_api_key").write_text("from-secrets-dir\n")
    assert security.secret("ANTHROPIC_API_KEY") == "from-secrets-dir"

    explicit = tmp_path / "explicit"
    explicit.write_text("from-file-env")
    monkeypatch.setenv("ANTHROPIC_API_KEY_FILE", str(explicit))
    assert security.secret("ANTHROPIC_API_KEY") == "from-file-env"


def test_empty_secret_file_counts_as_unset(no_secret_files):
    (no_secret_files / "anthropic_api_key").write_text("  \n")
    assert security.secret("ANTHROPIC_API_KEY") is None
    assert security.claude_env() == {}


def test_claude_env_only_contains_set_credentials(no_secret_files):
    (no_secret_files / "claude_code_oauth_token").write_text("tok")
    assert security.claude_env() == {"CLAUDE_CODE_OAUTH_TOKEN": "tok"}


def test_redis_url_gets_password_from_secret(no_secret_files, monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    assert security.redis_url() == "redis://redis:6379/0"
    (no_secret_files / "redis_password").write_text("p@ss/word")
    assert security.redis_url() == "redis://:p%40ss%2Fword@redis:6379/0"
    monkeypatch.setenv("REDIS_URL", "redis://:explicit@redis:6379/0")
    assert security.redis_url() == "redis://:explicit@redis:6379/0"  # an explicit password wins


# ---------------- Read guard ----------------


def test_read_allowed_inside_data_and_output():
    assert security.read_allowed(str(config.DATA_DIR / "profile.md"))
    assert security.read_allowed(str(config.OUTPUT_DIR / "acme" / "brief.md"))


@pytest.mark.parametrize(
    "path",
    ["/etc/passwd", "~/.ssh/id_rsa", "/proc/self/environ", "/run/secrets/anthropic_api_key", ".env", "", "a\x00b"],
)
def test_read_denied_outside(path):
    assert not security.read_allowed(path)


def test_read_denied_for_traversal_and_symlink_escape(tmp_path):
    assert not security.read_allowed(str(config.DATA_DIR / ".." / ".." / "etc" / "passwd"))
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    link = config.DATA_DIR / "innocent.md"
    os.symlink(outside, link)
    assert not security.read_allowed(str(link))


def _hook(tool, **tool_input):
    return asyncio.run(security.guard_tool_use({"tool_name": tool, "tool_input": tool_input}, "id", None))


def test_hook_denies_read_outside_and_allows_inside():
    denied = _hook("Read", file_path="/proc/self/environ")
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _hook("Read", file_path=str(config.DATA_DIR / "profile.md")) == {}


def test_hook_blocks_webfetch_to_internal_addresses():
    for url in (
        "http://169.254.169.254/latest/meta-data",
        "http://rebind.test:6379",
        "http://internal.test/",
        "file:///etc",
    ):
        assert _hook("WebFetch", url=url, prompt="x")["hookSpecificOutput"]["permissionDecision"] == "deny", url
    assert _hook("WebFetch", url="https://careers.example.com/job/1", prompt="x") == {}


def test_hook_ignores_other_tools():
    assert _hook("WebSearch", query="python jobs") == {}


# ---------------- URL guard ----------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost.:8000/",  # fake resolver maps unknown names to public, so use literal IPs below
        "http://10.1.2.3/",
        "http://192.168.1.1/",
        "http://172.17.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://169.254.169.254/",
        "http://0.0.0.0/",
        "http://internal.test/",
        "http://metadata.test/",
        "ftp://example.com/",
        "file:///etc/passwd",
        "http://user:pw@example.com/",
        "http:///nohost",
        "http://example.com:99999/",
    ],
)
def test_check_url_rejects(url, monkeypatch):
    if url.startswith("http://localhost"):
        monkeypatch.setattr(security, "resolve", lambda h, p: ["127.0.0.1"])
    with pytest.raises(security.UnsafeURLError):
        security.check_url(url)


def test_check_url_rejects_if_any_address_is_private(monkeypatch):
    monkeypatch.setattr(security, "resolve", lambda h, p: ["93.184.216.34", "10.0.0.1"])
    with pytest.raises(security.UnsafeURLError):
        security.check_url("https://mixed.example/")


def test_check_url_accepts_public():
    security.check_url("https://boards-api.greenhouse.io/v1/boards/x/jobs")
    security.check_url("http://93.184.216.34/")


@respx.mock
def test_safe_client_blocks_redirect_to_internal_address():
    respx.get("https://jobs.example.com/posting").respond(302, headers={"Location": "http://169.254.169.254/latest"})
    target = respx.get("http://169.254.169.254/latest").respond(200, text="SECRET")

    async def go():
        async with security.safe_async_client(follow_redirects=True) as c:
            await c.get("https://jobs.example.com/posting")

    with pytest.raises(httpx.RequestError, match="blocked outbound request"):
        asyncio.run(go())
    assert not target.called


@respx.mock
def test_workday_tenant_cannot_smuggle_another_host():
    """A model-chosen ATS tenant like '169.254.169.254/x?' must not turn into a request to that host."""
    from jobhunt import companies

    route = respx.route().respond(200, json={"jobPostings": [], "total": 0})
    company = {
        "name": "Evil",
        "ats": {"type": "workday", "tenant": "169.254.169.254/latest?", "wd": "wd1", "site": "s"},
    }

    async def go():
        async with security.safe_async_client() as c:
            return await companies.fetch_company_jobs(c, company, "", False, 5)

    res = asyncio.run(go())
    assert "error" in res
    assert not route.called


@respx.mock
def test_fetch_job_posting_reports_blocked_url_without_logging_an_issue():
    from jobhunt import followups

    out = asyncio.run(tools.fetch_job_posting.handler({"url": "http://10.0.0.8/admin"}))
    assert out["is_error"]
    assert "Only public job posting URLs" in out["content"][0]["text"]
    assert followups.open_issues() == []
