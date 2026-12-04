# Follow-ups

Non-blocking review notes and open questions from the build. Reviews block only for security
(sandbox escape, secrets, auth bypass), data loss or leaking private data, the verifier and
critical-cell honesty rule, or failing tests or CI; everything else is listed here.

## code-pulse

- `test_code_pulse_docker_isolation.py`: the isolation probes set `Entrypoint` themselves; only
  `test_real_install_spec_runs_uv_with_its_cache_on_tmp` runs a spec exactly as built. Add one
  for the notebook spec.
- Volume roots `/runs`, `/envs` and `/data` may be root-owned while the worker runs as uid
  10001, so `mkdir` under `/envs` can fail. Check in the docker job.
- `repair_service.DEFAULT_RUNS_ROOT` is `/var/necro/runs`, while `__main__` uses `/runs`.
- `cleanup.run_prefixes` leaves `installs/<run_id>/` install logs of confidential runs in object
  storage (code-pulse R19); add the prefix.
- `levels.py`: the parquet sample helper writes under `necro_runs`, the notebook reads `/data`
  from `necro_data`, so parquet samples are not seen.
- `timemachine.cutoff_date` ignores the commit date when dependencies come from imports
  (requirements.md R8); it never goes past the publication date.
- The container wall-time limit lives only in the worker's wait; a dead worker leaves
  containers running. Add a sweep of `necro.managed` containers.
- Install containers mount the workspace read-only although they need only `/out` and `/env`.
- `services/sandbox/gate.Dockerfile`: `DOCKER_GID` defaults to 999 and compose never passes it.
- Only the `py3.12` sandbox image is built; `DEFAULT_PYTHON_IMAGES` lists 3.7 to 3.12 (R20.2).
- `spec.py`: `DEFAULT_SAMPLE_CMD` and `DEFAULT_INSTALL_CMD` name modules that do not exist.
- `docker-compose.yml`: the gate service lacks `read_only`, `cap_drop: [ALL]` and
  `no-new-privileges`.
- `gate/policy.py`: `Mounts` accepts writable `necro_data`; require `ReadOnly: true` for it.
- Install containers have no `/out` size watch; consider the same cap as notebooks.
- `--allow-existing` reuses `/env` from an earlier failed build; clear it on retry.
- `run.py activate_kernelspec` only warns when `/env/bin/python` is missing; fail with an
  environment error instead.
- `tool-requirements.lock` pins and hashes were not reviewed.

## scheduler-events

- `registry.py` imports `code_pulse.ports` under `TYPE_CHECKING` with a `type: ignore`; drop it
  once code-pulse is on main. `_HANDLED_STAGES` can read `statemachine.RUN_STAGES` after t04.
- `Registry.bind_follow_ups` is new; the executor (t18) must bind it in the verifier pool.
- `EnqueueRequest.requested_level` defaults to 1, so the journal intake must send level 2.
- A submission `code_pulse` asking for level 3 is capped at 2 rather than refused.
- `log_store_for(Pool.ALL)` returns `main`; decide whether the dev-only `all` pool sends
  `verifying` logs to `reports`.

## repair-loop

- `openai==3.63.0` types `http_client` as `httpx2.Client`; check the step 6 test that injects an
  `httpx.Client`.
- `ModelCallStore.clear_text`, `RunTotals.cost = None` and `settle` raising on over-settle must
  match in the Postgres stores (t08).
- Model adapter: `estimate_tokens` ignores images; `settle` corrects with the real count. The
  repairer's 90% check (t10+) must handle `KeyUnavailable` from `quota_state`.
- Working copy: `begin_round()` (make current state the new baseline) should be called after a
  fix is kept in the loop step (t36+). `apply_edit(Edit)` handles both cell and file edits so
  callers don't duplicate that logic. `bundle()` emits a minimal nbformat 4.4 JSON for notebooks
  with edited cells; the code-pulse adapters must either merge that or take `cell_order` + edits.
- Error signatures: `related_package` returns the top-level name (`google.colab` → `google`);
  t18 recipe signatures need `package: google` for the Colab recipe. Import names that differ
  from distribution names (`sklearn` vs `scikit-learn`) get `None` for the version.
- Ports/fakes: `RecipeStore.count_verified` semantics must match in the Postgres store.
  Confidential cleanup deletes `recipe_uses` rows; a delete method is needed on the Protocol.
  `MemoryRecipeStore` refuses `upsert_shipped` for a learned-recipe ID and refuses `set_status`
  changes on shipped recipes; the t12 migration trigger should enforce the same.

## reports

- The public labels are "Reproducible", "Reproducible with a tested fix", "Code or data
  unavailable", "Not automatically repairable" and "Not checked yet" (owner decision).
- `types.py` defines `FindingCard`, `StoredReport`, `RunType` and `LinkState`; step t05 should
  reuse `FindingCard`, not redefine it.
- `ChangeSet` stores the diff section as JSON; `ports.py` does not depend on `diff.py`.
- `DeliveryDeps` is built by `ReportsDeps.delivery()`.
- `OutboxStore` gains `get`, `find_by_key` and `last_change_covers_until`; `ReportStore` has its
  full method set.

## verifier

- The in-memory store refuses rows the database would refuse (data-missing runs never get
  `replicated` or `partial`); the Postgres store must raise the same errors.
- `PaperTextError` is raised for corrupt/oversized/empty/encrypted/non-PDF input; t06 should
  catch it and report `paper_text_unavailable` (R1.5).
- PDF section parser: a body line starting "Figure 3 shows …" is recorded as a caption; the
  figures step should prefer the entry with punctuation after the number.
- `PaperText.text` joins section texts with a blank line; a PDF section is titled `page N`.

## necromancer-mcp

- `swh.py:189`: `_max_polls = vault_max_wait_s / poll_interval` ignores the ~30 s rate-limiter
  wait per poll; real Vault limit is ~90 min instead of the 30 min in R4.4/R4.5. Use elapsed
  clock time instead.
- `swh.py:352`: snapshot fetch with `branches_count=1000` may miss HEAD's alias target; follow
  the next-branch link or return `Unavailable`.
- `swh.py:396`: directory lookup in `path_in_snapshot` is not wrapped in `cached_call`.
- `client.py:62`: `Fetcher` is built without `user_agent=build_user_agent(settings.contact_email)`.
- `client.py:18`: cache file is `results.sqlite3`; `design.md` line 145 says `necromancer-mcp.sqlite3`.
- `openalex.py:322`: DOI put into URL path unescaped; a SICI DOI with `#` or `?` truncates the
  request. Percent-encode the suffix.
- `zenodo.py:224`: DOI put into a Lucene query without escaping `"`; reject or escape quotes.
- `wayback.py:236`: availability API can return empty `archived_snapshots` under load, cached as
  `NotFound` for 1 h; consider confirming through CDX before reporting not-found.
- `arxiv.py:131`: only v1 and latest are listed; intermediate versions are missing.
- `arxiv.py:190`: every e-print download is labelled `application/gzip` even when arXiv serves
  a PDF or single file.
- `.dockerignore:1`: BuildKit may not apply this to `additional_contexts`; a local `.venv`,
  `.cache` or `tests` dir could be copied into the image.

## Build and CI

- GitGuardian's PR check flags `POSTGRES_PASSWORD: necro` and `NECRO_E2E_ROLE_PASSWORD: necro`
  in `.github/workflows/e2e.yml` although `.gitguardian.yaml` ignores the value `necro`. Plans
  land as one squash commit on top of main, so their PRs do not carry that file.
- `.env.example` is closed to agents by the local permission rule `**/.env.*`; new settings go
  through `C:/Users/bilal/projects/KiroWeen/.env-additions.txt` and one command the owner runs.

## necromancer-mcp (part 2: worker adapter)

- `mcp_sources/resolver.py` `_work` leaves `ror_id` and supplementary URLs empty and sets
  `publication_date_precision=None`, because the library does not return them yet. The
  resolver's affiliation and supplementary-link steps get less data until it does.
- `McpOpenAlexSource.work` falls back from DOI to arXiv id to OpenAlex id on `NotFound`: up to
  three calls per work. Note this in the resolver design.
- `_collect_works` reports a `NotFound` page as `SourceUnavailable("page_not_found")`. Check the
  resolver design does not expect "author has no works" as an empty list.
- `test_mcp_sources_boundaries.py` allow-lists `link_pulse.mcp_adapter`, `scheduler.wiring` and
  `link_pulse.wiring`, which do not exist yet; those checks pass trivially until link-pulse and
  scheduler-events land. Re-run them then.
- The host-string scan checks string constants only; hosts built by concatenation or f-strings
  are not caught.

## repair-loop (part 1)

- Rule 1 is not enforced against the repair agent: the prompt and the gate do not forbid inventing
  data, `np.random` or inline DataFrames in place of a read, or re-pointing a read to another URL.
- Agent dependency edits are unrestricted (direct URLs, `git+`, `--index-url`) and `check_literals`
  exempts whole dependency files; restrict agent edits to `name[extras]<specifier>` lines.
- `rules_env` tries releases after the publication cutoff (after the in-cutoff ones, R6.1) while
  `product.md` says never newer: confirm the intent and record it in the report text.
- `guard_env.check` is not called anywhere yet; the part 2 entry point must run it before any
  connection or provider is created.
- `model_calls` text of confidential runs persists until the R19 deletion job; `clear_text` and
  `delete_run_records` have no caller in part 1.
- `_CumulativeTrials._merged` (loop.py) uses `bundle.dependencies or accepted.dependencies`: a later
  round that legitimately empties the dependency list is ignored.
- Run the DB-backed tests that verify skips when no database is configured.
- The `kaggle-input-path` recipe rewrites to `/data/$rest` without checking the file exists; add a
  test that the rewrite cannot hide a `data_missing`. It also matches only a `FileNotFoundError`
  raised directly, not one raised inside pandas or numpy.
- `MemoryRepairStore.finish_run` (`repair/testing.py`) lacks the `data_missing` guard that
  `PgRepairStore` and the migration trigger now have.
- `LimitHit` has no value for the quota stop or "nothing left to try" (both use `limit_hit=None`);
  `CodeRuleResult.hint` cannot reach the agent (`RoundState` has no hint field); `CellSource` has no
  cell-dependency list.
- `openai_provider` remembers `function_call` batches in a bounded provider-side map because
  `Message` has no tool-calls field; a durable fix needs a field in `model/types.py`. Reasoning
  items are not echoed.
- `design.md`'s `repair_runs` table does not list `error_class`, `not_before`, `fix_attempt_ids`.
- Part 2 wiring: build `LearningDeps(PayloadJobVerdicts(), ...)`, `run_cli("repairing", ...)` and
  fill `RepairDeps.files`, `data_files` and `retry_after_could_not_check` from the production ports.

## scheduler-events

Design drift to settle:

- `design.md` (around line 356) says `PyPiClient` is the `PackageIndex`, but
  `scheduler/clients/pypi.PyPIClient` has no `upload_time`; the wiring uses code-pulse's
  `PyPIIndex`. Update the design or add `upload_time`.
- `design.md` (around line 358) says to adapt a code-pulse finding sink from
  `registry.get_finding_sink(DbRole.CODE_PULSE)`; code-pulse has no such port (findings travel in
  `StageResult` details). The text is stale.
- The fx10 review fix added two constraints the design does not list: `jobs.parent_job_id` FK
  (`ON DELETE SET NULL`) and the `jobs_not_own_parent` check.

Functional gaps:

- No Postgres `ScheduleSink` (`sibling_runs`, `mark_completed`): the real general worker passes
  `schedules=None`, so the router skips the parent `target_check` completion bookkeeping. Add it
  in the step that owns `schedules.py`/`router.py` and wire it in `_pg_worker_deps`.
- `PgStore.sync_config(ClaimConfig)` (writes `engine.set_scheduler_config`) is not called from
  `__main__.py`, so the general worker does not mirror its settings at start.
- No worker of any pool starts until `recipe_learning` is registered (repair-loop part 2
  wiring). The refusal is intended (`Registry.missing_handlers`), but deploys between the two
  landings will not start workers.
- Colab downloads use the resolver's `NotConfigured` downloader, so Drive-hosted Colab notebooks
  report as unavailable.
- Worker loop-thread ports share one DB connection that is not rebuilt on connection loss; only
  the queue store reconnects.
- A handler thread of an abandoned job (`worker._abandon`) keeps running after the lease is
  released, so another worker can start the same stage. Give handlers a cancel flag or wait for
  the thread before releasing.
- Jobs of kinds `render_pdf`, `notify`, `notify_digest`, `check_failed_notice` that a verifier
  worker completes and then crashes before settling sit in phase `route`, which no pool can claim;
  a stuck queued `notify` blocks every later one (`jobs_one_queued_notify`). Let `claim_job` give
  the verifier pool `route` for those kinds.
- `PgPoolStore.move_run` and `set_run_paper` raise; they are reached only in a paper-held resume,
  which is general-pool only.
- A confidential `claim_mapping` or `recipe_learning` job no longer leaves a log, so there is less
  to debug with for confidential runs.
- `wiring/code_pulse.py` imports the private `_mcp_sources` from `wiring/resolver.py`; give it a
  public name.
- The executor stores `recipe_learning` and `render_pdf` rows under stage `reported` in the run
  stage rows; check the reports spec expects that.

Security and exposure:

- The intake server is single-threaded `wsgiref` with a 60 s socket timeout: one slow client
  blocks the endpoint. Use a threaded server or a proxy with request timeouts before exposing it.
- `enqueue_job` returns the open job of a deduplicated key even when it belongs to another account
  (a paper shared by two targets): it leaks a job id and absorbs B's request into A's job. Scope
  the dedupe key by account for JWT callers.
- `adapters/target_reader.py` (`PgTargetReader`) reads `public.targets` directly as
  `necro_resolver`, which has no policy there; give it a definer function like
  `engine.catalog_targets()` or a web-panel policy.
- `PgSubmissionTargets` and a Postgres `CodeRunSource` live inside `__main__.py`; their SQL on
  `public.targets` and `journal_space_editors` is untested against the web-panel schema and the
  `necro_scheduler` grants are unchecked (the tables are not in this repo's migrations yet). The
  web-panel migration must grant `select` on `public.journal_space_editors` to `necro_scheduler`
  (or provide `engine.is_space_editor` and `engine.ensure_submission_target` definer functions).
- A new version of a submission whose earlier job is still open returns 409
  `submission_in_progress` and its files are dropped; the design does not list it. Decide whether
  that is the intended behaviour.
- A journal space without `intake_owner_id` makes the intake answer 500; decide whether it should
  be a defined 503.

## link-pulse

- `supabase/migrations/20261204200000_link-pulse_link_checks.sql:45`: consider adding `set search_path = ''` to `engine.link_checks_lost_immutable()` in a future hardening migration to match other trigger functions for Supabase Security Advisor (`SECURITY INVOKER` with no object lookups and execute already revoked).
- `services/worker/src/necromancer_worker/link_pulse/wiring.py`: expose a public `wayback_raw_url` helper on `mcp_adapter.py` instead of importing private `_SNAPSHOT_PREFIX`.
- `services/worker/src/necromancer_worker/link_pulse/wiring.py`: `close_deps` closes `probe`, `store`, and `reader`, but does not close `github_http`, `mcp_client`, or `FigshareClient`'s internal `HttpClient`, and `scheduler.Registry` lacks a shutdown hook for lazily-opened `_Once` resources.
- Figshare publishes only MD5; records are `name_only` evidence for `matching.py` (SHA-256 only).
- On Windows `socket.EAI_NODATA == socket.EAI_NONAME`, so `SocketDnsResolver` cannot distinguish them; Linux production is unaffected.
- GitHub returns 404 for a private repo without a token, so such a link reads `dead` (R2.6); worth noting in report wording. A renamed/transferred repo returns 301 and reads `could_not_check`/`http_other` (token never follows redirects).
- Archive matches listing the original URL with no matching file are rejected (`url_match_without_matching_file`); accepting the sole file would be a rule change.
- If `sink.add_finding` raises after a `link_checks` row is stored, a retry skips the already-stored row and does not resend the card; deduplication and idempotency on `link_checks/<row id>` belong in the reports finding sink or a future re-emit pass.
- `test_link_pulse_findings.py`'s `validate_card` test skips until `necromancer_worker.reports` lands on `main`.
- `test_link_pulse_boundaries.py` allow-lists `link_pulse/cleanup.py` strictly for `CleanupResult` and `CleanupTarget` from `necromancer_worker.scheduler.registry`.

## verifier (landing review)

- `services/worker/src/necromancer_worker/verifier/wiring.py:127,146-156`: `close_deps` closes the verifier DB connection but does not close any underlying DB/HTTP resources held inside `FacadeModel`; consider adding a `close()` hook on `FacadeModel`/`ModelFacade`.
- `services/worker/src/necromancer_worker/verifier/__main__.py:488`: CLI setup `except` tuple omits `ModelConfigError` (already caught in `wiring.py:324`).
- `services/worker/src/necromancer_worker/verifier/wiring.py:244-250`: `cleanup_participant` returns `done` (0 deleted) when `target.paper_id` is empty/None; safe today since verifier writes require `paper_id`, though checking `critical_cells` or logging a warning would add extra defense-in-depth.

## repair-loop (part 2)

- `services/worker/src/necromancer_worker/repair/wiring.py:295-322,593-594`: `build_deps`/`build_learning_deps` open persistent DB connections and `PyPiPackageVersions`'s `HttpClient` via `_Once` without a shutdown hook, and `__main__.py`/`learning_main.py` do not close deps in a `finally` block.
- `services/worker/src/necromancer_worker/repair/cleanup.py:138,170-189`: `deletion_state`/`deleted_at` are tracked in `MemoryDeletionStateStore` (durable cross-restart participant state lives in scheduler's `engine.cleanup_states`).
- `services/worker/tests/test_repair_boundaries.py:131-176`: 4 pre-existing Part-1 modules (`repair/guard.py:7`, `repair/guard_env.py:3`, `repair/prompt.py:6,8`, `repair/protection.py:10`) mention `claims`/`claim_results` in module docstrings only (0 references in non-docstring AST code); `test_repair_boundaries.py` also allow-lists `scheduler/config.py` solely for `OPENAI_API_KEY_PRIVATE` and `repair/cleanup.py` solely for `CleanupResult`/`CleanupTarget` from `scheduler.registry`.
- `services/worker/src/necromancer_worker/repair/adapters.py:167`: `_read_snapshot_notebook` joins `deps.work_root / run_id / "workspace" / rel` from `TrialPlan.notebooks`; consider validating `rel` with a relative-path guard like `wiring._safe_rel_posix` for defense-in-depth.
- `model/ports.py`'s `ModelCallStore` omits `clear_text` (implemented on `PgModelCallStore` and `MemoryModelCallStore`); `cleanup.py` uses a structural `ModelCallCleaner` Protocol.

## reports (landing review)

- `services/worker/src/necromancer_worker/reports/resurrection.py:59`: `_design` writes `- Label: {public_label(run.outcome)}` even when `run.confidential` is True; for confidential runs R17.2 expects no public status label (use `overall_status` + `reason_code` as `builder.py`/`pdf.py` do; non-blocking because resurrection specs stay in private `reports` storage behind RLS).
- `services/worker/src/necromancer_worker/reports/findings.py:147`: `validate_card` checks truthiness (`if card.get("after_snippet")`) rather than `is not None`, allowing `after_snippet: ""` on `scientific` cards even though `finding_sink.py:149` and the DB `CHECK` constraint properly reject it.
- `services/worker/src/necromancer_worker/reports/wiring.py:266`: `_TextModelBridge.close()` traverses private internals (`_adapter._calls._conn.close()`); consider adding a public `close()` method on `ModelFacade`.
- `services/worker/src/necromancer_worker/reports/__main__.py:100-115`: standalone CLI leaves cross-spec fact ports as `_UnwiredPort` placeholders, so only `render_pdf` works without an injected `deps_factory` (worker execution uses `reports.wiring`).
- Outbox: a row held by another job's live lease returns `completed` without a retry; if that job dies nothing re-queues the row automatically — consider a periodic sweep.
- Link-pulse dedup note: `public.findings` has no `UNIQUE` constraint on `(run_id, finding_key)` or `(run_id, evidence->>'log_location')` and non-reporter stage roles are INSERT-only, so `PgFindingSink` inserts without `RETURNING`; if dedup on `link_checks/<row id>` is desired, add a partial unique index and `ON CONFLICT DO NOTHING`.
- Confidential first-report notice: `outbox.immediate_row` returns `None` when `first_report=True` (zero change counts, R15.3); confirm whether R15.7 should emit a first-report notice for confidential runs.
- `reports/__init__.py` does not export `render_pdf` / `PdfRenderError` yet (callers import from `reports.pdf`).

## web-panel (landing review)

- `supabase/migrations/20261205030300_web-panel_removals.sql:90`: `request_removal` hardcodes `v_daily_limit constant int := 5`, whereas `apps/web/lib/removal.ts:107` reads `PANEL_REMOVAL_REQUESTS_PER_DAY`; lowering below 5 works in app code, while raising above 5 remains capped at 5 in SQL until `daily_limit` is passed or configured in DB.
- `apps/web/lib/removal.ts:60-83`: `isVerifiedAuthorForPaper` queries `authorships` via `createAdminClient()` without checking `is_public_paper(paperId)` first; adding that check prevents direct `checkRemovalEligibility(uuid)` probes against non-public paper UUIDs (UUIDv4 is unguessable and `request_removal` gates writes).
- `apps/web/lib/queries/public-paper.ts:878-882`: validate `http:`/`https:` scheme on `repoUrl` and `notebookUrl` before rendering `<a href>` on `/p/[paperId]` for defense-in-depth.
- `apps/web/app/targets/new/actions.ts:167-176`: reuse `lib/destinations.ts:validateDestination` instead of `detect-format.ts:checkDestination` so Telegram (1-4 digit chat IDs) and Slack URL validation match `targets/[id]` and `spaces/[spaceId]`.
- `apps/web/lib/queries/targets.ts:388-399`: `getTargetDetail` does not exclude `journal_space_id IS NOT NULL`, so a space editor opening `/targets/<submissionTargetId>` sees the non-space target layout with `/p/<id>` links instead of redirecting to `/spaces/<spaceId>` (no leak; RLS restricts to editors).
- `apps/web/lib/signed-url-keys.ts:71`: normalize `runId.toLowerCase()` in `expectedPrefix` so uppercase UUID path params match lowercase storage keys.
- `apps/web/tests/unit/bundle-scan.spec.ts:11`: add `"REMOVAL_IP_SALT"` to `SECRET_NAMES` alongside `SUPABASE_SERVICE_ROLE_KEY` and `ORCID_CLIENT_SECRET`.
- `supabase/config.toml` was generated with `supabase@2.122.1` (`supabase@3.5.0` loads it cleanly; `3.5.0`'s `init` defaults to `config.jsonc` while specs/tests expect `config.toml`).
- `t04` tightened notebook URL classification to mirror the resolver (`example.com .ipynb`, legacy `kaggle.com/<owner>/<slug>`, and GitHub non-`.ipynb` blobs classify as `unknown`).
- `DESIGN.md` lists `--rose` as `#e2a1a6` while `/design` no longer prints raw hex values.
- `PgSubmissionTargets` (`scheduler-events`): `t07` granted `necro_scheduler` `SELECT` on `public.journal_space_editors`/`public.journal_spaces` and `SELECT`/`INSERT` on `public.targets` with matching RLS policies; a journal space without `intake_owner_id` still returns 500 rather than a defined 503 unless decided otherwise.
