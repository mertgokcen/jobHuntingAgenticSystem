"""Runner tests with the SDK client faked: CI never talks to Claude."""

import asyncio
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from jobhunt import config, runner, storage
from jobhunt.agents import SUBAGENTS


def test_subagent_options_use_definition():
    opts = runner.subagent_options("job-finder")
    d = SUBAGENTS["job-finder"]
    assert opts.model == d.model  # the cheaper search model
    assert opts.system_prompt == d.prompt
    assert opts.allowed_tools == d.tools
    assert set(opts.tools) == {"WebSearch", "WebFetch"}
    assert opts.permission_mode == "dontAsk"
    assert opts.max_budget_usd == runner.TASK_BUDGET_USD


def test_inherit_model_resolves_to_main_model():
    assert runner.subagent_options("resume-tailor").model == config.MODEL


class FakeClient:
    """Stands in for ClaudeSDKClient; records prompts and replays canned messages."""

    prompts: list[tuple[str, str]] = []
    on_query = None

    def __init__(self, options):
        self.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def query(self, prompt):
        FakeClient.prompts.append((self.options.system_prompt[:30], prompt))
        if FakeClient.on_query:
            FakeClient.on_query(self.options, prompt)

    async def receive_response(self):
        yield AssistantMessage(content=[TextBlock(text="working on it")], model="m", parent_tool_use_id=None)
        yield ResultMessage(
            subtype="success",
            duration_ms=1500,
            duration_api_ms=1000,
            is_error=False,
            num_turns=3,
            session_id="s1",
            total_cost_usd=0.25,
            result="All done.",
        )


@pytest.fixture
def fake_sdk(monkeypatch):
    FakeClient.prompts = []
    FakeClient.on_query = None
    monkeypatch.setattr(runner, "ClaudeSDKClient", FakeClient)
    return FakeClient


def test_run_subagent_collects_result_and_logs(fake_sdk):
    res = asyncio.run(runner.run_subagent("company-researcher", "Research Acme", log_label="t1"))
    assert res.text == "All done."
    assert res.cost_usd == 0.25 and res.num_turns == 3 and not res.is_error
    assert "_t1" in res.log_path
    log = Path(res.log_path).read_text()
    assert "Research Acme" in log and "Session summary" in log


def test_unknown_agent_rejected():
    with pytest.raises(ValueError):
        asyncio.run(runner.run_subagent("nope", "x"))


def test_prepare_application_runs_both_writers_and_shortlists(fake_sdk, make_job):
    job = make_job()

    def writer_saves_file(options, prompt):  # simulate the tools the writers would call
        field = "resume_path" if "resume writer" in options.system_prompt else "letter_path"
        storage.update_job(job["id"], **{field: f"/tmp/{field}.docx"})

    fake_sdk.on_query = writer_saves_file
    out = asyncio.run(runner.prepare_application(job["id"], log_label="t2"))
    assert len(out["runs"]) == 2
    assert out["cost_usd"] == 0.5
    assert out["resume_path"] == "/tmp/resume_path.docx"
    assert out["letter_path"] == "/tmp/letter_path.docx"
    assert storage.get_job(job["id"])["status"] == "shortlisted"
    assert all(job["id"] in p for _, p in fake_sdk.prompts)


def test_prepare_application_keeps_later_status(fake_sdk, make_job):
    job = make_job()
    storage.update_job(job["id"], status="applied")
    asyncio.run(runner.prepare_application(job["id"]))
    assert storage.get_job(job["id"])["status"] == "applied"


def test_prepare_application_unknown_job():
    with pytest.raises(ValueError):
        asyncio.run(runner.prepare_application("missing"))
