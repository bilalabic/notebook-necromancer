import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, anonClient, signInAs } from "./helpers";
import { SEED_ENGINE, SEED_PUBLIC, seedUserOf } from "./seed";

type PsqlResult = { ok: boolean; stdout: string; stderr: string };

let cachedDockerContainer: string | null | undefined;

function findSupabaseDbContainer(): string | null {
  if (cachedDockerContainer !== undefined) return cachedDockerContainer;
  try {
    const raw = execFileSync(
      "docker",
      ["ps", "--filter", "name=supabase_db_", "--format", "{{.Names}}"],
      { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] },
    ).trim();
    const names = raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    cachedDockerContainer =
      names.find((name) => name === "supabase_db_notebook-necromancer") ?? names[0] ?? null;
  } catch {
    cachedDockerContainer = null;
  }
  return cachedDockerContainer;
}

function runSql(statement: string): PsqlResult {
  const dbUrl =
    process.env.SUPABASE_DB_URL ??
    process.env.DB_URL ??
    "postgresql://postgres:postgres@127.0.0.1:54322/postgres";
  const psqlArgs = ["-v", "ON_ERROR_STOP=1", "-Atq", "-X", "-f", "-"];

  try {
    const stdout = execFileSync("psql", [dbUrl, ...psqlArgs], {
      input: `${statement}\n`,
      encoding: "utf8",
      stdio: ["pipe", "pipe", "pipe"],
    });
    return { ok: true, stdout: stdout.trim(), stderr: "" };
  } catch (err: unknown) {
    const error = err as NodeJS.ErrnoException & { stdout?: string; stderr?: string };
    if (error.code !== "ENOENT") {
      return {
        ok: false,
        stdout: (error.stdout ?? "").trim(),
        stderr: (error.stderr ?? error.message ?? "").trim(),
      };
    }
  }

  const container = findSupabaseDbContainer();
  if (!container) {
    throw new Error(
      "Neither `psql` nor a running local `supabase_db_*` Docker container is available for SQL checks.",
    );
  }

  try {
    const stdout = execFileSync(
      "docker",
      ["exec", "-i", container, "psql", "-U", "postgres", "-d", "postgres", ...psqlArgs],
      {
        input: `${statement}\n`,
        encoding: "utf8",
        stdio: ["pipe", "pipe", "pipe"],
      },
    );
    return { ok: true, stdout: stdout.trim(), stderr: "" };
  } catch (err: unknown) {
    const error = err as NodeJS.ErrnoException & { stdout?: string; stderr?: string };
    return {
      ok: false,
      stdout: (error.stdout ?? "").trim(),
      stderr: (error.stderr ?? error.message ?? "").trim(),
    };
  }
}

type PublicBoardRow = {
  paper_id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  public_label: string;
  reason_code: string | null;
  checked_at: string | null;
  last_check_failed_at: string | null;
  badge_text: string;
  pulse_points: unknown[];
  notebook_count?: number;
};

type PublicCountersPayload = {
  public_papers: number;
  notebooks_rerun_week: number;
  tested_fixes: number;
};

test.describe("Covers web-panel R1.8, R10, R10.11, R14.3, R14.5, R15, R17: six public definer functions", () => {
  test("anon reads only public non-confidential non-removed papers via public_board, public_paper, public_badge and is_public_paper", async () => {
    const anon = anonClient();
    const admin = adminClient();

    // Check whether t09's removal_requests table is already present.
    const removalProbe = await admin.from("removal_requests").select("id").limit(1);
    const hasRemovals = !removalProbe.error;

    // is_public_paper(p): public/demo/unchecked -> true; confidential/unknown -> false.
    expect((await anon.rpc("is_public_paper", { p: SEED_ENGINE.ownerPaperId })).data).toBe(true);
    expect((await anon.rpc("is_public_paper", { p: SEED_PUBLIC.demoPaperId })).data).toBe(true);
    expect((await anon.rpc("is_public_paper", { p: SEED_PUBLIC.uncheckedPaperId })).data).toBe(
      true,
    );
    expect((await anon.rpc("is_public_paper", { p: SEED_ENGINE.submissionPaperId })).data).toBe(
      false,
    );
    expect(
      (await anon.rpc("is_public_paper", { p: SEED_PUBLIC.confidentialRecentPaperId })).data,
    ).toBe(false);
    expect((await anon.rpc("is_public_paper", { p: randomUUID() })).data).toBe(false);
    if (hasRemovals) {
      expect((await anon.rpc("is_public_paper", { p: SEED_PUBLIC.removedPaperId })).data).toBe(
        false,
      );
    }

    // public_board(): contains public/demo/unchecked papers, never confidential (or removed).
    const boardRes = await anon.rpc("public_board");
    expect(boardRes.error).toBeNull();
    const boardRows = (boardRes.data ?? []) as PublicBoardRow[];
    const byId = new Map(boardRows.map((row) => [row.paper_id, row]));

    expect(byId.has(SEED_ENGINE.ownerPaperId)).toBe(true);
    expect(byId.has(SEED_ENGINE.otherPaperId)).toBe(true);
    expect(byId.has(SEED_PUBLIC.demoPaperId)).toBe(true);
    expect(byId.has(SEED_PUBLIC.uncheckedPaperId)).toBe(true);
    expect(byId.has(SEED_ENGINE.submissionPaperId)).toBe(false);
    expect(byId.has(SEED_PUBLIC.confidentialRecentPaperId)).toBe(false);
    if (hasRemovals) {
      expect(byId.has(SEED_PUBLIC.removedPaperId)).toBe(false);
    }

    // Checked demo paper row has verbatim label, badge text, date and pulse points.
    const demoRow = byId.get(SEED_PUBLIC.demoPaperId)!;
    expect(demoRow.public_label).toBe("Reproducible with a tested fix");
    expect(demoRow.reason_code).toBe("dependency_repaired");
    expect(demoRow.badge_text).toBe("Necromancer: Reproducible with a tested fix");
    expect(demoRow.checked_at).not.toBeNull();
    expect(Array.isArray(demoRow.pulse_points)).toBe(true);
    expect(demoRow.pulse_points.length).toBeGreaterThanOrEqual(1);
    expect(demoRow.notebook_count).toBe(2);

    // Never-checked public paper returns 'Not checked yet' / 'Necromancer: Not checked yet' and null date (R14.5).
    const uncheckedRow = byId.get(SEED_PUBLIC.uncheckedPaperId)!;
    expect(uncheckedRow.public_label).toBe("Not checked yet");
    expect(uncheckedRow.badge_text).toBe("Necromancer: Not checked yet");
    expect(uncheckedRow.checked_at).toBeNull();
    expect(uncheckedRow.pulse_points).toEqual([]);

    // public_badge(p): checked paper has badge_text + checked_at; never-checked has default + null;
    // confidential/removed/unknown returns null (R14.3, R14.5).
    const demoBadge = await anon.rpc("public_badge", { p: SEED_PUBLIC.demoPaperId });
    expect(demoBadge.error).toBeNull();
    expect(demoBadge.data).toMatchObject({
      badge_text: "Necromancer: Reproducible with a tested fix",
    });
    expect((demoBadge.data as { checked_at: string | null }).checked_at).not.toBeNull();

    const uncheckedBadge = await anon.rpc("public_badge", { p: SEED_PUBLIC.uncheckedPaperId });
    expect(uncheckedBadge.error).toBeNull();
    expect(uncheckedBadge.data).toEqual({
      badge_text: "Necromancer: Not checked yet",
      checked_at: null,
    });

    expect((await anon.rpc("public_badge", { p: SEED_ENGINE.submissionPaperId })).data).toBeNull();
    expect(
      (await anon.rpc("public_badge", { p: SEED_PUBLIC.confidentialRecentPaperId })).data,
    ).toBeNull();
    expect((await anon.rpc("public_badge", { p: randomUUID() })).data).toBeNull();
    if (hasRemovals) {
      expect((await anon.rpc("public_badge", { p: SEED_PUBLIC.removedPaperId })).data).toBeNull();
    }

    // public_paper(p): returns structured payload for public papers and null for non-public papers (R15).
    const demoPaper = await anon.rpc("public_paper", { p: SEED_PUBLIC.demoPaperId });
    expect(demoPaper.error).toBeNull();
    const demoPayload = demoPaper.data as Record<string, unknown>;
    expect(demoPayload).not.toBeNull();
    expect((demoPayload.paper as Record<string, unknown>).doi).toBe(SEED_PUBLIC.demoPaperDoi);
    expect((demoPayload.status as Record<string, unknown>).public_label).toBe(
      "Reproducible with a tested fix",
    );
    expect(Array.isArray(demoPayload.artifacts)).toBe(true);
    expect((demoPayload.artifacts as unknown[]).length).toBe(3);
    expect(demoPayload.latest_report).not.toBeNull();

    const uncheckedPaper = await anon.rpc("public_paper", { p: SEED_PUBLIC.uncheckedPaperId });
    expect(uncheckedPaper.error).toBeNull();
    const uncheckedPayload = uncheckedPaper.data as Record<string, unknown>;
    expect((uncheckedPayload.status as Record<string, unknown>).public_label).toBe(
      "Not checked yet",
    );
    expect(uncheckedPayload.latest_report).toBeNull();
    expect(uncheckedPayload.badge).toEqual({
      badge_text: "Necromancer: Not checked yet",
      checked_at: null,
    });

    expect((await anon.rpc("public_paper", { p: SEED_ENGINE.submissionPaperId })).data).toBeNull();
    expect(
      (await anon.rpc("public_paper", { p: SEED_PUBLIC.confidentialRecentPaperId })).data,
    ).toBeNull();
    expect((await anon.rpc("public_paper", { p: randomUUID() })).data).toBeNull();
    if (hasRemovals) {
      expect((await anon.rpc("public_paper", { p: SEED_PUBLIC.removedPaperId })).data).toBeNull();
    }

    // Authenticated callers can also invoke the six public functions.
    const { client: ownerClient } = await signInAs(seedUserOf("owner"));
    expect((await ownerClient.rpc("is_public_paper", { p: SEED_PUBLIC.demoPaperId })).data).toBe(
      true,
    );
    expect((await ownerClient.rpc("engine_status")).error).toBeNull();
  });

  test("engine_status() reflects fresh, stale, stopped and empty worker heartbeats (R17.3)", async () => {
    // Live PostgREST RPC works for anon and returns { paused: boolean }.
    const live = await anonClient().rpc("engine_status");
    expect(live.error).toBeNull();
    expect(typeof (live.data as { paused?: unknown })?.paused).toBe("boolean");

    // Verify all four heartbeat scenarios atomically inside rolled-back transactions as anon so
    // parallel specs sharing worker_heartbeats never race.
    const freshRunning = runSql(
      "BEGIN; " +
        "DELETE FROM public.worker_heartbeats; " +
        "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at) " +
        "VALUES ('pv-fresh', 'general', 'running', now()); " +
        "SET LOCAL ROLE anon; " +
        "SELECT public.engine_status(); " +
        "ROLLBACK;",
    );
    expect(freshRunning.ok, freshRunning.stderr).toBe(true);
    expect(JSON.parse(freshRunning.stdout)).toEqual({ paused: false });

    const staleRunning = runSql(
      "BEGIN; " +
        "DELETE FROM public.worker_heartbeats; " +
        "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at) " +
        "VALUES ('pv-stale', 'general', 'running', now() - interval '10 minutes'); " +
        "SET LOCAL ROLE anon; " +
        "SELECT public.engine_status(); " +
        "ROLLBACK;",
    );
    expect(staleRunning.ok, staleRunning.stderr).toBe(true);
    expect(JSON.parse(staleRunning.stdout)).toEqual({ paused: true });

    const stoppedWorker = runSql(
      "BEGIN; " +
        "DELETE FROM public.worker_heartbeats; " +
        "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at) " +
        "VALUES ('pv-stopped', 'verifier', 'stopped', now()); " +
        "SET LOCAL ROLE anon; " +
        "SELECT public.engine_status(); " +
        "ROLLBACK;",
    );
    expect(stoppedWorker.ok, stoppedWorker.stderr).toBe(true);
    expect(JSON.parse(stoppedWorker.stdout)).toEqual({ paused: true });

    const emptyHeartbeats = runSql(
      "BEGIN; " +
        "DELETE FROM public.worker_heartbeats; " +
        "SET LOCAL ROLE anon; " +
        "SELECT public.engine_status(); " +
        "ROLLBACK;",
    );
    expect(emptyHeartbeats.ok, emptyHeartbeats.stderr).toBe(true);
    expect(JSON.parse(emptyHeartbeats.stdout)).toEqual({ paused: true });

    const mixedWorkers = runSql(
      "BEGIN; " +
        "DELETE FROM public.worker_heartbeats; " +
        "INSERT INTO public.worker_heartbeats (worker_id, pool, state, last_seen_at) VALUES " +
        "('pv-mix-stale', 'general', 'running', now() - interval '10 minutes'), " +
        "('pv-mix-stopped', 'verifier', 'stopped', now()), " +
        "('pv-mix-fresh', 'repairer', 'running', now()); " +
        "SET LOCAL ROLE anon; " +
        "SELECT public.engine_status(); " +
        "ROLLBACK;",
    );
    expect(mixedWorkers.ok, mixedWorkers.stderr).toBe(true);
    expect(JSON.parse(mixedWorkers.stdout)).toEqual({ paused: false });
  });

  test("public_counters() equals seeded counts, ignores confidential/removed/older/failed rows, and returns zeros on an empty database (R1.8, R10.11)", async () => {
    // Live PostgREST RPC works for anon and returns at least the seeded public counts.
    const live = await anonClient().rpc("public_counters");
    expect(live.error).toBeNull();
    const liveCounts = live.data as PublicCountersPayload;
    expect(liveCounts.public_papers).toBeGreaterThanOrEqual(4);
    expect(liveCounts.notebooks_rerun_week).toBeGreaterThanOrEqual(2);
    expect(liveCounts.tested_fixes).toBeGreaterThanOrEqual(2);

    // Atomic isolated verification inside one rolled-back transaction (no race with parallel specs):
    // 1. Empty database returns {0, 0, 0}.
    // 2. Public paper with 2 notebooks, 1 code artifact, recent completed code_pulse run,
    //    1 works_in_sandbox + 1 failed_in_sandbox finding -> {1, 2, 1}.
    // 3. Adding an older-than-7-day public paper with 1 notebook and 0 fixes -> {2, 2, 1}.
    // 4. Adding a confidential paper with 1 notebook, recent run, 1 works_in_sandbox -> still {2, 2, 1}.
    // 5. Superseding paper 1's report with a newer clean report -> tested_fixes drops to 0: {2, 2, 0}.
    // 6. When removal_requests exists, accepting a removal for paper 1 drops it from all counters: {1, 0, 0}.
    const p1 = randomUUID();
    const p2 = randomUUID();
    const pConf = randomUUID();
    const r1 = randomUUID();
    const r1Newer = randomUUID();
    const r2Old = randomUUID();
    const rConf = randomUUID();

    const counterSteps = runSql(
      "BEGIN; " +
        "DO $$ BEGIN IF to_regclass('public.removal_requests') IS NOT NULL THEN DELETE FROM public.removal_requests; END IF; END $$; " +
        "DELETE FROM public.badges; " +
        "DELETE FROM public.resurrection_specs; " +
        "DELETE FROM public.findings; " +
        "DELETE FROM public.reports; " +
        "DELETE FROM public.run_stages; " +
        "DELETE FROM public.runs; " +
        "DELETE FROM public.artifacts; " +
        "DELETE FROM public.target_papers; " +
        "DELETE FROM public.authorships; " +
        "DELETE FROM public.papers; " +
        "SET LOCAL ROLE anon; " +
        "SELECT 'empty|' || public.public_counters()::text; " +
        "RESET ROLE; " +
        // Paper 1: public, 2 notebooks + 1 code artifact, recent run, 1 works_in_sandbox + 1 failed_in_sandbox
        `INSERT INTO public.papers (id, doi, title, confidential) VALUES ` +
        `('${p1}', '10.0000/pv-c1-${p1.slice(0, 8)}', 'Synthetic Counter Paper 1', false), ` +
        `('${p2}', '10.0000/pv-c2-${p2.slice(0, 8)}', 'Synthetic Counter Paper 2', false), ` +
        `('${pConf}', '10.0000/pv-cc-${pConf.slice(0, 8)}', 'Synthetic Counter Confidential', true); ` +
        `INSERT INTO public.artifacts (paper_id, kind, source, url, normalized_url, discovery_step) VALUES ` +
        `('${p1}', 'code', 'github', 'https://github.com/example-org/c1', 'https://github.com/example-org/c1', 'test'), ` +
        `('${p1}', 'notebook', 'github', 'https://github.com/example-org/c1/a.ipynb', 'https://github.com/example-org/c1/a.ipynb', 'test'), ` +
        `('${p1}', 'notebook', 'github', 'https://github.com/example-org/c1/b.ipynb', 'https://github.com/example-org/c1/b.ipynb', 'test'), ` +
        `('${p2}', 'notebook', 'github', 'https://github.com/example-org/c2/old.ipynb', 'https://github.com/example-org/c2/old.ipynb', 'test'), ` +
        `('${pConf}', 'notebook', 'code', 'https://example.test/conf/c.ipynb', 'https://example.test/conf/c.ipynb', 'test'); ` +
        `INSERT INTO public.runs (id, paper_id, job_id, run_type, stage, confidential, outcome, closed_reason, closed_at) VALUES ` +
        `('${r1}', '${p1}', '${randomUUID()}', 'code_pulse', 'reported', false, 'repaired', 'reported', now() - interval '2 days'), ` +
        `('${r2Old}', '${p2}', '${randomUUID()}', 'code_pulse', 'reported', false, 'working', 'reported', now() - interval '14 days'), ` +
        `('${rConf}', '${pConf}', '${randomUUID()}', 'code_pulse', 'reported', true, 'repaired', 'reported', now() - interval '1 day'); ` +
        `INSERT INTO public.reports (run_id, paper_id, run_type, schema_version, report, overall_status, public_label, achieved_level, confidential, checked_at) VALUES ` +
        `('${r1}', '${p1}', 'code_pulse', 1, '{}'::jsonb, 'repairable', 'Reproducible with a tested fix', 1, false, now() - interval '2 days'), ` +
        `('${r2Old}', '${p2}', 'code_pulse', 1, '{}'::jsonb, 'working', 'Reproducible', 1, false, now() - interval '14 days'), ` +
        `('${rConf}', '${pConf}', 'code_pulse', 1, '{}'::jsonb, 'repairable', NULL, 1, true, now() - interval '1 day'); ` +
        `INSERT INTO public.findings (run_id, stage, what_broke, why, fix_status, class, priority, finding_key) VALUES ` +
        `('${r1}', 'repairing', 'Synthetic fix works', 'Why', 'works_in_sandbox', 'plumbing', 'high', 'k1'), ` +
        `('${r1}', 'repairing', 'Synthetic fix failed', 'Why', 'failed_in_sandbox', 'plumbing', 'low', 'k2'), ` +
        `('${rConf}', 'repairing', 'Synthetic conf fix', 'Why', 'works_in_sandbox', 'plumbing', 'high', 'k3'); ` +
        "SET LOCAL ROLE anon; " +
        "SELECT 'seeded|' || public.public_counters()::text; " +
        "RESET ROLE; " +
        // Newer report on p1 with 0 findings supersedes r1 -> tested_fixes drops to 0.
        `INSERT INTO public.runs (id, paper_id, job_id, run_type, stage, confidential, outcome, closed_reason, closed_at) VALUES ` +
        `('${r1Newer}', '${p1}', '${randomUUID()}', 'code_pulse', 'reported', false, 'working', 'reported', now() - interval '1 hour'); ` +
        `INSERT INTO public.reports (run_id, paper_id, run_type, schema_version, report, overall_status, public_label, achieved_level, confidential, checked_at) VALUES ` +
        `('${r1Newer}', '${p1}', 'code_pulse', 1, '{}'::jsonb, 'working', 'Reproducible', 1, false, now() - interval '1 hour'); ` +
        "SET LOCAL ROLE anon; " +
        "SELECT 'superseded|' || public.public_counters()::text; " +
        "RESET ROLE; " +
        // Removal test: if removal_requests exists (post-t09) insert an accepted_author row;
        // otherwise create a transaction-local table with the t09 shape to prove is_public_paper honors it.
        "DO $$ BEGIN " +
        "  IF to_regclass('public.removal_requests') IS NULL THEN " +
        "    CREATE TABLE public.removal_requests (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), paper_id uuid NOT NULL, contact_email text, ip_hash text NOT NULL, status text NOT NULL); " +
        "  END IF; " +
        "END $$; " +
        `INSERT INTO public.removal_requests (paper_id, contact_email, ip_hash, status) VALUES ('${p1}', 'author@seed.example.test', 'synthetic-pv-hash', 'accepted_author'); ` +
        "SET LOCAL ROLE anon; " +
        "SELECT 'removed|' || public.public_counters()::text; " +
        `SELECT 'removed_public|' || public.is_public_paper('${p1}'::uuid)::text; ` +
        `SELECT 'removed_badge|' || COALESCE(public.public_badge('${p1}'::uuid)::text, 'NULL'); ` +
        "ROLLBACK;",
    );
    expect(counterSteps.ok, counterSteps.stderr).toBe(true);

    const parsed = new Map<string, string>();
    for (const line of counterSteps.stdout.split(/\r?\n/)) {
      const idx = line.indexOf("|");
      if (idx > 0) {
        parsed.set(line.slice(0, idx), line.slice(idx + 1));
      }
    }

    expect(JSON.parse(parsed.get("empty")!)).toEqual({
      public_papers: 0,
      notebooks_rerun_week: 0,
      tested_fixes: 0,
    });
    expect(JSON.parse(parsed.get("seeded")!)).toEqual({
      public_papers: 2,
      notebooks_rerun_week: 2,
      tested_fixes: 1,
    });
    expect(JSON.parse(parsed.get("superseded")!)).toEqual({
      public_papers: 2,
      notebooks_rerun_week: 2,
      tested_fixes: 0,
    });
    expect(JSON.parse(parsed.get("removed")!)).toEqual({
      public_papers: 1,
      notebooks_rerun_week: 0,
      tested_fixes: 0,
    });
    expect(parsed.get("removed_public")).toBe("false");
    expect(parsed.get("removed_badge")).toBe("NULL");
  });

  test("only the six public definer functions are executable by anon, with fixed search_path and no table privileges", () => {
    const anonFunctions = runSql(
      "SELECT string_agg(p.proname, ',' ORDER BY p.proname) " +
        "FROM pg_proc AS p " +
        "JOIN pg_namespace AS n ON n.oid = p.pronamespace " +
        "WHERE n.nspname = 'public' " +
        "AND NOT EXISTS (SELECT 1 FROM pg_depend AS d WHERE d.objid = p.oid AND d.deptype = 'e') " +
        "AND has_function_privilege('anon', p.oid, 'EXECUTE')",
    );
    expect(anonFunctions.ok, anonFunctions.stderr).toBe(true);
    expect(anonFunctions.stdout).toBe(
      "engine_status,is_public_paper,public_badge,public_board,public_counters,public_paper",
    );

    const definerCheck = runSql(
      "SELECT count(*) " +
        "FROM pg_proc AS p " +
        "JOIN pg_namespace AS n ON n.oid = p.pronamespace " +
        "WHERE n.nspname = 'public' " +
        "AND p.proname IN ('engine_status','is_public_paper','public_badge','public_board','public_counters','public_paper') " +
        "AND p.prosecdef " +
        "AND 'search_path=pg_catalog, public, pg_temp' = ANY(p.proconfig) " +
        "AND NOT has_function_privilege('public', p.oid, 'EXECUTE')",
    );
    expect(definerCheck.ok, definerCheck.stderr).toBe(true);
    expect(definerCheck.stdout).toBe("6");

    const anonTables = runSql(
      "SELECT count(*) " +
        "FROM pg_class AS c " +
        "JOIN pg_namespace AS n ON n.oid = c.relnamespace " +
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') " +
        "AND (has_table_privilege('anon', c.oid, 'SELECT') " +
        "  OR has_table_privilege('anon', c.oid, 'INSERT') " +
        "  OR has_table_privilege('anon', c.oid, 'UPDATE') " +
        "  OR has_table_privilege('anon', c.oid, 'DELETE'))",
    );
    expect(anonTables.ok, anonTables.stderr).toBe(true);
    expect(anonTables.stdout).toBe("0");
  });
});
