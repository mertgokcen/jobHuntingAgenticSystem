"""Security controls shared by the CLI, the API and the worker.

Agents read untrusted text (job postings, arbitrary web pages), and that text can carry instructions aimed at the
model (prompt injection, OWASP LLM01). The model's own judgement is not a security boundary, so the dangerous
capabilities are limited in code:

- read_guard / agent_hooks: the built-in Read tool may only open files in the data and output folders. A posting
  can't make an agent read .env, ~/.ssh, /run/secrets or /proc/self/environ.
- check_url / safe_async_client: outbound HTTP (our job-site fetchers and Claude's WebFetch) may only reach public
  http(s) addresses, checked again on every redirect. A posting or a guessed ATS "tenant" can't point a fetch at
  Redis, the API, the Docker host or a cloud metadata endpoint (SSRF, OWASP A10).
- secret: secrets come from files (Docker/Compose secrets), with environment variables only as a fallback.

Remaining gap, by design: a resolved-then-connected DNS check can't stop DNS rebinding. Network isolation in
docker-compose.yml (the API and Redis sit on an internal-only network) is the second layer.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from claude_agent_sdk import HookMatcher

from .config import DATA_DIR, OUTPUT_DIR, ROOT

SECRETS_DIR = Path(os.environ.get("JOBHUNT_SECRETS_DIR", "/run/secrets"))

# ---------------------------------------------------------------------------
# Secrets
# ---------------------------------------------------------------------------


def secret(name: str) -> str | None:
    """Read a secret: $NAME_FILE, then <secrets dir>/<name lowercased>, then $NAME. Empty values count as unset.

    Files keep secrets out of `docker inspect`, process listings and every child process's environment.
    """
    candidates = []
    if os.environ.get(f"{name}_FILE"):
        candidates.append(Path(os.environ[f"{name}_FILE"]))
    candidates.append(SECRETS_DIR / name.lower())
    for path in candidates:
        try:
            value = path.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
        if value:
            return value
    return os.environ.get(name, "").strip() or None


CLAUDE_CREDENTIALS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")


def claude_env() -> dict[str, str]:
    """Claude credentials for the Claude Code subprocess only, read from secret files when present."""
    return {k: v for k in CLAUDE_CREDENTIALS if (v := secret(k))}


# ---------------------------------------------------------------------------
# Read guard (prompt-injection blast radius)
# ---------------------------------------------------------------------------


def allowed_read_roots() -> list[Path]:
    return [DATA_DIR.resolve(), OUTPUT_DIR.resolve()]


def read_allowed(file_path: str) -> bool:
    """True if `file_path` (absolute, or relative to the agents' cwd) resolves inside an allowed folder.

    resolve() follows symlinks and `..`, so neither can be used to step outside.
    """
    if not file_path or "\x00" in file_path:
        return False
    p = Path(file_path).expanduser()
    if not p.is_absolute():
        p = ROOT / p
    try:
        p = p.resolve()
    except (OSError, RuntimeError):
        return False
    return any(p.is_relative_to(root) for root in allowed_read_roots())


def _deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


async def guard_tool_use(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    """PreToolUse hook: deny Read outside the data folders and WebFetch to non-public addresses."""
    tool = input_data.get("tool_name")
    args = input_data.get("tool_input") or {}
    if tool == "Read":
        path = str(args.get("file_path", ""))
        if not read_allowed(path):
            return _deny(f"Read is limited to the data and output folders; {path!r} is outside them.")
    elif tool == "WebFetch":
        try:
            await check_url_async(str(args.get("url", "")))
        except UnsafeURLError as e:
            return _deny(f"WebFetch blocked: {e}")
    return {}


def agent_hooks() -> dict[str, list[HookMatcher]]:
    """Hooks for every agent session. They also fire for tool calls made inside subagents."""
    return {"PreToolUse": [HookMatcher(matcher="Read|WebFetch", hooks=[guard_tool_use])]}


# ---------------------------------------------------------------------------
# Outbound URL guard (SSRF)
# ---------------------------------------------------------------------------


class UnsafeURLError(ValueError):
    pass


def _ip_is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


def _split(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UnsafeURLError(f"only http(s) URLs are allowed, got {parts.scheme or 'none'!r}")
    if not parts.hostname:
        raise UnsafeURLError("URL has no host")
    if parts.username or parts.password:
        raise UnsafeURLError("URLs with credentials are not allowed")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as e:
        raise UnsafeURLError(str(e)) from None
    return parts.hostname, port


def _check_addresses(host: str, addresses: list[str]) -> None:
    if not addresses:
        raise UnsafeURLError(f"{host} does not resolve")
    bad = [a for a in addresses if not _ip_is_public(a)]
    if bad:
        raise UnsafeURLError(f"{host} points to a non-public address ({bad[0]})")


def _literal_ip(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return None


def resolve(host: str, port: int) -> list[str]:
    """All addresses `host` resolves to (patched in tests: no DNS in CI)."""
    return sorted({info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


def check_url(url: str) -> None:
    """Raise UnsafeURLError unless every address the URL's host resolves to is public."""
    host, port = _split(url)
    ip = _literal_ip(host)
    try:
        addresses = [ip] if ip else resolve(host, port)
    except OSError as e:
        raise UnsafeURLError(f"{host} does not resolve ({e})") from None
    _check_addresses(host, addresses)


async def check_url_async(url: str) -> None:
    await asyncio.to_thread(check_url, url)


async def _guard_request(request: httpx.Request) -> None:
    try:
        await check_url_async(str(request.url))
    except UnsafeURLError as e:
        raise httpx.RequestError(f"blocked outbound request: {e}", request=request) from e


def safe_async_client(**kwargs: Any) -> httpx.AsyncClient:
    """httpx.AsyncClient that checks every request, including each redirect hop, against check_url."""
    hooks = kwargs.pop("event_hooks", {})
    hooks.setdefault("request", []).insert(0, _guard_request)
    return httpx.AsyncClient(event_hooks=hooks, **kwargs)


def redis_url() -> str:
    """REDIS_URL with the password from the redis_password secret added (it never has to sit in an env var)."""
    url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    password = secret("REDIS_PASSWORD")
    parts = urlsplit(url)
    if not password or parts.password:
        return url
    from urllib.parse import quote

    netloc = f":{quote(password, safe='')}@{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    return parts._replace(netloc=netloc).geturl()
