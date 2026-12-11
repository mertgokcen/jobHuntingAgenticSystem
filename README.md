# Job Hunting Agentic System

> **New here? Read [HOW_TO_USE.md](HOW_TO_USE.md)**, a step-by-step guide to every feature.

A multi-agent job-hunting assistant built on the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk) (Python).

## Architecture

```
                        ┌──────────────────────────┐
   you ── CLI chat ───▶ │  Career Coach            │  orchestrator (ClaudeSDKClient)
                        │  tracker tools + Agent   │
                        └────────────┬─────────────┘
              delegates via Agent tool│ (parallel when independent)
      ┌──────────────┬───────────────┼────────────────┬────────────────────┐
      ▼              ▼               ▼                ▼
  job-finder   company-researcher  resume-tailor   motivation-letter-writer   (subagents)
  WebSearch    WebSearch/Fetch     → .docx         → .docx
  job APIs     save brief          (your template) (your template)
  save_job

   you ── /interview hr|tech ──▶ HR Interviewer / Technical Interviewer
                                 (own interactive session → scored report on /end)

  shared in-process MCP server "jobhunt" (jobhunt/tools.py):
    search_target_companies · list_target_companies · fetch_job_posting
    search_job_apis (Remotive, Arbeitnow) · search_company_board (Greenhouse, Lever, SmartRecruiters, Ashby, Workday)
    record_decision · get_decision_log · update_learned_preferences
    save_job · list_saved_jobs · get_job · update_job_status
    get_candidate_profile · save_document · save_tailored_resume · save_motivation_letter
```

Interviewers run as separate sessions, not subagents, because they need to talk to you turn by turn. Subagents only report back to the coach.

| Path | Purpose |
|---|---|
| `jobhunt/agents.py` | All agent prompts, subagent definitions, tool permissions |
| `jobhunt/tools.py` | Custom tools (job APIs, tracker, documents) |
| `jobhunt/storage.py` | Local storage: `data/jobs.json`, profile, resume parsing |
| `jobhunt/cli.py` | Terminal UI |
| `data/profile.md` | **You fill this in**: target roles, location, salary, constraints |
| `data/resume/` | **Your base resume variants** (`.docx` recommended; also `.md`, `.txt`, `.pdf`) |
| `data/resume/tailored/<Company>/<Job_Function>/` | Generated tailored resume + motivation letter (`.docx`, plus an editable `.md` copy) |
| `data/job_applications.xlsx` | **Application tracker**: company, job function, location, status, applied date, fit, resume and letter paths, URL, notes |
| `jobhunt/docx_writer.py` | Markdown → Word using your base resume as the styling template |
| `jobhunt/tracker.py` | Excel export / import |
| `data/target_companies.json` | **Target companies** (47 big Dutch employers); edit freely |
| `data/decisions.jsonl` | Every apply/skip/outcome decision with your reasons |
| `data/learned_preferences.md` | What the coach has learned from those decisions (old versions in `data/learned_history/`) |
| `data/open_questions.md` | Uncertainties the agents want you to decide (answer in chat: `Q2: ...`) |
| `data/issues_to_check.md` | Errors to check manually: blocked sites, expired postings, failed searches |
| `logs/MM_DD_YY_HH_MM.md` | One log per session: every message, agent hand-off, tool input/output, cost, and a summary |
| `output/` | Research briefs, resume-change notes, interview reports |

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # or: pip install -e ".[api,dev]" for tests and linting
```

Auth: the SDK bundles the Claude Code CLI and uses its login. If you are already signed in to Claude Code, it works as-is. Otherwise set `ANTHROPIC_API_KEY`.

Optional: `JOBHUNT_MODEL` (default `claude-opus-5-5`) and `JOBHUNT_EFFORT` (default `high`) for the coach, writers and interviewers; `JOBHUNT_SEARCH_MODEL` (default `claude-sonnet-5-5`) and `JOBHUNT_SEARCH_EFFORT` (default `medium`) for the job finder.

## Usage

```bash
python -m jobhunt                                  # chat with the coach
python -m jobhunt interview tech --job 3f2a9c1d --focus "system design"
python -m jobhunt jobs                             # print the tracker
```

In the chat:

```
find remote senior python backend jobs in Europe
check Stripe's greenhouse board for platform roles
research the companies for my shortlisted jobs
prepare my application for 3f2a9c1d        # tailored resume + motivation letter .docx
I got an interview invite from Stripe        # coach updates the tracker
/jobs   /tracker   /applied 3f2a9c1d [2026-12-01]   /interview hr 3f2a9c1d   /new   /quit
```

During an interview: answer normally, type `"""` for multi-line answers such as code, `/end` for the evaluation report, and `/abort` to quit without a report.

## Web interface, HTTP API and background worker

Open <http://localhost:8000> after `docker compose up` (or the local command below) for the web interface ([jobhunt/web.py](jobhunt/web.py)):

- **Jobs:** every saved job, filterable by status, with fit score, location and saved date.
- **Job page:** details and description, downloads for the tailored resume and letter, a form to change status, applied date, reason and notes, and buttons to write a tailored application or research the company.
- **Run an agent:** start a job search or company research.
- **Tasks:** agent runs started from these pages. A task's page refreshes itself until the run finishes, then shows the agents' answers.
- **Follow-ups:** open questions and issues the agents left for you.

The pages are plain server-rendered HTML with no JavaScript. They use the same login, validation and rate limits as the JSON API.

A small Flask API ([jobhunt/api.py](jobhunt/api.py)) exposes the tracker and starts agent runs on a Celery worker ([jobhunt/worker.py](jobhunt/worker.py)), with Redis as the queue. Agent runs take minutes, so `POST /tasks/...` returns a task id right away and you poll `GET /tasks/<id>`.

```
GET   /health                                  GET  /followups
GET   /jobs?status=applied                     POST /tasks/search    {"query", "location"?, "notes"?}
GET   /jobs/<id>                               POST /tasks/research  {"company", "job_id"?}
PATCH /jobs/<id>  {"status","reason","applied_date","notes"}   POST /tasks/tailor  {"job_id"}
GET   /jobs/<id>/documents/resume|letter       GET  /tasks/<task_id>
```

- A `PATCH` that changes the status or gives a reason is logged to the learning loop, the same as `/applied` and `/skip`.
- Each task runs one specialist directly ([jobhunt/runner.py](jobhunt/runner.py)) with its own log in `logs/`. `tailor` runs the resume and letter writers in parallel and marks the job `shortlisted`.
- Tasks are never retried automatically, because a failed run has already cost money. Each run is capped by `JOBHUNT_TASK_BUDGET_USD` (default $5), `JOBHUNT_TASK_MAX_TURNS` and `JOBHUNT_TASK_TIME_LIMIT`.
- Mock interviews stay in the CLI because they need you answering turn by turn.
- The API serves your personal data, so it is secure by default: it refuses to start without an authentication mode, and in Docker it sits behind a GitHub login. See [SECURITY.md](SECURITY.md) for the threat model and every control.

### With Docker Compose

One-time setup:

1. Create a GitHub OAuth app at <https://github.com/settings/developers> with the callback URL `http://localhost:8000/oauth2/callback`.
2. `./scripts/init-secrets.sh` creates `secrets/` (gitignored, readable only by you). It generates the cookie secret and the Redis password. Put the OAuth app's client secret in `secrets/github_oauth_client_secret`, and a Claude credential in `secrets/anthropic_api_key` or `secrets/claude_code_oauth_token` (from `claude setup-token`).
3. `cp .env.example .env` and set `GITHUB_OAUTH_CLIENT_ID` and `JOBHUNT_ALLOWED_GITHUB_USERS` (your GitHub username).

```bash
docker compose up --build   # open http://localhost:8000 and sign in with GitHub
docker compose run --rm cli # the interactive coach
docker compose --profile monitoring up flower   # task dashboard on http://127.0.0.1:5555
```

Requests go browser → oauth2-proxy (GitHub login and username allowlist) → API. The API and Redis sit on an internal network with no published port and no internet access. Containers run read-only, as a non-root user, with no Linux capabilities. Secrets are mounted as files under `/run/secrets/` and never appear in environment variables.

To call the API from a script, sign in once in the browser, then reuse the `_oauth2_proxy` cookie, for example `curl -b "_oauth2_proxy=<value>" localhost:8000/jobs`. Mutations must send `Content-Type: application/json`. Starting tasks is limited to 20 per hour by default (`JOBHUNT_TASK_RATE_LIMIT`), counting the web interface and the API together.

`./data`, `./output` and `./logs` are mounted into the containers, so the CLI and the API see the same files. All writes go through a file lock ([jobhunt/locking.py](jobhunt/locking.py)), but that lock doesn't reach across the Docker Desktop VM. While the worker is running, use `docker compose run --rm cli` instead of the CLI on your Mac.

Documents written in the container record paths like `/app/data/...`. The API remaps them when you download, but those hyperlinks in the Excel tracker won't open on your Mac.

### Without Docker

```bash
pip install -e ".[api]"
redis-server &
celery -A jobhunt.worker worker --loglevel=info --concurrency=2 &
JOBHUNT_AUTH=none flask --app jobhunt.api run --port 8000   # local only; 5000 is taken by AirPlay on macOS
```

Use `JOBHUNT_AUTH=none` only on your own machine. Otherwise set an API key (`JOBHUNT_API_KEY`, or a file via `JOBHUNT_API_KEY_FILE`) and send it as `X-API-Key`.

## Development

```bash
pip install -e ".[api,dev]"
pytest                          # never calls Claude or the job sites: the SDK client, HTTP and DNS are faked
ruff check . && ruff format .   # includes the bandit security rules
pip-audit --skip-editable       # known vulnerabilities in dependencies
```

Tests use a temporary data folder (`JOBHUNT_DATA_DIR`, also `JOBHUNT_OUTPUT_DIR` and `JOBHUNT_LOG_DIR`), so your real data is never touched. GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs:
- Ruff
- The tests on Python 3.11–3.13
- pip-audit
- A gitleaks scan of the whole git history
- A Docker build with smoke tests and a Trivy image scan

CodeQL ([codeql.yml](.github/workflows/codeql.yml)) runs static security analysis, and Dependabot opens weekly update PRs for packages, Actions and base images.

## Applications & tracker

- **Application flow:** the coach saves the job, then runs `resume-tailor` and `motivation-letter-writer` in parallel. The tailor picks the base resume variant closest to the role. Both `.docx` files use that variant's Word styling (fonts, margins, section rules, bullets) and land in `data/resume/tailored/<Company>/<Job_Function>/`. Re-running overwrites them.
- **Excel tracker:** `data/job_applications.xlsx` is rewritten whenever a job changes. You can edit it directly (Status dropdown, Applied Date, Notes) or add rows for applications made outside the system (leave Job ID empty). Your edits are imported the next time the app reads jobs. Rows are never deleted; set the status to `archived` instead. Setting status `applied` without a date fills in today.
- `python -m jobhunt tracker` (or `/tracker`) rebuilds and opens the workbook.

## Target companies (Netherlands)

`data/target_companies.json` lists 47 large Dutch employers across banking, fintech, trading, insurance, Brainport high-tech, tech, e-commerce, telecom, energy and consumer goods. The 21 with a public jobs API (Greenhouse, Lever, SmartRecruiters, Ashby, Workday; for example ING, Rabobank, Philips, Shell, Adyen, Booking-adjacent tech, IMC, Coolblue, KPN) are queried in parallel and filtered to Dutch locations. The rest (ABN AMRO, ASML, Booking.com, NXP and others) are covered with web search on their careers site or domain. To add a company, append an entry. Set `"enabled": false` to pause one.

## Learning from your decisions

- Tell the coach what you decided and why ("applied to X because...", "not applying to Y, they need fluent Dutch", "no consulting firms", "got an interview at Z"). Or use `/applied <id>` and `/skip <id>`, which ask for the reason. Or type it in the tracker's **Decision Reason** column.
- Each decision is logged to `data/decisions.jsonl` along with a snapshot of the job.
- Every 3 decisions, or when you type `/reflect`, the coach rewrites `data/learned_preferences.md`. That file has dealbreakers, attractors, soft preferences, what worked, and open questions. Each item carries an evidence count and a confidence level.
- The coach reads the learned preferences at the start of every session, and every subagent gets them through `get_candidate_profile`. The job finder treats dealbreakers as filters, weighs preferences in its fit score, and tells you which jobs it excluded because of what it learned.
- `/learned` shows the current file. You can also edit it by hand. `profile.md` always wins on a conflict.

## Extending

- **New agent:** add an `AgentDefinition` to `SUBAGENTS` in `agents.py` and mention it in `COACH_PROMPT`.
- **New job source:** add a fetcher plus an `@tool` in `tools.py` and append it to `ALL_TOOLS`. All `mcp__jobhunt__*` tools are auto-allowed.
- **Ideas:** salary-negotiation coach, LinkedIn profile optimizer, application auto-fill (with a browser MCP server), scheduled daily job digests.
