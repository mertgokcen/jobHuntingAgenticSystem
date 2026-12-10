"""Run one specialist subagent headless, without the coach in between.

Used by the Celery worker (and usable from scripts). The interactive coach and the mock interviews stay in the CLI:
they need a person answering turn by turn.

Each run gets its own session log in logs/ and a spending cap (JOBHUNT_TASK_BUDGET_USD, default $5).
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import asdict, dataclass
from typing import Any

from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock

from . import storage
from .agents import SUBAGENTS
from .config import EFFORT, MODEL, ROOT
from .security import agent_hooks, claude_env
from .session_log import SessionLog
from .tools import SERVER_NAME, jobhunt_server

TASK_BUDGET_USD = float(os.environ.get("JOBHUNT_TASK_BUDGET_USD", "5"))
TASK_MAX_TURNS = int(os.environ.get("JOBHUNT_TASK_MAX_TURNS", "60"))


@dataclass
class RunResult:
    agent: str
    text: str
    is_error: bool
    cost_usd: float
    num_turns: int
    duration_s: float
    session_id: str | None = None
    log_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def subagent_options(name: str) -> ClaudeAgentOptions:
    """The subagent's own definition (prompt, tools, model) as top-level session options."""
    d = SUBAGENTS[name]
    tools = d.tools or []
    builtins = [x for x in tools if not x.startswith("mcp__")]
    return ClaudeAgentOptions(
        model=MODEL if d.model in (None, "inherit") else d.model,
        effort=d.effort or EFFORT,
        system_prompt=d.prompt,
        tools=builtins,  # built-ins it may use; jobhunt MCP tools come from the server below
        allowed_tools=tools,
        permission_mode="dontAsk",  # anything not allowed is denied, never prompts (there is nobody to answer)
        mcp_servers={SERVER_NAME: jobhunt_server},
        cwd=str(ROOT),
        setting_sources=[],
        max_budget_usd=TASK_BUDGET_USD,
        max_turns=TASK_MAX_TURNS,
        env=claude_env(),  # credentials from secret files go to the Claude Code process only
        hooks=agent_hooks(),  # Read limited to data folders, WebFetch to public addresses
    )


async def run_subagent(name: str, prompt: str, log_label: str | None = None) -> RunResult:
    if name not in SUBAGENTS:
        raise ValueError(f"unknown agent {name!r}; choose from {sorted(SUBAGENTS)}")
    log = SessionLog(label=log_label)
    log.section(f"Headless run · {name}")
    log.user(prompt)
    texts: list[str] = []
    result: ResultMessage | None = None
    try:
        async with ClaudeSDKClient(options=subagent_options(name)) as client:
            await client.query(prompt)
            async for msg in client.receive_response():
                log.message(msg, name)
                if isinstance(msg, AssistantMessage) and msg.parent_tool_use_id is None:
                    texts.extend(b.text for b in msg.content if isinstance(b, TextBlock) and b.text.strip())
                elif isinstance(msg, ResultMessage):
                    result = msg
    finally:
        log.close()
    return RunResult(
        agent=name,
        text=(result.result if result and result.result else "\n\n".join(texts)).strip(),
        is_error=result is None or result.is_error,
        cost_usd=round((result.total_cost_usd or 0.0) if result else 0.0, 4),
        num_turns=result.num_turns if result else 0,
        duration_s=round(result.duration_ms / 1000, 1) if result else 0.0,
        session_id=result.session_id if result else None,
        log_path=str(log.path),
    )


# ---------------------------------------------------------------------------
# The three jobs the API exposes. Prompts carry everything the agent needs: it can't see any conversation.
# ---------------------------------------------------------------------------


async def search_jobs(
    query: str, location: str | None = None, notes: str | None = None, log_label: str | None = None
) -> dict:
    prompt = (
        f"Search for jobs matching: {query}."
        + (f" Location: {location}." if location else "")
        + (f" Extra instructions from the user: {notes}" if notes else "")
        + " This is one focused search. Save the jobs that fit and report the ranked table."
    )
    res = await run_subagent("job-finder", prompt, log_label)
    return {"runs": [res.to_dict()], "cost_usd": res.cost_usd, "is_error": res.is_error}


async def research_company(company: str, job_id: str | None = None, log_label: str | None = None) -> dict:
    if job_id and not storage.get_job(job_id):
        raise ValueError(f"no saved job with id {job_id}")
    prompt = f"Research the company {company}." + (
        f" The saved job id is {job_id}; tailor the brief to that role." if job_id else ""
    )
    res = await run_subagent("company-researcher", prompt, log_label)
    return {"runs": [res.to_dict()], "cost_usd": res.cost_usd, "is_error": res.is_error}


async def prepare_application(job_id: str, log_label: str | None = None) -> dict:
    """Tailored resume and motivation letter in parallel, then mark the job shortlisted (as the coach does)."""
    job = storage.get_job(job_id)
    if not job:
        raise ValueError(f"no saved job with id {job_id}")
    about = f"job id {job_id} ({job.get('job_function') or job.get('title')} at {job.get('company')}, {job.get('url') or 'no URL'})"
    resume, letter = await asyncio.gather(
        run_subagent(
            "resume-tailor", f"Write the tailored resume for {about}.", f"{log_label}_resume" if log_label else None
        ),
        run_subagent(
            "motivation-letter-writer",
            f"Write the motivation letter for {about}.",
            f"{log_label}_letter" if log_label else None,
        ),
    )
    job = storage.get_job(job_id) or job
    if job.get("status") == "found":
        job = storage.update_job(job_id, status="shortlisted") or job
    return {
        "runs": [resume.to_dict(), letter.to_dict()],
        "cost_usd": round(resume.cost_usd + letter.cost_usd, 4),
        "is_error": resume.is_error or letter.is_error,
        "resume_path": job.get("resume_path"),
        "letter_path": job.get("letter_path"),
    }
