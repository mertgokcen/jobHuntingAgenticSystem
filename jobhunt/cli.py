"""Interactive terminal app.

python -m jobhunt                         # chat with the career coach (orchestrator)
python -m jobhunt interview hr  --job ID  # jump straight into a mock interview
"""

from __future__ import annotations

import argparse
import asyncio
import re
import subprocess
import sys

from claude_agent_sdk import (
    TERMINAL_TASK_STATUSES,
    AssistantMessage,
    ClaudeSDKClient,
    ResultMessage,
    TaskNotificationMessage,
    TaskStartedMessage,
    TaskUpdatedMessage,
    TextBlock,
    ToolUseBlock,
)
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from . import followups, learning, storage
from .agents import coach_options, interviewer_options
from .config import MODEL, PROFILE_FILE, RESUME_DIR, TRACKER_FILE, ensure_dirs
from .session_log import SessionLog

console = Console()
LOG: SessionLog | None = None  # created per app launch in main()
# ResultMessage.total_cost_usd is a running total per conversation; remember the last value to show per-turn cost.
_COST_SEEN: dict[str, float] = {}


def log(kind: str, *args) -> None:
    """Forward an event to the session log if one is open."""
    if LOG is not None:
        getattr(LOG, kind)(*args)


HELP = """[bold]Commands[/bold]
  [cyan]/jobs [status][/cyan]                  show the job tracker
  [cyan]/tracker[/cyan]                        rebuild and open the Excel tracker
  [cyan]/applied <job_id> [YYYY-MM-DD][/cyan]  mark a job as applied and say why (default date: today)
  [cyan]/skip <job_id>[/cyan]                  decide not to apply and say why
  [cyan]/learned[/cyan]                        show what the coach has learned about your preferences
  [cyan]/questions[/cyan]                      open questions the agents want you to answer
  [cyan]/issues[/cyan]  [cyan]/done <I#>[/cyan]                errors to check yourself · mark one as handled
  [cyan]/reflect[/cyan]                        make the coach re-learn from all your decisions now
  [cyan]/interview hr <job_id>[/cyan]          mock HR / behavioural interview
  [cyan]/interview tech <job_id> [focus][/cyan] mock technical interview (focus e.g. "system design")
  [cyan]/new[/cyan]                            start a fresh coach conversation
  [cyan]/help[/cyan]  [cyan]/quit[/cyan]
Anything else goes to the career coach, e.g.
  "find remote senior python backend jobs in Europe"
  "prepare my application for job 3f2a9c1d"   (tailored resume + motivation letter .docx)
  "I won't apply to 3f2a9c1d, they require fluent Dutch"   (the coach learns from this)
  "research the companies of my shortlisted jobs"
Multi-line input: type \"\"\" then your text, and end with \"\"\" on its own line."""


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------


async def read_input(prompt: str) -> str:
    line = await asyncio.to_thread(console.input, prompt)
    if line.strip() == '"""':
        lines: list[str] = []
        while (nxt := await asyncio.to_thread(input)).strip() != '"""':
            lines.append(nxt)
        line = "\n".join(lines)
    if line.strip():
        log("user", line.strip())
    return line


def _describe_tool(block: ToolUseBlock) -> str:
    name, inp = block.name, block.input
    if name in ("Agent", "Task"):
        return f"🤝 delegating to [bold]{inp.get('subagent_type', 'agent')}[/bold]: {inp.get('description', '')}"
    if name == "WebSearch":
        return f"🔎 web search: {inp.get('query', '')}"
    if name == "WebFetch":
        return f"🌐 fetching {inp.get('url', '')}"
    short = name.removeprefix("mcp__jobhunt__")
    detail = inp.get("query") or inp.get("board") or inp.get("job_id") or inp.get("kind") or inp.get("title") or ""
    return f"🛠  {short} {detail}".rstrip()


async def stream_response(client: ClaudeSDKClient, label: str) -> None:
    """Render one turn: assistant text, tool activity (incl. subagents), then cost.

    If subagents are still running when the turn ends (background tasks), keep listening until they
    finish and the coach has replied to their results.
    """
    active: set[str] = set()
    with console.status("[dim]thinking…[/dim]", spinner="dots") as status:
        while True:
            async for msg in client.receive_response():
                log("message", msg, "Coach" if label == "Coach" else "Interviewer")
                _render(msg, label, status, active)
            if not active:
                break
            status.update(f"[dim]waiting for {len(active)} agent(s) still running…[/dim]")


def _render(msg, label: str, status, active: set[str]) -> None:
    if isinstance(msg, TaskStartedMessage):
        active.add(msg.task_id)
    elif (
        isinstance(msg, TaskNotificationMessage)
        or isinstance(msg, TaskUpdatedMessage)
        and (msg.status or msg.patch.get("status")) in TERMINAL_TASK_STATUSES
    ):
        active.discard(msg.task_id)
    elif isinstance(msg, AssistantMessage):
        sub = msg.parent_tool_use_id is not None  # message emitted inside a subagent
        for block in msg.content:
            if isinstance(block, ToolUseBlock):
                indent = "    " if sub else "  "
                console.print(f"[dim]{indent}{_describe_tool(block)}[/dim]")
                status.update(f"[dim]{_describe_tool(block)}[/dim]")
            elif isinstance(block, TextBlock) and not sub and block.text.strip():
                status.stop()
                console.print(f"\n[bold green]{label}[/bold green]")
                console.print(Markdown(block.text))
                status.start()
        if msg.error:
            console.print(f"[red]API error: {msg.error}[/red]")
    elif isinstance(msg, ResultMessage):
        if msg.total_cost_usd is not None:
            turn = msg.total_cost_usd - _COST_SEEN.get(msg.session_id, 0.0)
            _COST_SEEN[msg.session_id] = msg.total_cost_usd
            app_total = sum(_COST_SEEN.values())
            cost = f"this turn ${turn:.2f} · session ${app_total:.2f}"
        else:
            cost = "cost n/a"
        style = "red" if msg.is_error else "dim"
        extra = f" · {msg.errors}" if msg.is_error and msg.errors else ""
        console.print(f"[{style}]  ({msg.num_turns} turns · {msg.duration_ms / 1000:.1f}s · {cost}){extra}[/{style}]")


def show_jobs(status: str | None = None) -> None:
    jobs = [j for j in storage.load_jobs() if not status or j.get("status") == status]
    if not jobs:
        console.print("[yellow]No saved jobs yet. Ask the coach to find some.[/yellow]")
        return
    table = Table(title="Job tracker")
    for col in ("id", "company", "job function", "status", "applied", "fit", "resume", "letter"):
        table.add_column(col)
    for j in jobs:
        table.add_row(
            j["id"],
            j.get("company", ""),
            j.get("job_function") or j.get("title", ""),
            j.get("status", ""),
            j.get("applied_date") or "",
            str(j.get("fit_score") or ""),
            "✓" if j.get("resume_path") else "",
            "✓" if j.get("letter_path") else "",
        )
    console.print(table)
    console.print(f"[dim]Excel tracker: {TRACKER_FILE}[/dim]")


def open_tracker() -> None:
    path = storage.rebuild_tracker()
    console.print(f"[green]Tracker updated:[/green] {path}")
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", str(path)], check=False)  # noqa: S603 - fixed binary, our own file path


async def log_job_decision(cmd: str, args: list[str]) -> None:
    """/applied <id> [YYYY-MM-DD]  or  /skip <id>: update the tracker and log the reason for learning."""
    decision = "applied" if cmd == "/applied" else "skipped"
    if not args:
        console.print(f"[red]Usage: {cmd} <job_id>{' [YYYY-MM-DD]' if decision == 'applied' else ''}[/red]")
        return
    job = storage.get_job(args[0])
    if not job:
        console.print(f"[red]No saved job with id {args[0]}.[/red]")
        return
    label = f"{job.get('company')} · {job.get('job_function') or job.get('title')}"
    question = "Why did you apply?" if decision == "applied" else "Why not?"
    reason = (await read_input(f"[bold cyan]{question}[/bold cyan] [dim](Enter to skip)[/dim] ")).strip()
    job = storage.update_job(
        job["id"],
        status=learning.STATUS_FOR[decision],
        decision_reason=reason or None,
        applied_date=args[1] if decision == "applied" and len(args) > 1 else None,
    )
    learning.record_decision(decision, reason or "no reason given", job, source="cli")
    when = f" on {job['applied_date']}" if decision == "applied" else ""
    console.print(f"[green]✓ {label} marked {job['status']}{when}. Decision logged.[/green]")
    log("event", f"{cmd} {job['id']}: {label} marked **{job['status']}**{when}. Reason: {reason or 'no reason given'}")
    pending = learning.pending_reflection()
    if pending >= learning.REFLECT_EVERY:
        console.print(
            f"[dim]{pending} new decisions since the last reflection. Type /reflect to update learned preferences.[/dim]"
        )


def show_learned() -> None:
    learning.ensure_learned_file()
    console.print(Markdown(learning.read_learned()))
    counts = learning.decision_counts()
    console.print(
        f"[dim]Decisions logged: {counts or 'none'} · since last reflection: {learning.pending_reflection()}[/dim]"
    )


def show_followups(which: str) -> None:
    followups.ensure_files()
    if which == "questions":
        qs = followups.open_questions()
        if not qs:
            console.print("[green]No open questions.[/green]")
        for q in qs:
            job = (
                f" [dim]({q.get('company')} · {q.get('job_function')} · {q.get('job_id')})[/dim]"
                if q.get("job_id")
                else ""
            )
            console.print(f"[bold]{q['id']}[/bold] {q['question']}{job}")
            if q.get("assumption"):
                console.print(f"    [dim]assumed for now: {q['assumption']}[/dim]")
        if qs:
            console.print(
                '[dim]Answer in the chat, e.g. "Q1: yes, that\'s fine". Full list: data/open_questions.md[/dim]'
            )
    else:
        issues = followups.open_issues()
        if not issues:
            console.print("[green]No open issues.[/green]")
        for i in issues:
            console.print(
                f"[bold]{i['id']}[/bold] {i['description']}"
                + (f"\n    [link={i['url']}]{i['url']}[/link]" if i.get("url") else "")
            )
            if i.get("manual_check"):
                console.print(f"    [dim]→ {i['manual_check']}[/dim]")
        if issues:
            console.print("[dim]Mark one as handled with /done I1. Full list: data/issues_to_check.md[/dim]")


def check_setup() -> None:
    if not storage.list_base_resumes():
        console.print(f"[yellow]⚠ No resume found. Put yours in {RESUME_DIR}/ (.md, .txt, .pdf, .docx).[/yellow]")
    profile = re.sub(r"<!--.*?-->", "", storage.read_profile(), flags=re.S)
    if not profile.strip():
        console.print(f"[yellow]⚠ Fill in {PROFILE_FILE} with your target roles and preferences.[/yellow]")
    elif placeholders := re.findall(r"<[^>]+>", profile):
        console.print(
            f"[yellow]⚠ {PROFILE_FILE.name} still has unfilled placeholders: {', '.join(placeholders)[:120]}[/yellow]"
        )
    followups.ensure_files()
    q, i = len(followups.open_questions()), len(followups.open_issues())
    if q or i:
        console.print(
            f"[magenta]📋 {q} open question(s) for you (/questions) · {i} issue(s) to check (/issues)[/magenta]"
        )


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------


async def run_interview(kind: str, job_id: str | None, focus: str | None) -> None:
    if job_id and not storage.get_job(job_id):
        console.print(f"[red]No saved job with id {job_id}. Use /jobs to list ids.[/red]")
        return
    job = storage.get_job(job_id) if job_id else None
    title = f"{job['title']} @ {job['company']}" if job else "general practice"
    console.rule(f"[bold magenta]{kind.upper()} interview · {title}[/bold magenta]")
    log("section", f"{kind.upper()} mock interview · {title}" + (f" · focus: {focus}" if focus else ""))
    console.print(
        "[dim]Answer as you would in a real interview. /end finishes and gives you a scored report. /abort quits without a report.[/dim]"
    )

    kickoff = (
        f"Start the {'HR / behavioural' if kind == 'hr' else 'technical'} interview now. "
        f"Job id: {job_id or 'none (general practice for the roles in the candidate profile)'}. "
        + (f"Focus area: {focus}. " if focus else "")
        + "Greet the candidate briefly and ask your first question."
    )
    async with ClaudeSDKClient(options=interviewer_options(kind)) as client:
        await client.query(kickoff)
        await stream_response(client, "Interviewer")
        while True:
            answer = (await read_input("\n[bold cyan]You ›[/bold cyan] ")).strip()
            if not answer:
                continue
            if answer == "/abort":
                console.print("[dim]Interview aborted.[/dim]")
                log("event", "Interview aborted by the user (no report).")
                return
            if answer == "/end":
                log("event", "Interview ended by the user; evaluation report requested.")
                await client.query(
                    f"[END INTERVIEW] Write the evaluation report now. Interview type: {kind}. Job id: {job_id or 'none'}."
                )
                await stream_response(client, "Evaluation")
                if job_id:
                    storage.update_job(job_id, status="interviewing")
                return
            await client.query(answer)
            await stream_response(client, "Interviewer")


async def run_coach() -> None:
    console.rule("[bold]Job Hunting Agent Team[/bold]")
    console.print(f"[dim]model: {MODEL}[/dim]")
    check_setup()
    console.print(HELP)
    while True:
        try:
            log("section", "Coach conversation started")
            async with ClaudeSDKClient(options=coach_options()) as client:
                while True:
                    text = (await read_input("\n[bold cyan]You ›[/bold cyan] ")).strip()
                    if not text:
                        continue
                    cmd, *args = text.split()
                    if cmd in ("/quit", "/exit"):
                        return
                    if cmd == "/help":
                        console.print(HELP)
                    elif cmd == "/tracker":
                        open_tracker()
                    elif cmd in ("/applied", "/skip"):
                        await log_job_decision(cmd, args)
                    elif cmd == "/learned":
                        show_learned()
                    elif cmd in ("/questions", "/issues"):
                        show_followups(cmd[1:])
                    elif cmd == "/done":
                        if not args:
                            console.print("[red]Usage: /done <issue id> [note][/red]")
                        elif i := followups.close_issue(args[0], " ".join(args[1:])):
                            console.print(f"[green]✓ {i['id']} marked done.[/green]")
                            log("event", f"Issue {i['id']} marked done by the user: {i['description']}")
                        else:
                            console.print(f"[red]No issue {args[0]}.[/red]")
                    elif cmd == "/reflect":
                        await client.query(
                            "Reflect now: call get_decision_log, rewrite the learned preferences with "
                            "update_learned_preferences, and tell me briefly what changed."
                        )
                        await stream_response(client, "Coach")
                    elif cmd == "/jobs":
                        show_jobs(args[0] if args else None)
                    elif cmd == "/new":
                        console.print("[dim]Starting a fresh conversation.[/dim]")
                        break  # reconnect a new client
                    elif cmd == "/interview":
                        if not args or args[0] not in ("hr", "tech"):
                            console.print("[red]Usage: /interview hr|tech [job_id] [focus][/red]")
                            continue
                        await run_interview(args[0], args[1] if len(args) > 1 else None, " ".join(args[2:]) or None)
                        console.rule("[bold]Back with the coach[/bold]")
                        log("section", "Back with the coach")
                    else:
                        await client.query(text)
                        await stream_response(client, "Coach")
        except KeyboardInterrupt:
            return


def main() -> None:
    parser = argparse.ArgumentParser(prog="jobhunt", description="Job hunting multi-agent system")
    sub = parser.add_subparsers(dest="cmd")
    iv = sub.add_parser("interview", help="run a mock interview")
    iv.add_argument("kind", choices=["hr", "tech"])
    iv.add_argument("--job", help="saved job id")
    iv.add_argument("--focus", help="technical focus area, e.g. 'system design'")
    sub.add_parser("jobs", help="show the job tracker")
    sub.add_parser("tracker", help="rebuild and open the Excel tracker")
    a = parser.parse_args()
    ensure_dirs()
    global LOG
    if a.cmd in (None, "interview"):
        LOG = SessionLog()
        console.print(f"[dim]Session log: {LOG.path.relative_to(LOG.path.parent.parent)}[/dim]")
    try:
        if a.cmd == "interview":
            asyncio.run(run_interview(a.kind, a.job, a.focus))
        elif a.cmd == "tracker":
            open_tracker()
        elif a.cmd == "jobs":
            show_jobs()
        else:
            asyncio.run(run_coach())
    except (KeyboardInterrupt, EOFError):
        console.print("\n[dim]bye[/dim]")
    finally:
        if LOG is not None:
            LOG.close()
            console.print(f"[dim]Session log saved: {LOG.path}[/dim]")


if __name__ == "__main__":
    main()
