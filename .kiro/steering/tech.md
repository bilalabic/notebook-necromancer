---
inclusion: always
---

# Tech stack, commands and code style

Exact versions are pinned in lock files (`uv.lock`, `apps/web/package-lock.json`), not here. Never add a dependency with an open version range.

## Stack

| Area | Choice |
| --- | --- |
| Web panel | Next.js 16 (App Router), React 19, TypeScript (strict), Tailwind CSS 4, shadcn/ui. Deployed on Vercel. |
| Data and auth | Supabase: Postgres, Auth (GitHub, Google, email link; ORCID linked to the account), migrations under `supabase/`. |
| Queue | A job table in Postgres consumed with `FOR UPDATE SKIP LOCKED`. No Redis or SQS. |
| Files | S3-compatible object storage for run logs, figures, environment lock files and PDFs. |
| Engine | Python 3.12 managed with uv. Workers: resolver, link pulse, code pulse, repairer, verifier, reporter. |
| Notebook execution | papermill with a per-cell time limit, inside the Docker sandbox. |
| Containers | Docker; `docker-compose.yml` at the repo root defines the worker and the sandbox image. Dev on Docker Desktop (Windows), server on AWS EC2 t4g.large, so images must build for `linux/amd64` and `linux/arm64`. |
| Orchestration | Kiro Crew (separate repo `necromancer-crew`): scheduling, heartbeats, memory, Telegram for the team's night shift. User notifications (Slack, Telegram, Discord webhooks) are sent by the engine. |
| External sources | `packages/necromancer-mcp`: Wayback, Software Heritage, Zenodo, arXiv, OpenAlex. |
| Tests | pytest and Hypothesis (Python), ESLint and `next build` (web), Playwright (browser). |

## Model provider

- OpenAI API: `gpt-5.4` for repair suggestions, `gpt-5.4-mini` for claim extraction, cell labeling, error summaries and report text.
- Model IDs come from `OPENAI_MODEL_REPAIR` and `OPENAI_MODEL_EXTRACT`. Never hardcode a model ID.
- All model calls go through one provider-agnostic adapter. Engine code depends on the adapter's interface, never on the OpenAI SDK directly, so switching providers is a configuration change.
- The LLM is called only for repair suggestions and claim extraction (plus the small-model text tasks above). Decisions, comparisons and the link pulse are deterministic code.
- Key selection: see `necro-rules.md`. A daily token counter queues new repairs for the next day at 90% of the quota.

## Development models (Kiro)

Kiro and Kiro Crew run on Claude models only; these spend Kiro credits, not the OpenAI quota. Reasoning effort is set per model in `.kiro/settings/cli.json` (`chat.modelDefaults`):

| Model | Effort | Agents |
| --- | --- | --- |
| Claude Opus 5.5 | `xhigh` | necro-architect, necro-reviewer |
| Claude Sonnet 5.5 | `high` | necro-pm, necro-builder, necro-tester, necro-designer |
| Claude Haiku 5.5 | `low` | necro-scout |

Agent limits come from each agent's permission rules in `.kiro/agents/<name>.json`; Kiro's local command sandbox is not used. Workspace steering always loads for every agent, so agent `resources` never list the always-on steering files (that loads them twice); only necro-designer lists the `fileMatch`-scoped `design.md`. Notebook execution never runs on the dev machine's shell: it always runs in the product's Docker sandbox (`services/sandbox`).

## Commands

Run from the repo root in PowerShell.

```powershell
uv sync                                   # repo dev tools
python scripts/verify.py                  # every Python and web check below in one command (CI, night shift)
uv run ruff check .                       # lint
uv run ruff format --check .              # format check (drop --check to fix)
uv run mypy scripts                       # type check (strict)
uv run pytest                             # repo-level tests
uv run --directory services/worker pytest # tests of one Python project
python scripts/check_kiro_dir.py          # /.kiro tracked and not gitignored
python scripts/check_line_endings.py      # LF only
npm --prefix apps/web run lint
npm --prefix apps/web run build
docker compose config                     # validate compose
docker compose up --build                 # run the engine
```

CI (`.github/workflows/ci.yml`) runs the repo rules and then `python scripts/verify.py`, which skips projects that are still empty; it provides a Postgres service (`NECRO_TEST_DATABASE_URL`) for tests marked `db`. Tests marked `docker` run only where `NECRO_DOCKER_TESTS=1` is set, in a separate CI job that starts the compose test stack.

## Code style

**Python**
- ruff lint and format with the settings in the root `pyproject.toml` (line length 100); mypy strict. Every function is typed.
- Each service or package has its own `pyproject.toml` and `uv.lock`.
- Use `pathlib`, `logging` (no `print` outside scripts), timezone-aware datetimes.
- Retry network and external-service errors with exponential backoff; never retry environment or code errors, those go to the repair loop.
- Every external HTTP call has a timeout, a rate limit and caching where the product doc asks for it.

**TypeScript**
- Strict mode. Server Components by default; Client Components only for interactivity.
- shadcn/ui components and Tailwind utilities; follow `design.md` for anything visual.
- The Supabase service role key is server-only. Only the URL and the anon key may reach the browser.

**Tests**
- pytest; Hypothesis property-based tests for invariants, parsers and comparators.
- Each test names the requirement it covers in its docstring, e.g. `Covers repair-loop R4.`
- Test data is synthetic. Never copy a real paper's target numbers into a test or fixture.

## Open decisions

- **Sandbox launch:** decided in the code-pulse `design.md`. Preference: do not mount the raw Docker socket into the worker. Use a restricted socket proxy that only allows container create, start, wait, logs and remove, and justify the choice in the design.
