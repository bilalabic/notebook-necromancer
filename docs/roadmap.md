# Notebook Necromancer — Setup and Roadmap

Ilynt Labs · Kiroween 2026

> **Shipped status (2026-12-04):** This roadmap was written on 2026-12-02 before implementation started and is kept intact as historical planning context. Differences in the shipped build: **10** specs landed instead of 9 (`worker-foundation` was added as the shared core layer), **9** curated demo papers were run end-to-end in M5 ([docs/deploy-status.md](deploy-status.md), with **10** public papers currently live on the board), and `necromancer-crew` consolidated onto **1** fail-closed hook (`necro-guard`) and **11** skills (`3` original + `8` vendored).

## Summary

**Deadline:** December 4, 14:00 PT = **December 5, 01:00 Istanbul time (UTC+3)**. Target submission: December 4, 23:00 Istanbul time. **Scope is never cut for time.** Every feature in `docs/product.md` is in the plan; speed comes from Kiro Crew's parallel execution (3 concurrent Task Runner runs, sub-agents, a night shift).

**Division of labor:**

- **Kiro IDE = the brain.** Specs, steering and hooks are written here; architecture decisions are made here. Judges see all of it in `/.kiro`.
- **Kiro Crew = the hands and the night shift.** Executes spec tasks with the Task Runner, tests and commits each step, works while the human sleeps, and reports over Telegram.
- **Human = decision maker and final approval.** Reviews the diff at the end of each milestone and picks the demo data.
- **Claude Code and Antigravity = backup only.** The rules do not ban other AI tools, but "insufficient use of Kiro" is grounds for disqualification. Kiro writes the product code; other tools are used only for a second opinion when stuck, research and design import, and every use is disclosed.

**Key decisions:**

- Panel: Next.js + Supabase (database and auth), deployed on Vercel.
- Engine (workers + sandbox): Python + Docker, defined in `docker-compose.yml`.
- Development: everything runs natively on Windows 11 (32 GB RAM), no WSL. Docker Desktop runs the containers.
- After submission: the engine moves to an AWS EC2 t4g.large for the judging period.
- Product models: OpenAI API (gpt-5.4 for repair, gpt-5.4-mini for extraction).
- Development models: Claude models inside Kiro and Kiro Crew (8,000 Kiro credits).
- Design: Google Stitch, exported as `DESIGN.md` into Kiro steering.

## Tool roles and rule compliance

**What the rules say:**

- The app must be built with Kiro (IDE, CLI, Web and/or Crew) between October 30 and December 4. Insufficient use of Kiro is grounds for disqualification at the judges' discretion.
- Other AI tools are not explicitly banned, but any pre-existing code or work used must be disclosed.
- The repo must have `/.kiro` at the project root; adding it to `.gitignore` can disqualify the entry. The repo must be public and carry an open source license visible in the About section.
- The technical score looks at how skillfully and how variedly Kiro is used; experimentation is a plus.
- Best Kiro Crew App requires a separate public GitHub repo and a feature write-up; the app must be newly created during the submission period.

**Division of labor:**

| Tool | Role | Why |
| --- | --- | --- |
| Kiro IDE | Spec writing (requirements, design, tasks), steering, IDE hooks, property-based tests, architecture decisions | Everything judges will see in `/.kiro` is produced here |
| Kiro Crew | Executing spec tasks with the Task Runner, night shift, demo paper scouting, GitHub management, notifications; also the product's own scheduling and notification layer | Crew testing and committing every successful step proves Kiro usage in the git history |
| Kiro CLI | The agent engine behind Crew; quick terminal tasks | Ships with Crew |
| Claude Code | Second opinion when stuck, independent code review | A different pair of eyes on what Kiro wrote |
| Antigravity | Direct import of Stitch designs, Google-side (Colab MCP) experiments | One of Stitch's native export targets |
| Google Stitch | Screen designs and `DESIGN.md` | Free, exportable to code via MCP |
| Claude (chat) | Product document, brand and screen drafts, write-up and video script | Design and text |

**Golden rule:** Kiro (IDE or Crew) writes the product code. Anything written with Claude Code or Antigravity stays in a separate commit and is disclosed in `docs/disclosure.md` (the single disclosure record) and in the Kiro write-up under "Other tools". Commit messages stay neutral: no tool names or attribution.

## Repo structure and Kiro IDE setup

### Two repos

- **`notebook-necromancer`** (main product, Resurrection category): panel, workers, sandbox, MCP server, recipes.
- **`necromancer-crew`** (Best Kiro Crew App): the Crew bot, agent definitions, skills, hooks, heartbeat and schedule definitions, setup guide. Connects to the main product through Crew but can also be installed and run on its own.

Both live under the `bilalabic` GitHub account, are public, and are licensed under Apache-2.0 (its patent clause makes it safer than MIT for a product sold to institutions).

### Main repo tree

```
notebook-necromancer/
├── .kiro/
│   ├── steering/      # product, tech, structure, rules, design, kiroween
│   ├── specs/         # requirements, design, tasks per feature
│   ├── hooks/         # IDE hooks
│   ├── agents/        # workspace custom agents and their prompts
│   └── settings/      # mcp.json, cli.json
├── apps/web/          # Next.js panel
├── services/worker/   # Python: resolver, pulses, repairer, verifier, reporter
├── services/sandbox/  # Docker images and execution policy
├── packages/necromancer-mcp/
├── recipes/           # open recipe library (YAML)
├── supabase/          # schema and migrations
├── demo/              # demo papers and recorded runs
├── scripts/           # Python helper scripts used by hooks and CI
├── docs/              # product, roadmap, architecture, Kiro write-up, disclosure
└── LICENSE
```

### Steering files (`.kiro/steering/`)

| File | Contents |
| --- | --- |
| `product.md` | What we do, for whom, the honesty rules; a summary of the product document |
| `tech.md` | Tech stack, versions, code style, test commands |
| `structure.md` | Folder layout, naming, module boundaries |
| `necro-rules.md` | Invariant rules: never fabricate data; never write target numbers into code; never touch scientific cells; the repairer cannot read the `claims` table; every fix is tried in the sandbox |
| `design.md` | `DESIGN.md` from Stitch: colors, typography, component rules |
| `kiroween.md` | `/.kiro` never goes into gitignore; commit message format; disclosure of other tool use; Windows development notes |

### Specs (`.kiro/specs/`)

Each with requirements (acceptance criteria in EARS format), design and tasks files:

1. `resolver`: from paper, person, institution and sub-unit to code and data links; Kaggle and Colab adapters
2. `link-pulse`: HTTP checks, Wayback, Zenodo, Software Heritage
3. `code-pulse`: dependency extraction, time machine, environment cache, sandbox execution
4. `repair-loop`: error signature, recipes, repair agent, cell protection
5. `verifier`: claim extraction, mapping, numeric and visual comparison, cheat check
6. `reports`: report JSON, diffing, PDF
7. `web-panel`: sign-in (GitHub, Google, email, ORCID), adding targets, board, report page
8. `scheduler-events`: event trigger (PyPI and Python version tracking), catching up on missed jobs
9. `necromancer-mcp`: MCP server that gathers external source tools

The engine (1–6, 8, 9) is built spec-driven; the panel's visual polish is done with vibe coding. The Kiro write-up explains this split and why; it is exactly one of the questions judges ask.

### IDE hooks (`.kiro/hooks/`)

All hook commands call Python scripts under `scripts/` (Windows development; avoids shell differences).

- **Static check on save:** ruff and mypy run when a Python file is saved.
- **Smoke test when a task finishes:** The related tests run when a spec task is completed.
- **Rule guard:** When a file under `services/worker` changes, repair-agent code is scanned for any access to the `claims` table.
- **Recipe validator:** When a new YAML is added under `recipes/`, it is schema-checked.
- **Docs updater:** When a spec's design file changes, `docs/architecture.md` is updated.

### MCP servers (`.kiro/settings/mcp.json`)

| Server | Purpose |
| --- | --- |
| GitHub | Issue, milestone and PR management; reading demo papers' repos |
| Kaggle (official, remote) | Pulling Kaggle notebooks and data sources |
| Google Stitch | Bringing designs and `DESIGN.md` into Kiro |
| Playwright | Testing the panel in a browser, demo screenshots |
| necromancer-mcp (ours) | Wayback, Software Heritage, Zenodo, arXiv, OpenAlex tools |
| Supabase | Schema and migration management |

### Property-based tests

With Hypothesis in Python; they test the four invariants from the product document (cell protection, date cutoff, no target numbers in prompts, "data missing" is never "replicated") and that link checks are idempotent. Every test references the requirement ID it covers.

## Kiro Crew setup

### Where it runs

**During development, everything runs natively on Windows 11; WSL is not used** (32 GB RAM). Crew supports Windows natively, and the simplest path is the signed desktop installer; it updates itself in place and ships with a tested copy of Kiro CLI. Running Crew in WSL with Kiro IDE on Windows would mean two separate `~/.kiro` folders, two filesystems and slow file watching.

- **The product runs on Linux, development happens on Windows:** The worker and sandbox are Docker containers; Docker Desktop runs them on Linux. Moving to a server later is the same `docker compose up`.
- **Repo on the Windows filesystem:** `C:\Users\bilal\projects\KiroWeen\notebook-necromancer`. Kiro IDE and Crew look at the same folder.
- **Line endings:** `.gitattributes` pins text files to LF; otherwise scripts inside containers break on CRLF.
- **Hooks and scripts in Python:** All hook commands are `python scripts/...py` to avoid shell differences.
- **How Crew runs:** The gateway runs while the desktop app is open; the app stays open during the night shift. Windows has no systemd, and Kiro's docs do not describe a Windows service install.
- **Sleep off:** When plugged in, sleep is set to "Never" and closing the lid does "Nothing".
- **Known Windows limitation:** `pod api` is not available on Windows; we do not need it.

### Setup steps

```text
1. Install Docker Desktop (keep the WSL2 engine on; it is used in the background for containers).
2. Install the Kiro Crew desktop app (signed Windows installer, kiro.dev/docs/crew).
3. On first launch the dashboard guides Kiro CLI installation and Kiro sign-in;
   sign in with the account that holds the 8,000 credits.
4. In the setup wizard, choose the data folder and the agent.
5. Dashboard: http://localhost:5476
6. Settings → Workspace: C:\Users\bilal\projects\KiroWeen\notebook-necromancer
```

Never expose the dashboard directly to the internet.

### After submission: the judging period

Judges try the app from the working URL between December 16 and January 29. The panel (Vercel) and the database (Supabase) are already in the cloud on free tiers; only the **engine** (worker + Docker sandbox) needs to be up somewhere 24/7.

1. **December 4, 15:00–16:00:** Launch an AWS EC2 t4g.large (ARM, 2 vCPU / 8 GB). `git clone`, `.env` and `docker compose up`. Point the panel's worker address to the server. This happens before the video, so the demo is recorded from the real environment.
2. **Crew can stay on the laptop:** The product's scheduled checks also run on the server worker's own scheduler (the "missed jobs" rule in the architecture). When Crew is on, it sends the notifications.
3. **Cost protection:** A daily run limit per account for judges and visitors, and a monthly spending cap on the OpenAI side. When exceeded, requests say "queued" and the system does not crash.
4. **If the engine goes down:** The panel still works; the real reports of the 30 demo papers are always visible and new requests wait in the queue. A heartbeat sends a Telegram alert.
5. **Budget:** $200 of AWS credit: about $100 for EC2 over two months, $100 buffer. The account is less than a month old, so the 6-month free plan window covers the judging period; upgrade to the paid plan if needed. A $150 AWS Budgets alarm is set.

### Channels

- **Telegram (main channel):** Create a bot with BotFather and give the token to Crew. The human assigns work to Crew from the phone and receives progress updates.
- **Slack (for the product demo):** The product's "broken, fix ready" notification is shown in Slack in the video; it is the real channel for lab and institutional users.

### Skills

Crew skills live under `~/.kiro/crew/skills/<name>/SKILL.md`; the front matter has `name`, `description`, `triggers` and `always` fields. Their sources are kept in `necromancer-crew/skills/`, and a setup script copies them into the Crew folder, so judges see them in the repo. Crew can also import skills from a public GitHub repo (Settings → Skills → Discover); that is the install path for our users.

| Skill | Loading | What it teaches |
| --- | --- | --- |
| `necro-rules` | Always (`always: true`) | The invariant rules; Crew's counterpart of the `necro-rules.md` steering file |
| `recipe-apply` | On demand | Extracting an error signature, searching recipes, applying one, recording the result |
| `paper-scout` | On demand | Demo paper selection criteria and the candidate table format |
| `spec-to-issues` | On demand | Turning spec tasks into labeled GitHub issues |
| `report-voice` | On demand | Report tone: no blame, evidence first, short |
| `kiroween-submission` | Triggered (`submit`, `devpost`) | The submission checklist |

### MCP

In Crew, servers are added under Customize → MCP Servers. "Discover & Sync" scans existing MCP configuration files and adds new servers, and "Probe All" checks that each one responds, so Crew uses the same list as the IDE's `mcp.json`. GitHub and Google connections are made under Settings → Connections.

**Note:** Kiro Powers are listed in Crew 0.13, but their skills and MCP servers are not loaded into sessions yet. We do not plan to use Powers on the Crew side.

### Hooks

Crew hooks live in `~/.kiro/crew/hooks.json`; the events are `AgentSpawn`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse` and `Stop`. For `PreToolUse`, exit code 0 allows, 2 denies and sends stderr to the model; a timeout or crash also blocks. Hook commands are Python scripts.

- **Blind repair gate (`PreToolUse`, all tools):** Denies with exit 2 if the content the repairer wants to write contains one of the paper's target values.
- **Dangerous command gate (`PreToolUse`, shell):** Denies commands such as `rm -rf`, `git push --force` and reading secret files.
- **Context injection (`AgentSpawn`):** Adds the current task status and the deadline to every new session.
- **Do not stop early (`Stop`):** Prevents the agent from ending its turn while tests are red, and makes it continue.

**Caution:** A `PreToolUse` hook can only block when the gateway controls approval; if Kiro CLI has already approved the call, the hook can only report it. So the repair agent is never run in auto-approve mode. The same rules are also enforced in code by the product's own verifier; the hook is an extra layer.

### Heartbeats and scheduled jobs

| Type | What | Frequency |
| --- | --- | --- |
| Heartbeat | Is GitHub Actions red? | 15 min |
| Heartbeat | Are the panel (Vercel) and the worker up? | 10 min |
| Heartbeat | Has the Task Runner made no progress for 60 minutes? | 15 min |
| Scheduled | Progress summary to Telegram | Every 2 hours |
| Scheduled | Start the night queue | Every night at 01:30 |
| Product | Link pulse | Weekly (user-configurable) |
| Product | Code pulse | Monthly and event-driven |

Scheduled jobs are stored in `crons.json`. The product part of this file also lives in the `necromancer-crew` repo.

### Task Runner

Splits a spec's `tasks.md` into steps and runs each step in its own session. If tests pass, the step is committed; a separate reviewer session checks the actual diff, and if it fails, the commit is reverted and the step is retried.

```bash
kirocrew run .kiro/specs/code-pulse/tasks.md
```

- At most 3 concurrent runs, each on its own git branch. Independent specs run in parallel.
- 3 retries per step, 2 replans per run, at most 50 tasks. Specs are kept under 50 tasks.
- Irreversible steps such as migrations and data deletion get an approval gate; these gates stop even in auto-approve mode.

## Agent team

### Structure

Crew has two concepts. A **bot** is a persistent agent that owns a goal; it has its own threads, memory and workspace and delegates long jobs to "workers" that run in separate sessions. A **custom agent** is a reusable configuration: model, prompt, tools and permissions.

We run one bot with six specialist agents:

- **Bot: `necro-pm`** — Owns the project. Tracks milestones, assigns work to the specialists, talks to the human over Telegram, and asks when stuck. When the bot wants to change its own settings, it sends an approval card; nothing changes until the human approves.
- **Specialists:** The six agents in the table below. Their definitions live under `.kiro/agents/` as workspace agents; since they are under version control, judges see them too.

### Roles and models

Credit multipliers are from Kiro's current models page. The whole team runs on Claude models. Sonnet writes the code and Opus reviews it: a stronger model, at a higher reasoning level, with read-only access.

| Agent | Job | Model | Multiplier | Tools |
| --- | --- | --- | --- | --- |
| `necro-pm` (bot) | Planning, assignment, reporting | Claude Sonnet 5.5 | 1.3x | GitHub MCP, Telegram, scheduler |
| `necro-architect` | Writing specs, design review, hard bugs | Claude Opus 5.5 | 2.0x | Read, write (only `.kiro/` and `docs/`) |
| `necro-builder` | Implements Task Runner steps | Claude Sonnet 5.5 | 1.3x | Read, write, shell (limited by its permission rules) |
| `necro-reviewer` | Diff review, rule-violation hunter | Claude Opus 5.5 | 2.0x | Read and git only |
| `necro-tester` | Writing tests and property-based tests, running tests | Claude Sonnet 5.5 | 1.3x | Read, write (only `tests/`), shell |
| `necro-scout` | Demo paper scouting, link and repo checks | Claude Haiku 5.5 | 0.06x | Web, necromancer-mcp, GitHub MCP |
| `necro-designer` | Builds panel screens according to `DESIGN.md` | Claude Sonnet 5.5 | 1.3x | Read, write (only `apps/web/`), Stitch MCP, Playwright |

**Reasoning effort:** Kiro's levels are `low`, `medium`, `high`, `xhigh` and `max`. Effort is set per model, not per agent, so it is written workspace-wide via `chat.modelDefaults` in `.kiro/settings/cli.json`:

- **Opus 5.5 → `xhigh`:** architect and reviewer. Spec quality and catching rule violations decide everything.
- **Sonnet 5.5 → `high`:** builder, tester, designer, necro-pm. Tests are the safety net, so the tester runs on Sonnet too.
- **Haiku 5.5 → `low`:** scout. High volume, low cost.

For a hard bug, use `/effort max` within the session and return to the default afterwards.

**Credits:** 8,000 in total (4,000 from the hackathon and 4,000 from the personal plan). necro-pm reports spending over Telegram after every night shift. If spending passes 5,000, the downgrade order kicks in: `necro-pm` and `necro-designer` move to Auto, `necro-reviewer` moves to Sonnet 5.5. `necro-architect` is downgraded last; spec quality decides everything.

**The product's own models** are separate and spend no Kiro credits. When the product runs (a user or judge pastes a link), the engine uses the OpenAI API's free daily quota tied to data sharing:

- **Large models, 250K tokens per day:** The repair agent uses `gpt-5.4`. Errors with no matching recipe and figure comparison go here.
- **Small models, 2.5M tokens per day:** `gpt-5.4-mini`. Claim extraction, cell labeling (plumbing / scientific), error summaries and report text.

Safeguards:

- **Privacy:** This quota depends on sharing API traffic with OpenAI. That is fine for public papers, but journal submissions are confidential. So there are two API keys: public work uses a project with data sharing on, confidential submissions use a project with data sharing off (paid, small volume). Confirm in the OpenAI dashboard that sharing can be set per project.
- **Quota guard:** The engine keeps a daily token counter; at 90% of the quota, new repairs are queued for the next day. A monthly spending cap is set in OpenAI so an overrun never causes a surprise bill.
- **Provider independence:** The model choice is a single setting; switching to Claude or another model later needs no code change.

### Example agent definition

The real definitions are in `.kiro/agents/<name>.json` (Kiro IDE 1.0 / CLI V3 format, checked with `kiro-cli agent validate`). A shortened excerpt of the reviewer:

```json
{
  "name": "necro-reviewer",
  "description": "Reviews diffs against the Necromancer invariants. Read-only.",
  "model": "claude-opus-5.5",
  "prompt": "file://./prompts/necro-reviewer.md",
  "tools": ["read", "shell"],
  "permissions": {
    "rules": [
      { "capability": "shell", "match": ["git diff *", "git log *", "git show *"], "effect": "allow" },
      { "capability": "shell", "match": ["*"], "exclude": ["git diff *", "git log *", "git show *"], "effect": "deny" },
      { "capability": "fs_write", "match": ["**"], "effect": "deny" }
    ]
  }
}
```

`prompt` paths resolve relative to the agent file. Rules resolve deny > ask > allow, so "only X" is a deny on everything with X excluded.

Workspace steering in `.kiro/steering/` always loads for custom agents too (and Crew reads the same folder), so agents do not list the always-on steering files in `resources`; listing them loads each file twice. Only `necro-designer` lists `design.md`, because that file is `fileMatch`-scoped to `apps/web/**`.

### Prompts

Prompts live under `.kiro/agents/prompts/`. Their cores:

```text
# necro-pm
You own the Notebook Necromancer delivery. Source of truth: .kiro/specs and GitHub milestones.
Every 2 hours, post a 5-line status to Telegram: done, running, blocked, next, risk.
Never mark an issue done without a green test run and a reviewer pass.
Ask the human before: schema migrations, deleting files, changing scope, spending >20% of remaining credits.

# necro-architect
Write specs in EARS format. Every requirement must map to at least one test.
Prefer boring, proven designs. Flag any design that lets the repair agent see target numbers.
Keep each tasks.md under 40 tasks, each task completable in one session.

# necro-builder
Implement exactly one task at a time from tasks.md. Smallest diff that passes the tests.
Never edit files outside the task's scope. Never hardcode values from papers.
If a task is ambiguous, stop and ask necro-pm instead of guessing.

# necro-reviewer
You are read-only. Review the git diff against .kiro/steering/necro-rules.md.
Block on: scientific-cell edits, target numbers in code or prompts, missing tests, secrets.
Output: PASS or BLOCK with file:line and one-sentence reason per issue.

# necro-tester
Write pytest + Hypothesis tests that pin the invariants listed in requirements.md.
Each test names the requirement ID it covers. Prefer property tests for parsers and comparators.

# necro-scout
Find real papers with public Jupyter notebooks that run on CPU in under 10 minutes,
are currently broken, and are fixable by plumbing only. Output a CSV: doi, repo, notebook,
error, likely fix class, has numeric claim, runtime estimate. Never modify any repo.

# necro-designer
Build screens strictly from .kiro/steering/design.md. Use shadcn/ui components.
After each screen, take a Playwright screenshot and attach it to the issue.
```

## GitHub: milestones, issues and board

Crew manages GitHub; the human only creates the milestones and labels once. `necro-pm` generates issues from spec tasks with the `spec-to-issues` skill. Every issue links to a spec task and every commit to an issue, so judges can clearly follow spec → issue → commit.

### Milestones (Istanbul time)

| Milestone | Contents | Due |
| --- | --- | --- |
| M0 · Foundation | Repos, license, `/.kiro`, steering, requirements for all 9 specs, Crew setup, CI | Dec 3 01:30 |
| M1 · Engine core | Resolver (paper, person, institution, sub-unit, Kaggle, Colab), link pulse, code pulse, sandbox, environment cache | Dec 3 13:00 |
| M2 · Repair and verification | Error signature, recipes, repair agent, cell protection, claim extraction, numeric and figure comparison, report and PDF | Dec 3 21:00 |
| M3 · Panel | Sign-in with GitHub, Google, email and ORCID; adding targets; pulse board; report page; run timeline | Dec 4 04:00 |
| M4 · Crew app | `necromancer-crew` repo, bot, skills, hooks, heartbeats, event trigger, Telegram for the team, necromancer-mcp | Dec 3 23:00 |
| M5 · Demo data | Full runs on 30 real papers; the memory scene; a "data missing" case; cost measurement | Dec 4 11:00 |
| M6 · Submission | Video, Kiro write-up, README, blog, social post, Devpost form | Dec 4 23:00 |

M3 and M4 run in parallel with M1 and M2; the Task Runner's limit of 3 concurrent runs is enough for this.

### Labels

- **Type:** `feat`, `test`, `infra`, `design`, `docs`, `bug`
- **Area:** matching the spec names (`resolver`, `link-pulse`, `code-pulse`, `repair-loop`, `verifier`, `reports`, `web-panel`, `scheduler-events`, `necromancer-mcp`, `crew`)
- **Priority:** `P0` (the demo cannot happen without it), `P1`, `P2`
- **Owner:** `agent:builder`, `agent:designer`, `agent:tester`, `human`
- **Kiro trace:** `spec-task` (generated from a spec), `vibe` (built without a spec); the ratios in the Kiro write-up are counted from these labels

### Board (GitHub Projects)

Columns: **Backlog → Ready → Crew running → In review → Done.** When the Task Runner starts a task, its card moves to "Crew running"; when the reviewer passes it, it moves to "Done". A sped-up recording of the board is one of the strongest visuals for the Kiro part of the video.

### Issue template

```markdown
## Spec
.kiro/specs/<spec>/tasks.md → Task <no>  (Requirement: R<no>)

## Acceptance criteria
- [ ] ...

## Test
<which test proves this task>

## Owner
agent:builder | agent:designer | agent:tester | human
```

### One-time setup

```bash
REPO=bilalabic/notebook-necromancer
gh api repos/$REPO/milestones -f title="M0 · Foundation" -f due_on="2026-12-02T22:30:00Z"
gh api repos/$REPO/milestones -f title="M1 · Engine core" -f due_on="2026-12-03T10:00:00Z"
# ... M2–M6 the same way (times converted to UTC)
gh label create P0 --color B60205 && gh label create spec-task --color 5319E7
# ... the other labels
```

Then tell Crew: "Use the `spec-to-issues` skill to open issues from every spec's tasks.md, assign milestones and labels, and add them to the board."

## Design process

### Design idea: the pulse line

Instead of the Halloween cliché (pumpkins, ghosts, purple and orange), a motif from the product's own language: **an ECG line.** A dead notebook is a flatline; when Necromancer resurrects it, the line starts to beat. This single motif does three jobs:

- **Theme:** Carries the Resurrection category without kitsch; judges get it in a second.
- **Product language:** "Link pulse" and "code pulse" find their visual counterpart.
- **The video's signature moment:** The flatline turning into a pulse as the report opens becomes the demo's "resurrection" scene.

**Visual language:** Dark theme first (a lab instrument feel), a single accent color in a vivid "life" green, and a limited palette for states: **Dead** (gray, flatline), **Repairable** (amber), **Revived** (green, pulse), **Data missing** (muted red). Monospace for numbers and code, a characterful serif for headings. It looks like a serious scientific tool, but tells the theme at first glance.

### Screens

1. **Landing page:** A large link box ("Paste a paper, notebook or ORCID"), a slice of the public pulse board with a live counter, how it works in three steps.
2. **Sign-in:** GitHub, Google, email link and ORCID buttons.
3. **Add target:** Paper / Person / Institution / Sub-unit tabs; an approval step for the matched author list of a sub-unit; check frequency and notification channel.
4. **Pulse board:** All monitored papers; each row has a mini pulse line, status, last check, number of open findings; filters.
5. **Report:** The pulse line and overall status at the top; finding cards (before/after diff, evidence, "tried in sandbox"); claim table (replicated / partial / not replicated); environment list; links; PDF button.
6. **Run timeline:** The state machine's steps progress live; logs, duration and cost of each step.
7. **Badge and public page:** An embeddable README badge with the paper's label and last check date (for example "Necromancer: Reproducible · Dec 3, 2026") and the paper's public health page.

### Flow

1. **Brand direction (Claude chat):** Two or three alternatives for color, typography and the pulse motif; one is chosen.
2. **Screens (Google Stitch):** 350 free generations per month. The seven screens are generated from the master prompt below plus a short addition per screen, and refined with voice or text edits.
3. **Design system:** Stitch can export its design rules as a plain-text file called `DESIGN.md`. That file becomes `.kiro/steering/design.md`; from then on Kiro follows these rules on every screen it writes. The Kiro write-up describes this as "we turned the design into a code rule through steering".
4. **Into code:** Stitch's MCP server connects to Kiro; `necro-designer` pulls the screens from there and builds them with shadcn/ui + Tailwind. Antigravity is one of Stitch's own export targets; it is the backup path if a screen gets stuck in Kiro.
5. **Check:** Playwright screenshots every screen; it is placed next to the Stitch design, and an issue is opened if they differ.

### Stitch master prompt

```text
Design a dark-first web app called "Notebook Necromancer" — a service that monitors
scientific papers' code and data, repairs broken Jupyter notebooks in a sandbox,
and reports tested fixes. Audience: researchers, journal editors, data scientists.
Tone: a serious lab instrument with a quiet resurrection theme. No pumpkins, no ghosts.
Signature motif: an ECG line. Dead = flatline (gray). Revived = live pulse (vital green).
Status palette: Dead gray, Repairable amber, Revived green, Data missing muted red.
Type: expressive serif for headings, clean sans for UI, monospace for numbers and code.
Components: data tables with inline sparkline pulses, finding cards with before/after
code diffs, claim tables (replicated / partial / not replicated), a run timeline.
Desktop 1440px first, responsive to tablet. Accessible contrast (WCAG AA).
```

## Hour-by-hour roadmap

Two lanes: the **Human** decides, writes specs and reviews; **Crew** executes and works while the human sleeps. Sleep blocks are part of the plan: Crew's night shift is scheduled exactly into those hours. Times are Istanbul time.

| Time | Human | Crew | Output |
| --- | --- | --- | --- |
| **Dec 2 23:00–00:30** | Kiro IDE first session: repo skeleton, steering, settings, agents, hooks, requirements for 9 specs | — | `/.kiro` in place, `requirements.md` × 9 |
| **00:30–01:15** | Crew setup (desktop app, Telegram, skills, MCP, hooks, agents) | — | Working Crew |
| **01:15–01:45** | Milestones and labels; approve design and tasks for resolver and code-pulse | Opens issues with spec-to-issues | Board filled |
| **Dec 3 01:45–08:00** | **Sleep** | Task Runner: `resolver` and `code-pulse`. Scout: 30 demo papers from 100 candidates | Most of M1; candidate paper table |
| **08:00–09:00** | Review the night's output, resolve reviewer blocks, pick demo papers | Remaining M1 tasks | M1 done |
| **09:00–11:00** | Brand direction (Claude); 7 screens in Stitch; `DESIGN.md` → steering | `link-pulse` and `necromancer-mcp` | Design system |
| **11:00–13:00** | Design and tasks for the `repair-loop` and `verifier` specs (the two most critical specs) | `web-panel` skeleton (auth, schema, pages) | M2 starts, M3 starts |
| **13:00–14:00** | Break | Continues | — |
| **14:00–18:00** | First 20 recipes of the recipe library; the repair prompt; watch the first real repair by hand | `repair-loop`, `verifier`; designer builds screens | First real resurrection |
| **18:00–21:00** | `necromancer-crew` repo: bot, heartbeats, event trigger; Slack notification | `reports` (including PDF), `scheduler-events` | M2 and M4 |
| **21:00–01:00** | Integrate the panel with the engine; test the ORCID, institution and sub-unit flows end to end | Remaining panel screens; property-based tests | Most of M3 |
| **Dec 4 01:00–07:30** | **Sleep** | Full runs of the 30 demo papers; memory measurement on the second pass; cost logging | Demo data |
| **07:30–11:00** | Review results, pick the best 3 resurrections for the video; hand bugs to Crew | Bug fixes, rest of M3 | M3 and M5 done |
| **11:00–13:00** | Drafts of the Kiro write-up and README (with Claude); extract Kiro usage numbers | Docs updater hook; final tests | Texts |
| **13:00–15:00** | **Video:** script and voice-over | Keeps the demo environment stable; heartbeats watch | Script ready |
| **15:00–16:00** | Move the engine to AWS EC2 | — | Live engine on the server |
| **16:00–18:00** | **Video:** recording and editing | — | 3-minute video |
| **18:00–20:00** | Devpost text, blog post, social post, screenshots | Runs the `kiroween-submission` checklist | Everything drafted |
| **20:00–23:00** | Final pass: live URL, credentials, licenses, `/.kiro` check; **submit** | Final health check | **Submitted** |
| **23:00–01:00** | Buffer: fix and resubmit if anything goes wrong | — | — |

**15-minute check at the end of every milestone:** reviewer blocks, red tests, is `/.kiro` still committed, where credit spending stands against the plan.

## Demo and submission checklist

### Video (under 3 minutes, public on YouTube)

The one sentence to remember: **"Science works on the day it is published, then silently dies. Necromancer notices, resurrects it, and proves it."**

| Time | On screen | Purpose |
| --- | --- | --- |
| 0:00–0:15 | A paper's "code available" line (name blurred); the notebook crashes in its first cell; the pulse line is flat | Pain |
| 0:15–0:35 | In the panel, a paper is added, then an ORCID, then a sub-unit; frequency and Slack are chosen | Ease of use |
| 0:35–1:15 | Sped-up run timeline: a dead link is found on Wayback, the time machine installs, the repairer fixes, the blind repair gate rejects a cheat | Technical depth |
| 1:15–1:45 | The report opens and the line turns into a pulse; "replicated" in the claim table; a Slack notification arrives | **Resurrection moment** |
| 1:45–2:05 | The same pandas error in a second paper: fixed from memory in seconds; then an honest "data missing" report | Memory and honesty |
| 2:05–2:40 | Kiro: specs, steering, hooks, a sped-up recording of the Crew board, the night report on Telegram | The judges' technical criterion |
| 2:40–3:00 | The 30-paper pulse board, the open source repo, the badge; closing line | Impact and call to action |

- No copyrighted music or third-party trademarks (rule). Royalty-free music or simple sound effects.
- English voice-over, with subtitles.
- No live repair; a recorded real run is sped up, with "real run, sped up" on screen.

### Submission checklist

**Main repo (`notebook-necromancer`)**

- [ ] Public, on GitHub
- [ ] Apache-2.0 `LICENSE`; license visible in the About section
- [ ] `/.kiro` at the root (steering, specs, hooks, agents, settings); **not** in `.gitignore`
- [ ] README: one sentence, screenshot, setup, demo link, architecture, Kiro usage
- [ ] Setup instructions tested on a clean machine
- [ ] Pre-existing code and other tools used are disclosed in `docs/disclosure.md`

**Crew repo (`necromancer-crew`)**

- [ ] Public, same account, created during the submission period
- [ ] License, setup script, skills, hooks, heartbeat and schedule definitions
- [ ] Feature write-up (README)

**Devpost form**

- [ ] Category: Resurrection
- [ ] Bonus prizes: Best Startup Project, Best Kiro Crew App, Bonus Blog, Social Blitz (Best Demo is considered automatically)
- [ ] Startup: founder statement, LinkedIn profile, ilyntlabs.com
- [ ] Working app URL; if sign-in is needed, a demo account only in the private field judges see
- [ ] Text description and video link
- [ ] Kiro write-up: which surfaces (IDE, CLI, Crew) and why; custom agents; hooks; spec vs. vibe coding; steering; MCP; property-based tests; comparison of the surfaces
- [ ] Repo link and feature write-up for the Crew app
- [ ] Blog post on a third-party platform (Medium), stating it was written for Kiroween 2026
- [ ] Social post link

## Risks and fallback plans

Fallback plans never shrink the scope; they reach the same feature by another route.

| Risk | Early signal | Fallback |
| --- | --- | --- |
| Kiro credits run out | Spending above 40% after the night shift | Buy extra credits or downgrade models in the order given in the agent section; architect last |
| The Task Runner gets stuck or loops | 60-minute stall warning, the same step reverted 3 times | Have the architect split the task, finish it by hand in Kiro IDE; Claude Code only as a last resort (disclosed) |
| The gateway stops and night work is lost | The heartbeat goes quiet | Keep the desktop app open and the laptop awake; git-coordinated runs resume where they left off on restart |
| Too few suitable demo papers | The scout finds fewer than 30 candidates overnight | Widen the search to Kaggle notebooks and the Papers with Code archive |
| The repairer makes a wrong "fix" | Reviewer BLOCK, verifier mismatch | By design it goes into the report as "unrepairable"; only verified resurrections go into the video |
| Packages for old Python versions cannot be installed | The time machine step keeps failing | Move to the next step of the install chain; pre-pull Docker images for old Python versions |
| ORCID or Google sign-in approval is delayed | App registration pending | ORCID's public API is usable immediately; Google in test-user mode |
| "Insufficient use of Kiro" | Few Kiro traces in commits | The golden rule and the `spec-task` / `vibe` labels; show the numbers in the Kiro write-up |
| `/.kiro` accidentally ends up in gitignore | — | The `kiroween.md` steering rule and a CI step that checks it |
| The video slips to the last hours | Demo data not ready by Dec 4 13:00 | The video script and voice-over text are written on December 3; recording is just capture |
| CRLF line endings break container scripts | Scripts fail inside Docker | `.gitattributes` forces LF; CI checks it |
| OpenAI daily quota is exhausted | The token counter reaches 90% | New repairs are queued for the next day; a monthly spending cap prevents surprise bills |

## Decisions (resolved)

1. **Kiro credits:** 8,000 in total (4,000 from the hackathon and 4,000 from the personal plan). All agents run on Claude models; architect and reviewer on Opus 5.5.
2. **Infrastructure:** Development on the local Windows machine (native, no WSL, 32 GB). After submission, the engine moves to an AWS EC2 t4g.large. $200 AWS credit: about $100 EC2, $100 buffer; a $150 budget alarm.
3. **GitHub account:** `bilalabic`, for both repos and Devpost.
4. **Notification channels:** Telegram for the team, Slack in the product demo.
5. **License:** Apache-2.0.
6. **Domain:** A subdomain under ilyntlabs.com (for example `necromancer.ilyntlabs.com`) strengthens the Best Startup link.
7. **Product models:** OpenAI's free daily quota tied to data sharing (250K tokens/day on large models, 2.5M on small ones); two API keys separate public and confidential work. Amazon Bedrock is not used.

## Pending

Open setup items that must not get lost. Remove an item when it is done.

1. **necromancer-mcp in `mcp.json`:** Once `packages/necromancer-mcp` runs, add its server entry to `.kiro/settings/mcp.json`. `necro-scout` already selects `@necromancer-mcp`, which loads nothing until then. Agents cannot write `.kiro/settings/`, so the human adds the entry.
2. **Resolved — Crew wiring for necro-pm (in `necromancer-crew`):** `crew/agents/overlays.json` and `scripts/sync_crew.py` sync all 7 agents and bind `necro-pm`'s Crew skills (`necro-task-runner`, `necro-review`, `kiroween-submission`) and tools.
3. **Hooks not yet triggered live:** PostTaskExec and PostFileCreate hooks not yet triggered live; verify on the first real spec task and the first recipe file.
4. **Hook output does not reach the agent (Kiro CLI 3.5):** PostFileSave and PostToolUse command output never reached the agent in CLI V3 tests (exit 1, exit 2, or stdout with exit 0), while SessionStart stdout did. The hooks still run (the CLI reports them as completed). Re-check in the IDE and after Kiro updates; if feedback is needed, switch the save hooks to an agent action that asks the agent to run the script.
