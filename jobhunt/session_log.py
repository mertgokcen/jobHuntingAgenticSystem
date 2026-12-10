"""Per-session Markdown log of everything that happens: your messages, which agent called which agent or
tool, with what input, what came back, replies, costs, and a summary at the end.

One file per app launch: logs/MM_DD_YY_HH_MM.md
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from .config import LOG_DIR

MAX_RESULT_CHARS = 6000  # tool outputs (job lists, postings) are cut after this
MAX_INPUT_CHARS = 4000  # per tool-input field (e.g. a whole resume) is cut after this

# Tools whose successful calls are counted in the session summary.
COUNTED = {
    "save_job": "jobs saved to tracker",
    "save_tailored_resume": "tailored resumes created",
    "save_motivation_letter": "motivation letters created",
    "save_document": "other documents saved",
    "record_decision": "decisions logged",
    "update_learned_preferences": "learned-preference updates",
    "update_job_status": "tracker status updates",
    "log_question": "questions logged for you (data/open_questions.md)",
    "report_issue": "issues logged for you to check (data/issues_to_check.md)",
    "answer_question": "questions answered",
}


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _short(name: str) -> str:
    return name.removeprefix("mcp__jobhunt__")


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n… [truncated, {len(text) - limit} more characters]"


def _fmt_input(inp: dict[str, Any]) -> str:
    shown = {k: (_cut(v, MAX_INPUT_CHARS) if isinstance(v, str) else v) for k, v in inp.items()}
    return json.dumps(shown, indent=2, ensure_ascii=False)


def _result_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for c in content:
        if isinstance(c, dict) and c.get("type") == "text":
            parts.append(c.get("text", ""))
        else:
            parts.append(json.dumps(c, ensure_ascii=False)[:500])
    return "\n".join(parts)


def _clean_agent_output(text: str) -> str:
    """Strip harness wrappers from a subagent hand-back, keep a compact usage line."""
    usage = re.search(r"<usage>(.*?)</usage>", text, re.S)
    text = re.sub(r"<tools-used-before-summary>.*?</tools-used-before-summary>", "", text, flags=re.S)
    text = re.sub(r"<usage>.*?</usage>", "", text, flags=re.S)
    text = re.sub(r"^\s*\[Subagent hand-back\].*$", "", text, flags=re.M)
    text = re.sub(r"^agentId:.*$", "", text, flags=re.M)
    lines = [ln[2:] if ln.startswith("  ") else ln for ln in text.strip().splitlines()]
    out = "\n".join(lines).strip()
    if usage:
        out += "\n\n(" + " · ".join(x.strip() for x in usage.group(1).strip().splitlines()) + ")"
    return out


def _headline(tool: str, text: str) -> str | None:
    """One-line 'found N jobs' summary for search tools."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if tool == "search_target_companies":
        found = sum(c.get("matching", 0) for c in data.get("api_results", []))
        cos = len(data.get("api_results", []))
        web = len(data.get("search_these_on_the_web", []))
        return f"Found {found} matching roles at {cos} companies via APIs; {web} companies left for web search."
    if tool == "search_job_apis":
        return f"Found {data.get('count', 0)} postings on public job boards."
    if tool == "search_company_board":
        return f"Found {data.get('matching', 0)} matching of {data.get('total_open_roles', 0)} open roles."
    if tool == "save_job" and data.get("saved"):
        return f"Saved job {data.get('id')}: {data.get('title')} at {data.get('company')}."
    return None


def _fence(text: str, lang: str = "") -> str:
    fence = "````" if "```" in text else "```"
    return f"{fence}{lang}\n{text}\n{fence}"


class SessionLog:
    def __init__(self, label: str | None = None) -> None:
        """`label` is appended to the file name, e.g. a Celery task id, so parallel workers never share a file."""
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        started = datetime.now()
        base = started.strftime("%m_%d_%y_%H_%M") + (f"_{label}" if label else "")
        path, n = LOG_DIR / f"{base}.md", 2
        while path.exists():  # two sessions in the same minute
            path, n = LOG_DIR / f"{base}_{n}.md", n + 1
        self.path: Path = path
        self.started = started
        self.cost = 0.0
        self._cost_seen: dict[str, float] = {}  # running total per conversation (SDK reports cumulative cost)
        self.counts: dict[str, int] = {}
        self.tool_calls = 0
        self.delegations: list[str] = []
        self._tools: dict[str, tuple[str, str]] = {}  # tool_use_id -> (caller agent, tool name)
        self._agents: dict[str, str] = {}  # Agent tool_use_id -> subagent name
        self._inputs: dict[str, dict] = {}  # tool_use_id -> tool input
        self._write(f"# Session log · {started:%Y-%m-%d %H:%M}\n")

    # ---- low level ----
    def _write(self, text: str) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n\n")

    def _caller(self, parent_tool_use_id: str | None, default: str) -> str:
        return self._agents.get(parent_tool_use_id, "subagent") if parent_tool_use_id else default

    # ---- public events ----
    def section(self, title: str) -> None:
        self._write(f"---\n## {_now()} · {title}")

    def user(self, text: str) -> None:
        self._write(f"### {_now()} · You\n{text}")

    def event(self, text: str) -> None:
        self._write(f"- {_now()} · {text}")

    def message(self, msg: Any, agent: str) -> None:
        """Log one SDK message. `agent` is the top-level speaker (Coach / Interviewer)."""
        if isinstance(msg, AssistantMessage):
            caller = self._caller(msg.parent_tool_use_id, agent)
            for block in msg.content:
                if isinstance(block, ToolUseBlock):
                    self._tool_use(block, caller)
                elif isinstance(block, TextBlock) and block.text.strip():
                    if msg.parent_tool_use_id:
                        self._write(f"> **{caller}** (thinking aloud): {_cut(block.text.strip(), 1500)}")
                    else:
                        self._write(f"### {_now()} · {agent} replied\n{block.text.strip()}")
            if msg.error:
                self._write(f"**API error ({caller}):** {msg.error}")
        elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
            for block in msg.content:
                if isinstance(block, ToolResultBlock):
                    self._tool_result(block)
        elif isinstance(msg, ResultMessage):
            total = msg.total_cost_usd or 0.0
            turn = total - self._cost_seen.get(msg.session_id, 0.0)
            self._cost_seen[msg.session_id] = total
            self.cost = sum(self._cost_seen.values())
            status = "error" if msg.is_error else "ok"
            self._write(
                f"*Turn finished ({status}): {msg.num_turns} model turns · {msg.duration_ms / 1000:.1f}s · "
                f"this turn ${turn:.4f} · session so far ${self.cost:.4f}*"
                + (f"\n\nErrors: {msg.errors}" if msg.is_error and msg.errors else "")
            )

    def _tool_use(self, block: ToolUseBlock, caller: str) -> None:
        self.tool_calls += 1
        if block.name in ("Agent", "Task"):
            sub = block.input.get("subagent_type", "agent")
            self._agents[block.id] = sub
            self._tools[block.id] = (caller, f"agent:{sub}")
            self.delegations.append(sub)
            self._write(
                f"#### {_now()} · {caller} → delegated to agent **{sub}**\n"
                f"Task: {block.input.get('description', '')}\n\nInstructions given:\n\n"
                + _fence(_cut(str(block.input.get("prompt", "")), MAX_INPUT_CHARS))
            )
        else:
            self._tools[block.id] = (caller, block.name)
            self._inputs[block.id] = block.input
            self._write(
                f"#### {_now()} · {caller} → tool `{_short(block.name)}`\nInput:\n\n"
                + _fence(_fmt_input(block.input), "json")
            )

    def _tool_result(self, block: ToolResultBlock) -> None:
        caller, name = self._tools.get(block.tool_use_id, ("?", "?"))
        text = _result_text(block.content)
        if name.startswith("agent:"):
            sub = name.split(":", 1)[1]
            label = "FAILED" if block.is_error else "finished"
            self._write(
                f"#### {_now()} · agent **{sub}** {label}. Output returned to {caller}:\n\n" + _clean_agent_output(text)
            )
            return
        short = _short(name)
        if not block.is_error and short in COUNTED:
            self.counts[short] = self.counts.get(short, 0) + 1
        if block.is_error and short == "WebFetch":  # built-in tool: log the failure for the user automatically
            from . import followups

            url = self._inputs.get(block.tool_use_id, {}).get("url", "")
            followups.add_site_failure(
                "site_unreachable", url, _cut(text, 80).replace("\n", " "), f"system (WebFetch for {caller})"
            )
            self.counts["auto_issues"] = self.counts.get("auto_issues", 0) + 1
        label = "error" if block.is_error else "result"
        head = None if block.is_error else _headline(short, text)
        self._write(
            (f"**→ {head}**\n\n" if head else "")
            + f"{short} {label} (for {caller}):\n\n"
            + _fence(_cut(text, MAX_RESULT_CHARS))
        )

    def close(self) -> None:
        mins = (datetime.now() - self.started).total_seconds() / 60
        lines = [
            f"---\n## Session summary · ended {datetime.now():%H:%M}",
            f"- Duration: {mins:.0f} min",
            f"- Total cost (API-equivalent; on a Claude plan this counts toward your usage limits, not billed per token): ${self.cost:.4f}",
            f"- Tool calls: {self.tool_calls}",
        ]
        if self.delegations:
            per = {d: self.delegations.count(d) for d in dict.fromkeys(self.delegations)}
            lines.append("- Agents used: " + ", ".join(f"{k} ×{v}" for k, v in per.items()))
        for tool_name, label in COUNTED.items():
            if self.counts.get(tool_name):
                lines.append(f"- {label.capitalize()}: {self.counts[tool_name]}")
        if self.counts.get("auto_issues"):
            lines.append(f"- Page-fetch failures auto-logged as issues: {self.counts['auto_issues']}")
        from . import followups

        q, i = len(followups.open_questions()), len(followups.open_issues())
        if q or i:
            lines.append(
                f"- Open follow-ups now: {q} questions (data/open_questions.md), {i} issues (data/issues_to_check.md)"
            )
        self._write("\n".join(lines))
