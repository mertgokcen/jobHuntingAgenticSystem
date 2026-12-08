# How to Use Your Job-Hunting Assistant

A step-by-step guide to every feature. Where it says **type**, you type that into the Terminal or the assistant's chat.

---

## 1. Start the assistant

1. Open **Terminal**: press `⌘ + Space`, type `Terminal`, press Enter. (Or, in VS Code: menu **Terminal → New Terminal**.)
2. Type this line and press Enter (it moves into the project folder):

       cd ~/Desktop/jobHuntingAgenticSystem

3. Type this line and press Enter (it starts the assistant):

       ./jobhunt.sh

4. You'll see the welcome screen, a list of commands, and a prompt `You ›`. Type in plain English and press Enter.
5. To stop, type `/quit` (or press `Ctrl + C`).

> **Copy only the command itself.** Throughout this guide, command boxes contain just what to type. If you open this file as raw text, don't copy the ```` ``` ```` lines around code blocks; the Terminal treats backticks as a command.
> **Ended up at a `bash-3.2$` prompt?** Type `exit` and press Enter to get back to your normal Terminal, then start again at step 2.
> **First time only:** if you get "permission denied", type `chmod +x jobhunt.sh` once.
> If you're asked to log in, make sure Claude Code is signed in (it uses the same login), or set an API key with `export ANTHROPIC_API_KEY=...`.
> To clear the Terminal screen, type `clear` or press `⌘ + K`.

Each time you start it, the assistant prints the name of the session log file (see section 11).

---

## 2. Set up once before your first search

| What | Where | Notes |
|---|---|---|
| Your profile | `data/profile.md` | Target roles, location, visa, salary, strengths. **All agents read this.** Keep it up to date. |
| Your base resumes | `data/resume/` | Your Word resumes (AI, Business Analyst, Data, Generic, Software). The tailoring agent picks the closest one for each job and copies its layout. |
| Target companies | `data/target_companies.json` | 47 big Dutch employers. Add or remove companies, or pause one with `"enabled": false`. |

If something is missing or unfilled, the assistant warns you at startup.

---

## 3. Find jobs

Just ask the coach. Examples:

```
find data engineer and AI engineer jobs in the Netherlands
search the banks for python roles
check ASML, Philips and NXP for junior software engineer jobs
look for business analyst jobs at fintech companies in Amsterdam
find hybrid jobs within 1 hour of Eindhoven
```

**What happens:**
1. The coach hands the search to the **job-finder** agent.
2. The job finder reads your profile, your resumes, what it has learned about you (section 8), and the jobs already in your tracker.
3. It searches your target companies first. 21 of them are queried directly through their job systems (ING, Rabobank, Philips, Shell, Adyen, Coolblue, KPN and others). The rest (ABN AMRO, ASML, Booking.com and others) are covered by web search. Then it searches public job boards and the wider web.
4. It reads the full posting of each promising job and scores how well it fits you (0–100).
5. Jobs scoring **60 or higher** are saved to your tracker with status `found`.
6. You get a ranked table: **id**, company, role, location, fit score, the reason, and a link. It also lists any jobs it excluded because of a learned preference.

The **id** (e.g. `3f2a9c1d`) is how you refer to a job in every other command.

**See your saved jobs:** type `/jobs` (or `/jobs found`, `/jobs applied`, …)

---

## 4. Prepare an application (tailored resume + motivation letter)

```
prepare my application for 3f2a9c1d
```

**What happens:** two agents work in parallel:
- **resume-tailor** picks your best-matching base resume, rewrites it for this job, and keeps your Word layout.
- **motivation-letter-writer** writes a 250–350-word letter for this company and role.

**Where the files go:**
```
data/resume/tailored/<Company>/<Job_Function>/
    <Your_Name>_Resume_<Company>.docx
    <Your_Name>_Motivation_Letter_<Company>.docx
    (+ .md copies of the resume and letter)
```
Their paths are also written into the Excel tracker.

**Job postings are not stored.** Only the link and a short summary of the key requirements are kept in the tracker. The writers read the live posting when they create your documents. If you want a copy of a posting, save it yourself (e.g. print to PDF) before it goes offline.

**Want changes?** Just ask:
```
make the letter for 3f2a9c1d shorter and mention my thesis
redo the resume for 3f2a9c1d using my AI resume as the base
```
⚠️ Regenerating **overwrites** the .docx. If you edited it by hand in Word, copy it somewhere else first.

The agents never invent experience. Always read both documents before you send them.

---

## 5. Record what you decided (and why)

This is how the assistant learns your taste. Do it every time you apply or decide not to.

**In chat (easiest):**
```
I applied to 3f2a9c1d, I like that it's banking and Python-heavy
not applying to 7b21e0aa, they require fluent Dutch
no consulting firms please
I got an interview invite from Adyen
ING rejected me
```

**With commands:** each one asks you "why?" (press Enter to skip):
```
/applied 3f2a9c1d              applied today
/applied 3f2a9c1d 2026-12-01   applied on a specific date
/skip 7b21e0aa                 decided not to apply
```

**In Excel:** change the **Status** and type in the **Decision Reason** column (section 7).

Each decision updates the tracker status and is added to `data/decisions.jsonl`.

---

## 6. Research a company

```
research Adyen for job 3f2a9c1d
research the companies of all my shortlisted jobs
```
The **company-researcher** writes a brief covering products, recent news, tech stack, culture, interview process, smart questions to ask, and talking points. It's saved in `output/`.

---

## 7. Track applications in Excel

**Open it:** type `/tracker`. This rebuilds the file and opens it in Excel. The file is `data/job_applications.xlsx`.

| Column | Meaning |
|---|---|
| Job ID | Reference used in commands (don't change it) |
| Company · Job Function · Location | The job |
| Status | `found`, `shortlisted`, `applied`, `interviewing`, `offer`, `rejected`, `archived` (dropdown) |
| Applied Date | Filled with today automatically when status becomes `applied` |
| Decision Reason | Why you applied or skipped (the assistant learns from this) |
| Fit Score | 0–100, from the job finder |
| Tailored Resume · Motivation Letter | Click to open the .docx |
| Job URL · Saved Date · Notes | |

The **Summary** sheet counts jobs per status.

**You can edit it directly.** Save the file and the assistant picks up your changes next time it reads the tracker:
- Change a status, applied date, decision reason or notes.
- **Add a row** for an application you made somewhere else: fill in Company, Job Function and Status, and leave **Job ID empty**. It gets an id automatically.
- **Don't delete rows.** Set the status to `archived` instead (a deleted row comes back).

Without opening Excel, you can also type `/jobs` in the chat, or run `./jobhunt.sh jobs` from Terminal.

---

## 8. Let the assistant learn your preferences

- Every **3 decisions**, the coach reviews them all and rewrites `data/learned_preferences.md`. It tells you in two or three lines what it learned.
- The file has: **Dealbreakers** (hard filters), **Strong attractors**, **Soft preferences**, **What has worked** (which applications led to interviews), and **Open questions** for you. Each point shows how many decisions support it and how confident the coach is.
- The job finder uses it to filter and score jobs, and the writers use it too.
- When the coach sees a pattern, or a conflict with your profile, it asks you instead of guessing.

| Type | To |
|---|---|
| `/learned` | See what it has learned so far |
| `/reflect` | Make it re-learn from all decisions right now |

You can edit `data/learned_preferences.md` yourself. Old versions are kept in `data/learned_history/`. **Your `profile.md` always overrides learned preferences.**

---

## 9. Questions for you and issues to check

The agents keep two to-do lists for you, separate from the session logs:

| File | What's in it | Example |
|---|---|---|
| `data/open_questions.md` | Things an agent was **unsure you'd accept**. It asks instead of guessing, and notes what it assumed for now. | *"Q2 · This role requires on-call weeks. Is that OK?"*, *"Should I save medior roles asking for 3+ years?"* |
| `data/issues_to_check.md` | **Errors**: websites that wouldn't open, blocked pages, expired postings, failed searches. Includes the links and what you can do. | *"I1 · Pages on rabobank.jobs could not be opened (HTTP 404)"*, followed by the list of pages |

**How to handle them:**
- At startup you'll see e.g. `📋 2 open question(s) for you (/questions) · 1 issue(s) to check (/issues)`.
- `/questions` lists open questions. **Answer in the chat**, e.g. `Q2: yes, on-call is fine if it's paid`. The coach stores your answer, and it also teaches the coach your preferences (section 8).
- `/issues` lists open issues. Check them yourself in your browser, then type `/done I1` (optionally with a note: `/done I1 checked, job is closed`).
- The coach also brings up open questions at natural moments (at most three at a time) and mentions new issues after a search.
- Failed page loads are logged automatically, one issue per website, so a blocked site doesn't flood the list.

---

## 10. Practise interviews

**From the chat:**
```
/interview hr 3f2a9c1d                         HR / behavioural interview for that job
/interview tech 3f2a9c1d                       technical interview
/interview tech 3f2a9c1d system design         technical, with a focus area
/interview hr                                  general practice, no specific job
```

**Or straight from Terminal:**
```bash
./jobhunt.sh interview hr --job 3f2a9c1d
./jobhunt.sh interview tech --job 3f2a9c1d --focus "SQL and data modelling"
```

**During the interview:**
- The interviewer asks one question at a time, based on your resume and the job. Answer as you would in a real interview.
- **Long or multi-line answers (e.g. code):** type `"""` and press Enter, paste or type your answer, then type `"""` on its own line.
- `/end` finishes and gives you a **scored report**: a verdict, scores per skill, feedback on each answer, and drills to practise. It's saved in `output/`.
- `/abort` quits without a report.

---

## 11. Session logs (what exactly happened)

Every session is recorded in `logs/`, named by when it started: **`logs/MM_DD_YY_HH_MM.md`** (e.g. `logs/12_06_26_14_05.md`).

The log contains, with timestamps:
- everything you typed, and every reply
- each time the coach **handed work to an agent**, with the exact instructions it gave
- each **tool call**: its input, its output, and a headline such as *"Found 84 matching roles at 2 companies…"*
- each agent's final report
- the time and cost of every turn
- a **summary** at the end: duration, total cost, agents used, jobs saved, documents created, decisions logged, questions and issues logged

Open a log in VS Code and press `⌘ + Shift + V` for a formatted preview. Very long tool outputs, such as full job descriptions, are cut after about 6,000 characters.

---

## 12. All commands

| In the chat | Does |
|---|---|
| *(any sentence)* | Talk to the coach |
| `/jobs [status]` | Show tracked jobs |
| `/tracker` | Rebuild and open the Excel tracker |
| `/applied <id> [YYYY-MM-DD]` | Mark as applied and give a reason |
| `/skip <id>` | Decide not to apply and give a reason |
| `/learned` | Show learned preferences |
| `/reflect` | Re-learn from all decisions now |
| `/questions` | Open questions the agents want you to answer (answer in chat: `Q2: …`) |
| `/issues` | Errors to check yourself |
| `/done <I#> [note]` | Mark an issue as handled |
| `/interview hr\|tech [id] [focus]` | Mock interview |
| `/new` | Start a fresh conversation. The coach forgets the chat but keeps the tracker, learned preferences and files. |
| `/help` | Show the command list |
| `/quit` | Exit and save the session log |

| In Terminal | Does |
|---|---|
| `./jobhunt.sh` | Start the assistant |
| `./jobhunt.sh jobs` | Print the tracker |
| `./jobhunt.sh tracker` | Rebuild and open the Excel tracker |
| `./jobhunt.sh interview hr --job <id>` | Start a mock interview directly |

---

## 13. Where everything lives

```
data/profile.md                  your profile (you edit)
data/resume/                     your base resumes (you edit)
data/resume/tailored/            generated resumes + motivation letters
data/target_companies.json       companies to search (you edit)
data/open_questions.md           questions the agents want you to answer
data/issues_to_check.md          errors / pages to check yourself
data/job_applications.xlsx       Excel tracker
data/jobs.json                   tracker data (managed by the app)
data/decisions.jsonl             every decision + reason
data/learned_preferences.md      what the coach has learned
output/                          research briefs, resume notes, interview reports
logs/                            one log per session
```

---

## 14. Costs, usage limits and tips

- **No per-token bill.** The assistant uses your Claude Code login, so its work counts toward your Claude plan's **5-hour usage limit**, the same limit Claude Code itself uses. The dollar amounts shown are API-equivalent estimates. Check your real usage with `/usage` in Claude Code or **Settings → Usage** on claude.ai.
- Each turn shows e.g. `(5 turns · 90s · this turn $0.61 · session $2.40)`. "This turn" is the cost of your last message; "session" is everything since you started the app.
- **Models:** the job finder runs on **Sonnet 5.5** (cheaper, good at searching and triage). The coach, resume and letter writers and interviewers run on **Opus 5.5** (best writing). To change them:
  ```
  JOBHUNT_SEARCH_MODEL=claude-haiku-5-5 ./jobhunt.sh      # even cheaper job search
  JOBHUNT_MODEL=claude-sonnet-5-5 ./jobhunt.sh            # everything else on Sonnet too
  ```
- **Searches are budgeted.** Each job-finder run does at most 8 web searches and 10 full-posting reads, and it filters by title, location and date before reading any posting.
- **Be specific.** "Data engineer jobs at banks posted this week" costs a fraction of "search for jobs". For broad requests, the coach searches your top two or three roles first and offers to continue.
- **Use `/new` when a conversation gets long.** Everything earlier in a conversation is re-read on every turn, so long sessions get more expensive per message.
- **Hit the limit?** The message tells you when it resets. Optionally, you can give the app its own API key so it doesn't use your plan's allowance: add `export ANTHROPIC_API_KEY=...` to `jobhunt.sh`. It's then billed per use, separately from your plan.

---

## 15. Troubleshooting

| Problem | Fix |
|---|---|
| `permission denied: ./jobhunt.sh` | Run `chmod +x jobhunt.sh` |
| `No such file .venv/...` | Run the setup: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` |
| Login or authentication error | Sign in to Claude Code, or `export ANTHROPIC_API_KEY=...` before starting |
| Excel changes not picked up | Make sure you **saved** the file in Excel |
| A company returns errors in searches | Its careers site changed. Edit or disable it in `data/target_companies.json`, or tell the coach "check <company>'s careers page" |
| A tailored document looks off | Open the `.md` copy next to it to see the raw text, or ask the coach to regenerate it |
