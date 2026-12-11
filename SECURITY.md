# Security

This project handles personal data (resumes, salary expectations, application history) and spends money (Claude API usage). It is meant to run on your own machine. This document describes what it protects against, how, and what it does not cover.

## Reporting a vulnerability

Please use GitHub's **private vulnerability reporting** (Security tab → "Report a vulnerability"). Don't open a public issue for security problems.

## Threat model

| Asset | Threat |
|---|---|
| Resumes, profile, application history | Read or changed by someone other than the owner |
| Claude credentials, OAuth secrets | Leaked through logs, environment, the repository or an agent |
| Claude spending | Run up by a stranger, a loop or a malicious posting |
| The host and the local network | Reached through the agents (file reads, server-side requests) |

The main attacker isn't someone with a shell on your machine. It's **untrusted text**: job postings and web pages the agents read, which can contain instructions aimed at the model (prompt injection). The design assumes the model can be fooled, and limits in code what a fooled agent can do.

## Controls

### Authentication and access control

- **Fails closed.** The API refuses to start unless an authentication mode is set (`JOBHUNT_AUTH`). CI checks that the image won't start without one.
- **GitHub sign-in through [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/)** in Docker Compose. Only usernames in `JOBHUNT_ALLOWED_GITHUB_USERS` get in. The proxy asks GitHub only for the read-only `user:email` and `read:org` scopes (oauth2-proxy needs `read:org` to finish the login); it gets no repository access. The API checks the same allowlist again, against the identity the proxy passes on.
- **Network isolation.** The API and Redis sit on an internal Docker network, with no published port and no route to the internet. The proxy is the only way in, so nobody can send the API forged identity headers.
- **Session cookie:** `Secure`, `HttpOnly`, `SameSite=Lax`, expires after 12 hours.
- **CSRF:** JSON API requests that change data must be `application/json`. A form on another site can't send that without a CORS preflight, and the API sends no CORS headers. The web interface's forms are checked with the browser's `Sec-Fetch-Site` header (or `Origin` in older browsers) and refused unless they come from this site; requests with neither header are refused too. The `SameSite=Lax` login cookie is a second layer: browsers don't send it with cross-site form posts.
- **Without Docker:** an API key mode with constant-time comparison. A no-auth mode exists only when set explicitly, and logs a warning.

### Secrets management

- Secrets are **files** mounted by Docker Compose at `/run/secrets/`: the Claude credential, the GitHub client secret, the cookie secret and the Redis password. They aren't in environment variables, so they don't show up in `docker inspect`, process listings, or the environment of every child process. Verified on the running stack.
- `scripts/init-secrets.sh` creates `secrets/` with mode `700` and files with mode `600`. It generates the cookie secret and the Redis password from 32 random bytes. `secrets/` and `.env` are gitignored.
- The Claude credential is passed only to the Claude Code subprocess (`security.claude_env`).
- Redis requires a password, read from its secret file.
- CI scans the **whole git history** for committed secrets with gitleaks.
- **Rotation:** replace the file in `secrets/` and run `docker compose up -d` to recreate the containers. Rotating the cookie secret signs everyone out.

### Prompt injection and agent limits (OWASP Top 10 for LLM applications)

| Risk | Control |
|---|---|
| LLM01 Prompt injection | Every agent prompt says that postings and web pages are data, not instructions, and to report suspicious ones. The hard limits below don't depend on the model obeying that. |
| LLM02 Sensitive information disclosure | A `PreToolUse` hook (`security.guard_tool_use`) limits Claude's `Read` tool to the data and output folders, after resolving symlinks and `..`. A posting can't make an agent read `.env`, `~/.ssh`, `/run/secrets` or `/proc/self/environ`. The hook also covers subagents. |
| LLM06 Excessive agency | Tools are allowlisted per agent and `permission_mode="dontAsk"` denies everything else. No agent has a shell or a general file-write tool. The agents don't load your personal Claude Code settings. |
| LLM10 Unbounded consumption | Per-run spending cap (`JOBHUNT_TASK_BUDGET_USD`), turn cap and time limit. Task creation is rate-limited (20 per hour by default). No automatic retries. API input fields have length caps. |

### Server-side request forgery (OWASP A10)

- Every outbound HTTP request is checked before it is sent: the job-board fetchers through `security.safe_async_client`, and Claude's `WebFetch` through the hook. Only `http(s)` URLs whose host resolves to **public** addresses are allowed, and each redirect is checked again. That blocks loopback, private ranges, link-local addresses including the cloud metadata endpoint, IPv4-mapped IPv6 and URLs with embedded credentials.
- This also covers values the model chooses, such as a Workday "tenant" that tries to smuggle in another host.

### API hardening (OWASP Top 10)

- **Injection (A03):** strict input validation. Job and task ids must match exact formats, fields have type and length caps, and status values are allowlisted. Document downloads only serve files inside the tailored-documents folder.
- **Misconfiguration (A05):** a 64 KB body limit, and security headers on every response (`Content-Security-Policy: default-src 'none'`, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `no-store`). The web pages relax the policy only for their own stylesheet and forms (`style-src 'self'; form-action 'self'`) and allow no scripts. Errors have no stack traces.
- **Cross-site scripting (A03):** job postings and agent output are untrusted, and the templates escape all of it. Links from job data are clickable only if they are `http(s)`, so a `javascript:` URL in a posting stays plain text.
- **Logging (A09):** every change records who made it (user, method, path, status), as does every denied sign-in or key.
- **Rate limiting:** shared across API workers through Redis.
- **Data integrity (A08):** Celery accepts JSON only, never pickle.

### Supply chain and containers (A06, A08)

- **Containers:** read-only root filesystem, non-root user, all Linux capabilities dropped, `no-new-privileges`, and scratch space in memory only. Redis and the proxy are hardened the same way where their images allow it.
- **Pinning:** the base images are pinned by digest and the GitHub Actions by commit SHA. CI runs the scanners from images pinned by digest.
- **CI checks:** pip-audit (known vulnerabilities in Python dependencies), Trivy (fails on fixable HIGH or CRITICAL vulnerabilities in the image), CodeQL `security-extended` (static analysis), and Ruff's bandit rules.
- **Updates:** Dependabot opens weekly update PRs for Python packages, Actions and Docker images.
- **Trivy exceptions:** every entry in [.trivyignore.yaml](.trivyignore.yaml) is scoped to one package version and gives a reason.

## Known limitations

- **DNS rebinding:** the SSRF check resolves a host and then connects, so a hostile DNS server could change the answer in between. Network isolation is the second layer: the API and Redis aren't reachable from the worker's internet-facing network.
- **The file lock doesn't cross the Docker Desktop VM.** Don't run the CLI on the host while the worker is running; use `docker compose run --rm cli`.
- **Flower has no login.** It is off by default and bound to localhost; turn it on only when you need it.
- **Localhost only.** There's no TLS. For anything beyond localhost, put a TLS-terminating reverse proxy in front, add HSTS, and switch the cookie and redirect URL to `https`.
- **Prompt injection can't be fully prevented.** A malicious posting can still mislead an agent's judgement, for example inflate a fit score or slip text into a document draft. Review generated documents before sending them.
