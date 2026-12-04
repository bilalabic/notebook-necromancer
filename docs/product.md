# Notebook Necromancer — Product Brief

Ilynt Labs · Kiroween 2026 · Category: Resurrection

> **Shipped status (2026-12-04):** This brief captures the product vision and architecture targets written at project kickoff. All **10** implementation specs (including `worker-foundation`) are now landed on `main` (`274/274` DAG steps), deployed live on Vercel/Supabase/EC2, and tested end-to-end across **9** curated demo papers ([docs/demo-papers.md](demo-papers.md), [docs/deploy-status.md](deploy-status.md)); `necromancer-crew` shipped **11** skills and the single fail-closed `necro-guard` hook.

## Summary

Notebook Necromancer is a web panel that continuously monitors the links and code published alongside scientific papers, which quietly die over time. A user adds a paper, a person or an institution; the system checks all the code and data underneath at the chosen interval, tries to repair whatever broke inside a sandbox, and delivers the result as a report with notifications. It never touches the user's code: the report contains fixes that were tried and proven to work.

- **Link pulse:** Regularly checks a paper's data and code links; looks for dead data links on the Wayback Machine and Zenodo, and for vanished code repositories on Software Heritage.
- **Code pulse:** Re-runs the notebook; when the environment changes and code breaks, agents try to repair it in a sandbox; a working fix goes into the report.
- **Result verification:** Compares the produced figures and numbers with the paper's, and labels each claim "replicated / partial / not replicated".

Kiroween category: **Resurrection**. Team: Ilynt Labs.

## Problem

Science works on the day it is published, then silently decays. Links die, code stops running in new environments, and nobody notices.

| Finding | Number | Source |
|---|---|---|
| Notebooks from 2024 Nature papers, tried by hand | Only 2 of 19 notebooks could be reproduced; of the 15 that could not, 11 failed because of missing data files | [Kashiwa et al., March 2026](https://arxiv.org/abs/2603.22726) |
| Kaggle competition notebooks | Only 26% of 12,106 notebooks are reproducible today | [MLEModernizer (v2), July 2026](https://arxiv.org/abs/2602.07195) |
| European open science repositories | More than 20% are "dead"; more than 40% of machine interfaces are dead | [Macgregor, January 2026](https://arxiv.org/abs/2601.04015v2) |
| Research artifacts in software engineering papers | About a third of those from 2017 are unreachable due to link rot | [SE artifacts study](https://arxiv.org/pdf/2404.06852) |
| Paper-code-benchmark registry | Papers with Code shut down in July 2025; paper-to-code links left their canonical addresses | [Codesota](https://www.codesota.com/papers-with-code) |

The burden falls on reviewers. Journals such as Nature Human Behaviour ask reviewers to verify that code runs and reproduces the findings ([editorial](https://www.nature.com/articles/s41562-021-01190-w)); there is no shared reproducibility standard across journals ([2026 study](https://arxiv.org/pdf/2602.03863)).

## Solution

Three layers, one continuous watch. Not a one-off "fix" button, but a service that keeps monitoring a paper's health after publication.

| Layer | What it does | Output |
|---|---|---|
| Link pulse | Checks the paper's data, code and supplementary links at set intervals. Looks for a dead data link on the Wayback Machine and Zenodo, and for a vanished code repository on Software Heritage. | Dead links and newly found addresses in the report |
| Code pulse | Installs the repo with dependencies matching the publication date and runs the notebook. Agents repair broken API calls and missing packages. | Tried fixes and the verified working package list in the report |
| Result verification | Compares produced figures and numbers with the paper's. | A "replicated / partial / not replicated" label per claim, and a reproducibility badge |

The product's honesty rule: if data is truly lost, the agent never fabricates it; it reports "data missing". That result is part of the finding too.

## Web panel and report

The product's face is a web panel; its output is a report. Necromancer never touches anyone's repository, never opens PRs and never publishes code copies. This avoids ownership, licensing and "unwanted bot" problems entirely; the decision stays with the scientist.

**Panel flow:**

1. The user signs in with ORCID (which recognizes the researcher's papers directly), or for convenience with GitHub, Google or a one-time email link; ORCID can be linked to the account later.
2. Adds what to monitor:
    - **Paper link** (DOI, arXiv): that paper's code and data links.
    - **Person** (ORCID or GitHub profile): all of the person's papers are found automatically.
    - **Institution** (university, lab): all of the institution's publications. Faculties, departments and labs under an institution can be selected individually; for example, only one faculty or a single department is monitored.
3. Chooses the check frequency. Default: link pulse weekly, code pulse monthly (environments decay slowly), full replication on request only. The code pulse is also event-triggered: when a breaking change happens in the ecosystem (a package version is yanked, a Python version reaches end of support), affected papers are re-run without waiting for the schedule.
4. Chooses the notification channel: Slack, Telegram or Discord.

Open bibliographic data (OpenAlex, Crossref) is used to get from a person or institution to a paper list. Notifications only say what changed: "Since last week, 2 links died and 1 notebook broke; a fix is ready."

**Report structure:**

| Section | Contents |
|---|---|
| Summary | Overall status (working / repairable / unrepairable), verification level, changes since the previous report |
| Findings | One card per issue: what broke, why, evidence from the error output, before/after code snippet, "tried in sandbox, works" status, class (plumbing / scientific), priority |
| Environment | Verified working package versions, as copyable text |
| Links | Dead links and newly found addresses |
| Result comparison | Which figures and tables matched the paper and which did not |

The report appears in three places: in detail with history in the panel, as a short summary in the notification, and as a PDF for journals and reviewers.

## How it works

Trigger (panel, schedule or event) → link pulse → build the environment and run → if there is an error, the agent repairs and retries → compare results with the paper → report and badge.

The repair loop repeats until the code runs or the attempt limit is reached. Lost data that cannot be recovered is never fabricated; it goes into the final report as a separate "data missing" report.

## Architecture

One web app, one job queue and isolated run environments. Heavy work runs in Python workers behind the queue, scheduling and memory live in Kiro Crew, and decision logic stays in deterministic code. The LLM is called only for repair suggestions and claim extraction.

### Overview

| Layer | Component | Technology | In the hackathon build |
|---|---|---|---|
| Interface | Web panel, pulse board, report view | Next.js | Yes |
| Identity | Sign-in and accounts | Sign-in with GitHub, Google and email link; ORCID linked to the account | All |
| Data | Accounts, targets, runs, reports | PostgreSQL (Supabase) | Yes |
| Files | Run logs, figures, environment lock files, PDFs | Object storage (S3-compatible) | Yes |
| Queue | Job order and priority | Job table on PostgreSQL (`SKIP LOCKED`) | Yes |
| Workers | Resolver, link pulse, code pulse, repairer, verifier, reporter | Python | Yes |
| Run environment | Where the notebook runs | Docker sandbox, papermill | Yes |
| Model | Repair suggestions, claim extraction | OpenAI API (gpt-5.4 for repair, gpt-5.4-mini for extraction) behind a provider-agnostic adapter | Yes |
| Orchestration | Scheduling, memory | Kiro Crew | Yes |
| Tools | Access to external sources | necromancer-mcp | Yes |

No separate queue system (Redis, SQS) is used; a job table in PostgreSQL is enough at this scale and means one less component.

### Data model

| Table | What it holds |
|---|---|
| users | Account, sign-in method, linked ORCID |
| targets | What is monitored: paper, person, institution or sub-unit; check frequency and notification channel |
| papers | DOI, arXiv ID, title, publication date, which target it came from |
| artifacts | Code repo, data link or notebook attached to a paper; its source (GitHub, Kaggle, Colab, Zenodo) |
| runs | Each run: type, verification level, status, environment lock, duration, cost |
| findings | Report cards: what broke, class (plumbing or scientific), evidence, proposed diff |
| claims | Numeric claims extracted from the paper and their tolerances; read only by the verifier |
| recipes | Error signature, fix, how many times it worked |
| reports | The report JSON and its diff against the previous report |

The repairer has no access rights to the `claims` table; blind repair is enforced at the database permission level as well.

### Target resolution: person, institution and sub-units

- **Paper:** Metadata is fetched from OpenAlex and Crossref by DOI or arXiv ID.
- **Person:** An ORCID iD or GitHub profile is matched to an OpenAlex author record, and all of the author's papers are listed.
- **Institution:** The institution is found by its ROR ID; OpenAlex returns the publications affiliated with it.
- **Sub-unit (faculty, department, lab):** If registered as a sub-unit in ROR, it is used directly. Otherwise the raw affiliation strings in publications (for example "Faculty of Technology") are scanned, matching authors are listed, and the user approves the list once. From then on the list is monitored like a person.
- **From paper to code link:** In order: GitHub URLs in the arXiv text, DataCite relations (Zenodo–GitHub releases), Crossref records, and the paper's own "code availability" section. If nothing is found, the report says "code link not found".
- **Kaggle and Colab:** A Kaggle notebook and the data sources it uses are pulled with the Kaggle CLI. A Colab notebook is downloaded as `.ipynb`; platform-bound lines such as `drive.mount` are handled by recipes.

### Lifecycle of a run

Every run is a state machine; each step writes its own record and resumes where it left off if interrupted.

`queued → resolving → link check → building environment → running → (on error) repairing → verifying → reported`

The final state is one of four: **working**, **repaired**, **unrepairable**, **data missing**, each with a reason code (for example data missing / `code_unavailable`, unrepairable / `fix_rejected`). An infrastructure failure is not a paper state: the check ends as `check_failed`, it is retried, and the paper keeps its previous state with the note "Last check failed on <date>". Two runs are never open for the same target at the same time.

### Code pulse and environment

1. **Code revision and date:** The primary check runs the last commit on or before the publication date (the journal date if known, else the preprint date; which one was used is recorded). The default-branch head is checked separately and shown as the current version; it never changes the paper's state.
2. **Dependency extraction:** First the repo's `requirements.txt`, `environment.yml` or `pyproject.toml`; if none exists, a package list is derived from imports. Because import names and package names can differ (`sklearn` → `scikit-learn`), a mapping table is used.
3. **Python version:** `uv --exclude-newer` only constrains packages; the Python version is chosen separately from the publication year.
4. **Install chain:** Install pinned to the publication date → otherwise unpinned install → otherwise repair. Which path worked is written to the report.
5. **Environment cache:** The lock file of the built environment is stored and cached by its hash. The same environment is never built twice, which keeps periodic checks fast and cheap.
6. **Data pre-download:** Data is downloaded in a separate step with network access; the notebook runs in a sandbox with networking off.
7. **Execution:** papermill with a per-cell time limit; each cell's output, duration and error are recorded.

### Repair loop

1. **Error signature:** The exception type, a normalized error message and the related package are combined into a signature.
2. **Recipe first:** If the signature exists in the recipe library, the fix is applied directly, without an LLM. This is the fastest and cheapest path.
3. **Model second:** If no recipe exists, the repair agent receives only the error output, the relevant cells and environment information. Target numbers are never sent.
4. **Cell protection:** Cells are labeled "plumbing" or "scientific" in advance. A diff that touches a scientific cell is rejected and goes into the report as "needs the author's attention".
5. **Limits:** At most N rounds, a token budget per round and a total time limit. When a limit is hit, a diagnosis report is written.
6. **Learning:** Every verified fix becomes a recipe candidate; after it works on several papers it is proposed under `recipes/proposed/` and enters the library only through a human commit.

### Verification pipeline

- **Claim extraction:** The paper's text (arXiv source or PDF) is read, numeric claims are extracted as `{claim, value, unit, table/figure}` and written to the `claims` table.
- **Mapping:** Each claim is mapped to the cell that produces it; critical cells for level 2 are selected through this mapping.
- **Comparison:** Done in code with a relative tolerance. A value within 5 times the tolerance is "partial" by default (`VERIFIER_PARTIAL_FACTOR`, overridable per claim kind in the verifier's configuration); the factor used is shown in the report. Figures are compared with a vision model and carry a "low confidence" label.
- **Cheat check:** The repaired code is scanned for constants that exactly match the paper's values; if one is found, the result is rejected.

### Security and isolation

- **Sandbox:** Network off, unprivileged user, read-only root filesystem, CPU, memory, process and disk limits, total time limit.
- **Secrets:** API keys and tokens never enter the sandbox; keys found in a notebook are masked in the report.
- **Prompt injection:** Text and comments in a repo are data, not instructions. The repairer can only use allowed tools (edit file, run cell); Crew's PreToolUse gate stops every call outside the allowlist.
- **Output limits:** Oversized outputs and files are truncated; only the files needed for the report leave the sandbox.

### Scheduling and scale

- **Priority:** The link pulse is cheap and runs often; the code pulse is expensive and runs rarely, at night; full replication only on request.
- **Event trigger:** Yanked PyPI releases and end-of-life Python versions are tracked. Papers whose stored lock files use those packages are found and re-run without waiting for the schedule.
- **Missed jobs:** If a check is missed while Crew's scheduler is down, the worker looks at each target's last run time and re-queues anything overdue.
- **Scale:** Workers scale horizontally; rate limits and caching are applied to external APIs (Wayback, OpenAlex, Zenodo).

### Error handling and observability

- Network and external service errors are retried with exponential backoff; environment or code errors are not retried, they go to the repair loop.
- Each run's timeline, logs, duration and cost are visible in the panel.
- If an external service is down, the report says so explicitly; "link dead" and "could not be checked" are separate states.

### Privacy

- Journal submissions are processed in a separate space; the code is deleted after the run, only the report remains, and only the editor sees it.
- Public work uses the OpenAI project with data sharing on; confidential journal submissions use a separate project with data sharing off.
- Public papers appear on the public board without author pre-approval, in neutral wording; every paper page has a one-click removal request for its authors. Confidential submissions never appear there.

### Cost control

- Most jobs finish at levels 0 and 1; expensive full replication is the exception.
- Recipe matches and the environment cache reduce LLM and compute needs on every run.
- The model is called only for repair and claim extraction; the link pulse and comparisons are pure code.
- The engine tracks a daily token counter; at 90% of the daily quota, new repairs are queued for the next day.

### Kiro mapping

| Component | How it is done in Kiro |
|---|---|
| The engine itself | Every component is written from a spec: requirements, design, tasks |
| Invariant rules | Steering files: never fabricate data, never write target numbers into code, never touch scientific cells |
| Development checks | Hooks: static checks on save, smoke tests when a task finishes |
| Invariant tests | Property-based tests: cell protection, date cutoff, no target numbers in prompts, "data missing" is never "replicated" |
| External sources | necromancer-mcp: Wayback, Software Heritage, Zenodo, arXiv, OpenAlex |
| Scheduling and memory | Kiro Crew: heartbeats, cron, recipe memory, Telegram for the team's night shift; user notifications (Slack, Telegram, Discord) are sent by the engine |
| Security gate | Crew PreToolUse hook: tool calls outside the allowlist and writes of target numbers are blocked |

### What is real in the hackathon build, and what comes later

- **Real:** Every feature in this document: sign-in with GitHub, Google, email and ORCID; tracking papers, people, institutions and sub-units; Kaggle and Colab adapters; link and code pulse; event trigger; repair loop and recipes; numeric and figure comparison; report and PDF; badge; necromancer-mcp; Crew scheduling and heartbeats; Slack, Telegram and Discord notifications from the engine.
- **Demonstrated via a test setup:** Journal submission integration is shown with a test installation of OJS instead of a real journal; a pilot agreement with a journal is the product's next step.
- **Later:** Repos that need GPUs; R, Stata and Julia notebooks; a pilot with a journal or university repository.

## Verification: the difference between "it ran" and "it is right"

For numeric claims, the LLM does not decide; measurement does. The agent extracts claims from the paper, maps each claim to its cell, repairs the code and writes the report; the "replicated" verdict comes from comparing against the paper's numbers.

| Level | What happens | Report label |
|---|---|---|
| 0. Static check | Packages, data links and file paths are scanned without running code (seconds) | "Ready to run" or "missing: …" |
| 1. Smoke test | Runs end to end on a small data sample (minutes) | "Code runs" |
| 2. Critical cells | Only the cells producing the main figures and tables run, on the full data within a time and download budget; results are compared with the paper. Over budget, the claims are reported as "could not be checked", never run on a sample | "Replicated on critical cells" |
| 3. Full replication | The whole notebook runs in the night queue with checkpoints | "Fully replicated" |

The comparison rests on three controls:

- **Numeric match:** Values from the paper's tables and text are extracted and compared with the produced output within a tolerance.
- **Blind repair:** The agent doing the repair never sees the target numbers; only the separately running verifier knows them. The verifier also scans the repaired code for constants that exactly match the paper's values and rejects the result if it finds one. Kiro Crew's PreToolUse gate additionally prevents the repairer from writing such a constant to a file in the first place. So the agent cannot cheat to "hit" the result.
- **Human approval:** Qualitative claims that cannot be reduced to numbers are labeled separately as "LLM assessment, low confidence", and the author or reviewer makes the final call.

The "replicated on critical cells" label means "the cells behind the main results ran on the full data and matched"; the rest of the notebook was not run, and the report shows this difference explicitly. Scheduled code pulses run level 1; level 2 runs on request and for journal submissions.

## Repair: fix the plumbing, not the science

Necromancer never touches a paper's analysis logic. It only repairs the "plumbing" problems that keep code from running today, tries every fix in the sandbox and reports it that way. If it sees a scientific problem, such as a formula, a parameter or a data cleaning rule, it does not repair it; it flags it in the report as "needs the author's attention".

| Breakage type | Example | Proposed fix |
|---|---|---|
| Package version | `DataFrame.append` was removed in pandas 2.0 | First the versions from the publication date; otherwise the smallest code change |
| Missing dependency | No package list | Derive a package list from imports and the commit date |
| Dead data link | Dataset link returns 404 | Search Wayback, Zenodo, figshare and Software Heritage and provide the new address |
| Author-specific path | `/Users/ahmet/Desktop/data.csv` | Find the file in the repo and propose a relative path |
| Platform lock-in | Colab-only `drive.mount` | Propose the local equivalent |
| Cell order | A variable is defined in a later cell | Propose reordering by dependency |
| Hardware | Code only runs with CUDA | Propose a CPU fallback |
| External service | A discontinued API | Unrepairable; reported honestly |

**Repair order, from least to most intervention:**

1. **Time machine:** Packages are installed at the versions from the paper's publication date (with the `uv` package manager's `--exclude-newer` option). Not a single line of code is touched; it is the most faithful solution, but only the first attempt. The Python version is chosen separately from the publication year; if old packages have no build for today's Python, the next step follows. Research shows that reverting to old versions alone is not enough, so the order is flexible.
2. **Smallest code change:** If old versions cannot be installed, a line of code is changed; the diff is kept as small as possible.
3. **Diagnosis:** If the problem is not solved within the set number of attempts, a diagnosis report explains where it got stuck.

**Repair memory:** Every successful fix is stored as a "recipe" (e.g. "pandas 2.0: `df.append(x)` → `pd.concat([df, x])`"). When the agent meets a known error, it checks the recipes first; over time it becomes faster, cheaper and more consistent. The recipe library is open source and open to community contributions. Because recipes are open, they can be copied; the real asset is the breakage–repair dataset that records which paper broke, why, and how it was repaired. That is what a one-off coding session does not have.

**Security:** Code runs in an isolated environment; network access is off, needed data is downloaded beforehand in a separate step, and there are CPU, memory and time limits.

## Who it is for

The first customers are journal editorial offices and data editors that verify submissions by hand today: when a submission arrives, Necromancer turns hours of manual checking into minutes. Post-publication monitoring is the second product of the same engine; labs and university repositories use it.

| User | Pain | What Necromancer gives |
|---|---|---|
| Journal editorial team | Reviewers must run code by hand; no time and no standard | An automatic reproducibility report when a new submission arrives, ready for the reviewer |
| Lab team | Cannot reuse old analyses; a graduate's code no longer runs | Added in the panel as a person or institution; periodic reports and tried fixes for all the lab's papers |
| University repository and library | Links and datasets in the repository rot | Periodic link pulse and recovery |
| Researcher or ML engineer replicating a paper | The code of a paper that "has code" does not run | Public pulse board: which paper works and which awaits repair |

## Kiro and Kiro Crew usage

Kiro is inside the product, not decoration: every resurrection job is itself a Kiro spec.

- **Spec:** Every resurrection becomes a spec. Requirements = the paper's claims, design = the environment and fix plan, tasks = the individual repairs. Judges see how Kiro was used inside the specs.
- **Steering:** The invariant rules live here: never fabricate data, never code a paper's number as a target, record every fix.
- **Hooks:** During development, saving a file runs a static check (level 0), and finishing a spec task runs a smoke test.
- **Property-based tests:** Test the engine's invariants: a repair diff never touches cells labeled "scientific"; no package installed by the time machine can be newer than the paper's date; no prompt sent to the repairer contains a target number; a report in the "data missing" state can never be "replicated".
- **MCP:** Our own necromancer-mcp server gathers Wayback, Software Heritage, Zenodo, arXiv and OpenAlex tools in one place; both Kiro and Crew use it.

**Kiro Crew (separate repo):** Works like a team member with persistent memory.

- Schedules checks for each paper, person or institution added in the panel at the user's chosen interval and runs long jobs in order at night; the engine sends the results to the user's Slack, Telegram or Discord.
- Polls each paper's link pulse on a schedule with heartbeats and queues the code pulse with cron; notices breakage on its own.
- A notification from a journal submission system is forwarded to Crew through a small HTTP bridge; the new submission is tested automatically.
- Remembers which paper broke, when and why. This is the part that "I'll just fix it once with Claude" cannot do.
- Necromancer skills (link-pulse, code-pulse, recipe-apply) and recipes live in Crew. When the same error appears in a second paper, the fix comes from memory within seconds.

## Competitors and differentiation

The market exists but is manual: organizations like CODECHECK, cascad and the AEA Data Editor spend hours on each paper. Existing products host code but do not repair it; systems that repair it remain papers and benchmarks.

| Competitor | What it does | What is missing |
|---|---|---|
| Code Ocean, Binder / repo2docker | Hosts code in a working container | Does not repair broken code, verify results or monitor links |
| [VERITAS](https://papers.cool/arxiv/2607.02931) (July 2026) | Research tool that runs a paper and scores its claims | Benchmark-focused; no continuous monitoring or journal workflow |
| [AutoReproduce](https://aclanthology.org/2026.acl-long.1001.pdf) (ACL 2026) | Regenerates experiment code from a paper | Research prototype, not a product |
| [MLEModernizer](https://arxiv.org/abs/2602.07195) | Repairs Kaggle notebooks for about $0.31 per notebook | Kaggle ML notebooks only, one-off |
| Single-session coding assistant | A developer can fix a single notebook | No memory, periodic checks, badge or journal integration |
| CODECHECK, cascad, AEA Data Editor | People run a paper's code by hand and certify it | Slow and expensive, does not scale, no monitoring after publication |
| Colab and Kaggle AI error fixing | Suggests a fix for the failing cell when a user opens and runs the notebook | Does not see breakage until someone opens it; no result verification, no records |
| nbmake and notebook CI tools | Tests that a notebook runs without errors | Only in the author's own repo; does not repair or compare results |

**Differentiation:** A continuous watch (link + code + result), a Crew service embedded in journal and lab workflows, and a public pulse board.

The amount of research is also a plus: agent-based repair is proven to work. In one study, agent-based repair achieved 69–96% success across complexity levels on deliberately broken R studies ([Shah et al., 2026](https://arxiv.org/html/2602.08561v2)).

## Business model and why now

Open source core + paid institutional service. Prices are still hypotheses, to be validated in first conversations. Per-paper compute and model cost will be measured in the demo runs and shown.

- **Open source engine (free):** Resurrecting a single repo and link checks. Community and GitHub visibility come from here.
- **Lab plan (subscription):** Periodic pulse for all of a lab's repos, Slack integration, report history.
- **Journal / publisher plan (institutional):** Webhook integration with the submission system, reviewer reports, continuous monitoring and badges for the published archive.
- **University repository plan:** Pulse and recovery for all links and datasets in the repository.

**Why now:**

- Springer Nature has required a [code availability statement](https://www.springernature.com/la/researchers/the-researchers-source/open-science-blogpost/share-open-research-code-best-practice-/27849004) for papers that develop new code since 2024. The statement is now widespread, but nobody checks at scale that the code actually runs.
- Repair with agents was proven in research in 2026; now is the time to turn it into a product.
- AI-generated code has a reproducibility problem too; dependencies are often missing in code written by agents ([Vangala et al., March 2026](https://arxiv.org/html/2512.22387v3)).

## 3-minute demo scenario

The first 20 seconds of the video are the pain and the numbers; the last 20 seconds are "something dead really comes back to life".

| Time | On screen | Narration |
|---|---|---|
| 0:00–0:20 | A paper's "code available" line (name blurred), then a notebook crashing in its first cell | "Of 19 notebooks tried, only 2 ran." |
| 0:20–0:45 | A paper link is added in the panel, a check frequency is chosen; Crew queues the job | The user installs nothing. |
| 0:45–1:30 | Sped-up repair: the Kiro spec, a dead data link recovered from Wayback, a broken API fixed | Every step is visible in the spec and the log. |
| 1:30–2:00 | The paper's figure and the produced figure side by side; the "replicated" badge | The main "resurrection" moment. |
| 2:00–2:30 | The same pandas error in a second paper: Crew finds the recipe in memory and fixes it in seconds. Then a short "data missing" report | Memory learns; the product does not fabricate. |
| 2:30–3:00 | The 30-paper pulse board (green, yellow, red) and the open source repo | Close and call to action: "Help resurrect science." |

## Risks and honest limits

| Risk | Impact | Mitigation |
|---|---|---|
| Missing data cannot be solved with code | Some papers can never be resurrected | Report "data missing" explicitly; make it part of the finding |
| The agent may cheat to "hit" the result | A fake "replicated" label | Blind repair (the repairer never sees target numbers), a verifier that scans for constants, and Crew's PreToolUse gate |
| Academic precedents | The difference may not be visible enough | Lead with the difference: continuous watch, journal workflow, public pulse board |
| The "I'll just do it with Claude" objection | A single-notebook demo can look simple | Show in the demo what a single session cannot do: the board, periodic checks, memory |
| Repos that need GPUs and large data | Compute cost | First version supports CPU-only Python/Jupyter |
| Misleading headline risk | "Papers are wrong" perception | Accurate wording: "most of the code does not run"; never judge the findings |
| Slow sales to journals | Startup revenue arrives late | Enter journals with a free reviewer-report pilot; labs and university repositories bring early revenue |
| Submission confidentiality | Code under review is confidential | The report goes only to the editor, code is not stored, it never appears on the public board |
| The public board may feel like naming and shaming | Authors may push back | Neutral labels only ("Reproducible", "Reproducible with a tested fix", "Code or data unavailable", "Not automatically repairable", "Not checked yet"), never "dead"; a one-click removal request on every paper page; badge criteria and who issues it are stated openly |

## Roadmap

Hackathon deadline: December 4, 14:00 PT (December 5, 01:00 Istanbul time). The scope is the whole product; speed comes from Kiro Crew's parallel execution.

**Hackathon scope (December 1–4):**

1. 30 real paper repos with full repair and verification. All CPU-only Python/Jupyter.
2. Link pulse + code pulse core, with Kiro specs, steering and hooks.
3. Comparison against numbers in tables and text, with per-claim reports; figure comparison with a "low confidence" label.
4. Crew app (separate repo): scheduling, night runs, periodic checks, Telegram for the team. User notifications to Slack, Telegram and Discord come from the engine.
5. Web panel (sign-in with GitHub, Google, email and ORCID; adding a paper, person, institution or sub-unit; PDF report, check frequency, report history, pulse board), a 3-minute video and a product page on the Ilynt Labs website.

**After the hackathon:**

- R, Stata and Julia notebooks (economics and social science journals, where manual verification is most intense, use them) and repos that need GPUs. Stronger verification: reading data points from figures, statistical equivalence tests across seeds, extracting claims with two independent models.
- Webhook integration with journal submission systems (e.g. OJS).
- A pilot with a journal or university repository.
- Growing the public pulse board to hundreds of papers.

## Sources

- [A Study of Scientific Computational Notebook Quality (Kashiwa et al., 2026)](https://arxiv.org/abs/2603.22726)
- [Automated Modernization of ML Engineering Notebooks for Reproducibility (2026)](https://arxiv.org/abs/2602.07195)
- [Examining persistence of European open repository infrastructure (Macgregor, 2026)](https://arxiv.org/abs/2601.04015v2)
- [Research Artifacts in Software Engineering Publications](https://arxiv.org/pdf/2404.06852)
- [Papers with Code, retired (Codesota)](https://www.codesota.com/papers-with-code)
- [Supporting computational reproducibility through code review (Nature Human Behaviour)](https://www.nature.com/articles/s41562-021-01190-w)
- [Harmonised reproducibility standards across journals (2026)](https://arxiv.org/pdf/2602.03863)
- [Springer Nature: How to share your research code openly](https://www.springernature.com/la/researchers/the-researchers-source/open-science-blogpost/share-open-research-code-best-practice-/27849004)
- [Automating Computational Reproducibility in Social Science (Shah et al., 2026)](https://arxiv.org/html/2602.08561v2)
- [AI-Generated Code Is Not Reproducible (Yet) (Vangala et al., 2026)](https://arxiv.org/html/2512.22387v3)
- [VERITAS: General-Purpose Replication Tool (2026)](https://papers.cool/arxiv/2607.02931)
- [AutoReproduce (ACL 2026)](https://aclanthology.org/2026.acl-long.1001.pdf)