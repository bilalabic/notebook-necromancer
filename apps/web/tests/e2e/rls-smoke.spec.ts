import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, anonClient, signInAs } from "./helpers";
import { SEED_ENGINE, SEED_PANEL, seedUserOf } from "./seed";

const ANON_BLOCKED_RELATIONS = [
  "users",
  "channel_destinations",
  "journal_spaces",
  "journal_space_editors",
  "targets",
  "subunit_approvals",
  "papers",
  "artifacts",
  "authorships",
  "target_papers",
  "target_resolutions",
  "institution_candidates",
  "subunit_author_matches",
  "jobs",
  "runs",
  "run_stages",
  "worker_heartbeats",
  "reports",
  "badges",
  "findings",
  "resurrection_specs",
  "paper_status",
] as const;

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

function resolvedDbUrl(): string {
  return (
    process.env.SUPABASE_DB_URL ??
    process.env.DB_URL ??
    "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
  );
}

function localSupabaseAdminUrl(dbUrl: string): string | null {
  try {
    const parsed = new URL(dbUrl);
    const isLocalHost = parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost";
    if (!isLocalHost || parsed.username !== "postgres") return null;
    parsed.username = "supabase_admin";
    return parsed.toString();
  } catch {
    return null;
  }
}

function runSql(statement: string, dbUrlOverride?: string, dockerUser = "postgres"): PsqlResult {
  const dbUrl = dbUrlOverride ?? resolvedDbUrl();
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
      "Neither `psql` nor a running local `supabase_db_*` Docker container is available for engine-role SQL checks.",
    );
  }

  try {
    const stdout = execFileSync(
      "docker",
      ["exec", "-i", container, "psql", "-U", dockerUser, "-d", "postgres", ...psqlArgs],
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

test.describe("Covers web-panel R4, R8.8, R16.3: RLS isolation, target writes and confidential rows", () => {
  test("two signed-in users cannot see each other's targets, jobs or private helper tables", async () => {
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const editor = seedUserOf("editor");
    const operator = seedUserOf("operator");

    const { client: ownerClient } = await signInAs(owner);
    const { client: otherClient } = await signInAs(other);
    const { client: editorClient } = await signInAs(editor);
    const { client: operatorClient } = await signInAs(operator);

    // users: each member reads only their own row (R4.9).
    const ownerUsers = await ownerClient.from("users").select("id");
    expect(ownerUsers.error).toBeNull();
    expect((ownerUsers.data ?? []).map((r) => r.id)).toEqual([owner.id]);

    const otherUsers = await otherClient.from("users").select("id");
    expect(otherUsers.error).toBeNull();
    expect((otherUsers.data ?? []).map((r) => r.id)).toEqual([other.id]);

    // targets: owner and other cannot see each other's targets or confidential submissions (R4.2, R16.3).
    const ownerTargets = await ownerClient.from("targets").select("id");
    expect(ownerTargets.error).toBeNull();
    const ownerTargetIds = (ownerTargets.data ?? []).map((r) => r.id);
    expect(ownerTargetIds).toContain(SEED_PANEL.ownerPaperTargetId);
    expect(ownerTargetIds).toContain(SEED_PANEL.ownerSubunitTargetId);
    expect(ownerTargetIds).not.toContain(SEED_PANEL.otherPaperTargetId);
    expect(ownerTargetIds).not.toContain(SEED_PANEL.submissionTargetId);

    const otherTargets = await otherClient.from("targets").select("id");
    expect(otherTargets.error).toBeNull();
    const otherTargetIds = (otherTargets.data ?? []).map((r) => r.id);
    expect(otherTargetIds).toContain(SEED_PANEL.otherPaperTargetId);
    expect(otherTargetIds).not.toContain(SEED_PANEL.ownerPaperTargetId);
    expect(otherTargetIds).not.toContain(SEED_PANEL.ownerSubunitTargetId);
    expect(otherTargetIds).not.toContain(SEED_PANEL.submissionTargetId);

    // target_papers and target_resolutions follow target access.
    const ownerLinks = await ownerClient.from("target_papers").select("target_id");
    expect(ownerLinks.error).toBeNull();
    expect((ownerLinks.data ?? []).map((r) => r.target_id)).not.toContain(
      SEED_PANEL.otherPaperTargetId,
    );
    expect((ownerLinks.data ?? []).map((r) => r.target_id)).not.toContain(
      SEED_PANEL.submissionTargetId,
    );

    const otherResolutions = await otherClient.from("target_resolutions").select("target_id");
    expect(otherResolutions.error).toBeNull();
    expect((otherResolutions.data ?? []).map((r) => r.target_id)).toContain(
      SEED_PANEL.otherPaperTargetId,
    );
    expect((otherResolutions.data ?? []).map((r) => r.target_id)).not.toContain(
      SEED_PANEL.ownerPaperTargetId,
    );

    // jobs: each user sees only jobs of their own targets/requests (and edited spaces) (R4.8).
    const ownerJobs = await ownerClient.from("jobs").select("id");
    expect(ownerJobs.error).toBeNull();
    const ownerJobIds = (ownerJobs.data ?? []).map((r) => r.id);
    expect(ownerJobIds).toContain(SEED_ENGINE.ownerRunJobId);
    expect(ownerJobIds).toContain(SEED_ENGINE.ownerInstSearchJobId);
    expect(ownerJobIds).not.toContain(SEED_ENGINE.otherRunJobId);
    expect(ownerJobIds).not.toContain(SEED_ENGINE.submissionRunJobId);

    const otherJobs = await otherClient.from("jobs").select("id");
    expect(otherJobs.error).toBeNull();
    const otherJobIds = (otherJobs.data ?? []).map((r) => r.id);
    expect(otherJobIds).toContain(SEED_ENGINE.otherRunJobId);
    expect(otherJobIds).not.toContain(SEED_ENGINE.ownerRunJobId);
    expect(otherJobIds).not.toContain(SEED_ENGINE.ownerInstSearchJobId);
    expect(otherJobIds).not.toContain(SEED_ENGINE.submissionRunJobId);

    // institution_candidates, subunit_author_matches and subunit_approvals stay scoped to owner.
    const ownerCandidates = await ownerClient.from("institution_candidates").select("job_id, ror_id");
    expect(ownerCandidates.error).toBeNull();
    expect(ownerCandidates.data).toContainEqual({
      job_id: SEED_ENGINE.ownerInstSearchJobId,
      ror_id: SEED_ENGINE.ownerInstCandidateRor,
    });

    const otherCandidates = await otherClient.from("institution_candidates").select("job_id");
    expect(otherCandidates.error).toBeNull();
    expect((otherCandidates.data ?? []).map((r) => r.job_id)).not.toContain(
      SEED_ENGINE.ownerInstSearchJobId,
    );

    const ownerMatches = await ownerClient.from("subunit_author_matches").select("target_id");
    expect(ownerMatches.error).toBeNull();
    expect((ownerMatches.data ?? []).map((r) => r.target_id)).toContain(
      SEED_PANEL.ownerSubunitTargetId,
    );

    const otherMatches = await otherClient.from("subunit_author_matches").select("target_id");
    expect(otherMatches.error).toBeNull();
    expect(otherMatches.data ?? []).toEqual([]);

    const otherApprovals = await otherClient.from("subunit_approvals").select("target_id");
    expect(otherApprovals.error).toBeNull();
    expect(otherApprovals.data ?? []).toEqual([]);

    // Non-editors cannot see journal_spaces, journal_space_editors or confidential paper/run/report/finding/spec rows.
    for (const nonEditor of [ownerClient, otherClient, operatorClient]) {
      expect((await nonEditor.from("journal_spaces").select("id")).data ?? []).toEqual([]);
      expect((await nonEditor.from("journal_space_editors").select("space_id")).data ?? []).toEqual(
        [],
      );
      expect(
        (await nonEditor.from("papers").select("id").eq("id", SEED_ENGINE.submissionPaperId))
          .data ?? [],
      ).toEqual([]);
      expect(
        (
          await nonEditor
            .from("artifacts")
            .select("id")
            .eq("paper_id", SEED_ENGINE.submissionPaperId)
        ).data ?? [],
      ).toEqual([]);
      expect(
        (
          await nonEditor
            .from("authorships")
            .select("paper_id")
            .eq("paper_id", SEED_ENGINE.submissionPaperId)
        ).data ?? [],
      ).toEqual([]);
      expect(
        (await nonEditor.from("runs").select("id").eq("id", SEED_ENGINE.submissionRunId)).data ??
          [],
      ).toEqual([]);
      expect(
        (
          await nonEditor
            .from("run_stages")
            .select("id")
            .eq("id", SEED_ENGINE.submissionStageId)
        ).data ?? [],
      ).toEqual([]);
      expect(
        (await nonEditor.from("reports").select("id").eq("id", SEED_ENGINE.submissionReportId))
          .data ?? [],
      ).toEqual([]);
      expect(
        (await nonEditor.from("findings").select("id").eq("id", SEED_ENGINE.submissionFindingId))
          .data ?? [],
      ).toEqual([]);
      expect(
        (
          await nonEditor
            .from("resurrection_specs")
            .select("run_id")
            .eq("run_id", SEED_ENGINE.submissionRunId)
        ).data ?? [],
      ).toEqual([]);
    }

    // Editor sees their journal space and every linked confidential row (R4.4, R16.3).
    expect((await editorClient.from("journal_spaces").select("id")).data).toContainEqual({
      id: SEED_PANEL.journalSpaceId,
    });
    expect(
      (await editorClient.from("targets").select("id").eq("id", SEED_PANEL.submissionTargetId))
        .data,
    ).toHaveLength(1);
    expect(
      (await editorClient.from("papers").select("id").eq("id", SEED_ENGINE.submissionPaperId)).data,
    ).toHaveLength(1);
    expect(
      (await editorClient.from("runs").select("id").eq("id", SEED_ENGINE.submissionRunId)).data,
    ).toHaveLength(1);
    expect(
      (await editorClient.from("run_stages").select("id").eq("id", SEED_ENGINE.submissionStageId))
        .data,
    ).toHaveLength(1);
    expect(
      (await editorClient.from("reports").select("id").eq("id", SEED_ENGINE.submissionReportId))
        .data,
    ).toHaveLength(1);
    expect(
      (await editorClient.from("findings").select("id").eq("id", SEED_ENGINE.submissionFindingId))
        .data,
    ).toHaveLength(1);
    expect(
      (
        await editorClient
          .from("resurrection_specs")
          .select("run_id")
          .eq("run_id", SEED_ENGINE.submissionRunId)
      ).data,
    ).toHaveLength(1);

    // Public papers and their artifacts, runs, reports, findings, badges and specs are readable by authenticated users.
    expect(
      (await otherClient.from("papers").select("id").eq("id", SEED_ENGINE.ownerPaperId)).data,
    ).toHaveLength(1);
    expect(
      (await otherClient.from("reports").select("id").eq("id", SEED_ENGINE.ownerReportId)).data,
    ).toHaveLength(1);
    expect(
      (await otherClient.from("badges").select("paper_id").eq("paper_id", SEED_ENGINE.ownerPaperId))
        .data,
    ).toHaveLength(1);
    expect(
      (await ownerClient.from("findings").select("id").eq("id", SEED_ENGINE.otherFindingId)).data,
    ).toHaveLength(1);

    // worker_heartbeats has no authenticated policy (panel uses engine_status() instead).
    expect((await ownerClient.from("worker_heartbeats").select("worker_id")).data ?? []).toEqual(
      [],
    );

    // Helper functions: is_operator() and can_see_paper(uuid) return expected booleans for authenticated only.
    expect((await operatorClient.rpc("is_operator")).data).toBe(true);
    expect((await ownerClient.rpc("is_operator")).data).toBe(false);
    expect(
      (await editorClient.rpc("can_see_paper", { p: SEED_ENGINE.submissionPaperId })).data,
    ).toBe(true);
    expect(
      (await ownerClient.rpc("can_see_paper", { p: SEED_ENGINE.submissionPaperId })).data,
    ).toBe(false);
    expect((await ownerClient.rpc("can_see_paper", { p: SEED_ENGINE.ownerPaperId })).data).toBe(
      true,
    );
  });

  test("anon reads no base-table row and cannot execute authenticated helper functions (R4.3, R4.10, R16.3)", async () => {
    const anon = anonClient();

    for (const relation of ANON_BLOCKED_RELATIONS) {
      const res = await anon.from(relation).select("*").limit(1);
      expect(res.error?.code, `anon SELECT on public.${relation}`).toBe("42501");
      expect(res.data, `anon rows on public.${relation}`).toBeNull();
    }

    const anonIsOperator = await anon.rpc("is_operator");
    expect(anonIsOperator.error?.code).toBe("42501");

    const anonCanSee = await anon.rpc("can_see_paper", { p: SEED_ENGINE.ownerPaperId });
    expect(anonCanSee.error?.code).toBe("42501");
  });

  test("targets writes enforce ownership, reject space/submission/foreign destination inserts, and allow own CRUD (R4.2, R4.11, R8.8)", async () => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const editor = seedUserOf("editor");

    const { client: ownerClient } = await signInAs(owner);
    const { client: editorClient } = await signInAs(editor);

    // Foreign owner_id rejected by RLS WITH CHECK (42501).
    const foreignOwner = await ownerClient.from("targets").insert({
      owner_id: other.id,
      type: "paper",
      identifier: `10.0000/rls-foreign-owner-${randomUUID()}`,
    });
    expect(foreignOwner.error?.code).toBe("42501");

    // journal_space_id, submission_id and another user's destination_id are all rejected (42501).
    const withSpace = await ownerClient.from("targets").insert({
      owner_id: owner.id,
      type: "paper",
      identifier: `10.0000/rls-space-${randomUUID()}`,
      journal_space_id: SEED_PANEL.journalSpaceId,
    });
    expect(withSpace.error?.code).toBe("42501");

    const withSubmission = await ownerClient.from("targets").insert({
      owner_id: owner.id,
      type: "paper",
      identifier: `10.0000/rls-sub-${randomUUID()}`,
      submission_id: `SUB-BAD-${randomUUID()}`,
    });
    expect(withSubmission.error?.code).toBe("42501");

    const withForeignDest = await ownerClient.from("targets").insert({
      owner_id: owner.id,
      type: "paper",
      identifier: `10.0000/rls-dest-${randomUUID()}`,
      destination_id: SEED_PANEL.editorDestinationId,
    });
    expect(withForeignDest.error?.code).toBe("42501");

    // authenticated cannot read channel_destinations (R8.8).
    const destRead = await ownerClient.from("channel_destinations").select("id, value");
    expect(destRead.error?.code).toBe("42501");

    // Updating or deleting another user's target or a journal-space target modifies zero rows.
    const updateForeign = await ownerClient
      .from("targets")
      .update({ link_frequency: "daily" })
      .eq("id", SEED_PANEL.otherPaperTargetId)
      .select("id");
    expect(updateForeign.error).toBeNull();
    expect(updateForeign.data).toEqual([]);

    const deleteForeign = await ownerClient
      .from("targets")
      .delete()
      .eq("id", SEED_PANEL.otherPaperTargetId)
      .select("id");
    expect(deleteForeign.error).toBeNull();
    expect(deleteForeign.data).toEqual([]);

    const updateSpaceTarget = await editorClient
      .from("targets")
      .update({ link_frequency: "daily" })
      .eq("id", SEED_PANEL.submissionTargetId)
      .select("id");
    expect(updateSpaceTarget.error).toBeNull();
    expect(updateSpaceTarget.data).toEqual([]);

    const deleteSpaceTarget = await editorClient
      .from("targets")
      .delete()
      .eq("id", SEED_PANEL.submissionTargetId)
      .select("id");
    expect(deleteSpaceTarget.error).toBeNull();
    expect(deleteSpaceTarget.data).toEqual([]);

    // Valid own target insert, frequency update and delete all succeed cleanly.
    const ownDoi = `10.0000/rls-own-crud-${randomUUID()}`;
    const created = await ownerClient
      .from("targets")
      .insert({
        owner_id: owner.id,
        type: "paper",
        identifier: ownDoi,
      })
      .select("id, link_frequency, code_frequency")
      .single();
    expect(created.error).toBeNull();
    expect(created.data).not.toBeNull();
    const createdId = String(created.data!.id);

    try {
      const updated = await ownerClient
        .from("targets")
        .update({ link_frequency: "daily", code_frequency: "weekly" })
        .eq("id", createdId)
        .select("link_frequency, code_frequency")
        .single();
      expect(updated.error).toBeNull();
      expect(updated.data).toEqual({ link_frequency: "daily", code_frequency: "weekly" });

      const removed = await ownerClient
        .from("targets")
        .delete()
        .eq("id", createdId)
        .select("id");
      expect(removed.error).toBeNull();
      expect(removed.data).toEqual([{ id: createdId }]);
    } finally {
      await admin.from("targets").delete().eq("id", createdId);
    }
  });
});

const SAFE_PG_IDENT = /^[a-z_][a-z0-9_]*$/;

/**
 * Execute a read/write statement inside a rolled-back transaction as a specific Postgres role.
 * On Postgres 16+ (including supabase/postgres where `postgres` is non-superuser), `SET LOCAL ROLE`
 * requires the `SET` membership option on the target role. Granting it with `INHERIT FALSE, SET TRUE`
 * via an explicit grantee identifier inside the rolled-back transaction leaves no catalog changes
 * behind and never uses `GRANT ... TO CURRENT_USER`. When a local Supabase stack created the role as
 * `supabase_admin` (so `postgres` lacks `ADMIN OPTION`), retries `SET LOCAL ROLE` through the local
 * `supabase_admin` connection while still executing the test statement strictly as `role`.
 */
function runAsRole(role: string, query: string, preamble = ""): PsqlResult {
  if (!SAFE_PG_IDENT.test(role)) {
    throw new Error(`Invalid Postgres role name: ${role}`);
  }
  const grantSetOption =
    "DO $$ DECLARE v_user name := current_user; " +
    `BEGIN IF NOT pg_has_role(v_user, '${role}', 'SET') THEN ` +
    `EXECUTE format('GRANT %I TO %I WITH INHERIT FALSE, SET TRUE', '${role}', v_user); ` +
    "END IF; END $$; ";
  const primary = runSql(
    `BEGIN; ${grantSetOption}${preamble}SET LOCAL ROLE ${role}; ${query} ROLLBACK;`,
  );
  if (primary.ok || !/permission denied to (?:grant|set) role/i.test(primary.stderr)) {
    return primary;
  }
  const adminUrl = localSupabaseAdminUrl(resolvedDbUrl());
  if (!adminUrl) {
    return primary;
  }
  return runSql(
    `BEGIN; ${preamble}SET LOCAL ROLE ${role}; ${query} ROLLBACK;`,
    adminUrl,
    "supabase_admin",
  );
}

test.describe("Covers web-panel R4, R8.8, R16.3: engine-role column grants, verifier isolation and Realtime", () => {
  test("necro_reporter selects only the granted columns on targets and journal_spaces and reads channel_destinations", () => {
    const allowedTargetCols = runSql(
      "SELECT string_agg(attname, ',' ORDER BY attname) " +
        "FROM pg_attribute " +
        "WHERE attrelid = 'public.targets'::regclass AND attnum > 0 AND NOT attisdropped " +
        "AND has_column_privilege('necro_reporter', 'public.targets', attname, 'SELECT')",
    );
    expect(allowedTargetCols.ok, allowedTargetCols.stderr).toBe(true);
    expect(allowedTargetCols.stdout).toBe("channel,destination_id,id,journal_space_id");

    const allowedSpaceCols = runSql(
      "SELECT string_agg(attname, ',' ORDER BY attname) " +
        "FROM pg_attribute " +
        "WHERE attrelid = 'public.journal_spaces'::regclass AND attnum > 0 AND NOT attisdropped " +
        "AND has_column_privilege('necro_reporter', 'public.journal_spaces', attname, 'SELECT')",
    );
    expect(allowedSpaceCols.ok, allowedSpaceCols.stderr).toBe(true);
    expect(allowedSpaceCols.stdout).toBe("channel,destination_id,id,name");

    const reporterTargetRead = runAsRole(
      "necro_reporter",
      `SELECT id, channel, destination_id, journal_space_id FROM public.targets WHERE id = '${SEED_PANEL.ownerPaperTargetId}';`,
    );
    expect(reporterTargetRead.ok, reporterTargetRead.stderr).toBe(true);
    expect(reporterTargetRead.stdout).toContain(SEED_PANEL.ownerPaperTargetId);
    expect(reporterTargetRead.stdout).toContain(SEED_PANEL.ownerDestinationId);

    const reporterForbiddenTargetCol = runAsRole(
      "necro_reporter",
      "SELECT owner_id FROM public.targets LIMIT 1;",
    );
    expect(reporterForbiddenTargetCol.ok).toBe(false);
    expect(reporterForbiddenTargetCol.stderr).toMatch(/permission denied for (table|relation)/i);

    const reporterSpaceRead = runAsRole(
      "necro_reporter",
      `SELECT id, name, channel, destination_id FROM public.journal_spaces WHERE id = '${SEED_PANEL.journalSpaceId}';`,
    );
    expect(reporterSpaceRead.ok, reporterSpaceRead.stderr).toBe(true);
    expect(reporterSpaceRead.stdout).toContain(SEED_PANEL.journalSpaceId);

    const reporterForbiddenSpaceCol = runAsRole(
      "necro_reporter",
      "SELECT intake_owner_id FROM public.journal_spaces LIMIT 1;",
    );
    expect(reporterForbiddenSpaceCol.ok).toBe(false);
    expect(reporterForbiddenSpaceCol.stderr).toMatch(/permission denied for (table|relation)/i);

    const reporterDestRead = runAsRole(
      "necro_reporter",
      `SELECT channel, value FROM public.channel_destinations WHERE id = '${SEED_PANEL.ownerDestinationId}';`,
    );
    expect(reporterDestRead.ok, reporterDestRead.stderr).toBe(true);
    expect(reporterDestRead.stdout).toContain("SyntheticToken1234");
  });

  test("necro_scheduler and necro_resolver grants, verifier_private isolation and Realtime publication hold", () => {
    const editor = seedUserOf("editor");

    // necro_scheduler sees only submission targets directly and can insert submission targets.
    const schedTargets = runAsRole(
      "necro_scheduler",
      "SELECT count(*) FILTER (WHERE journal_space_id IS NULL), count(*) FILTER (WHERE journal_space_id IS NOT NULL) " +
        "FROM public.targets;",
    );
    expect(schedTargets.ok, schedTargets.stderr).toBe(true);
    const [nonSubCount, subCount] = schedTargets.stdout.split("\n").pop()!.split("|").map(Number);
    expect(nonSubCount).toBe(0);
    expect(subCount).toBeGreaterThanOrEqual(1);

    const schedInsertSubmission = runAsRole(
      "necro_scheduler",
      "INSERT INTO public.targets (owner_id, type, identifier, journal_space_id, submission_id) " +
        `VALUES ('${editor.id}', 'paper', 'SUB-SMOKE-TEST', '${SEED_PANEL.journalSpaceId}', 'SUB-SMOKE-TEST') ` +
        "RETURNING confidential;",
    );
    expect(schedInsertSubmission.ok, schedInsertSubmission.stderr).toBe(true);
    expect(schedInsertSubmission.stdout).toContain("t");

    const schedInsertPublicDenied = runAsRole(
      "necro_scheduler",
      "INSERT INTO public.targets (owner_id, type, identifier) " +
        `VALUES ('${editor.id}', 'paper', '10.0000/sched-denied');`,
    );
    expect(schedInsertPublicDenied.ok).toBe(false);
    expect(schedInsertPublicDenied.stderr).toMatch(/row-level security policy/i);

    const schedSpaces = runAsRole(
      "necro_scheduler",
      `SELECT count(*) FROM public.journal_spaces WHERE id = '${SEED_PANEL.journalSpaceId}';`,
    );
    expect(schedSpaces.ok, schedSpaces.stderr).toBe(true);
    expect(schedSpaces.stdout.split("\n").pop()).toBe("1");

    // necro_resolver reads targets and subunit_approvals.
    const resolverRead = runAsRole(
      "necro_resolver",
      `SELECT (SELECT count(*) FROM public.targets WHERE id = '${SEED_PANEL.ownerSubunitTargetId}'), ` +
        `(SELECT count(*) FROM public.subunit_approvals WHERE target_id = '${SEED_PANEL.ownerSubunitTargetId}');`,
    );
    expect(resolverRead.ok, resolverRead.stderr).toBe(true);
    expect(resolverRead.stdout.split("\n").pop()).toBe("1|1");

    // Realtime publication includes public.run_stages (R13.2).
    const realtimeCheck = runSql(
      "SELECT count(*) FROM pg_catalog.pg_publication_tables " +
        "WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = 'run_stages'",
    );
    expect(realtimeCheck.ok, realtimeCheck.stderr).toBe(true);
    expect(realtimeCheck.stdout).toBe("1");

    // verifier_private.claims and claim_results have no privilege or policy for anon or authenticated (R4.5).
    const verifierIsolation = runSql(
      "SELECT (" +
        "SELECT count(*) FROM pg_policies " +
        "WHERE schemaname = 'verifier_private' AND tablename IN ('claims', 'claim_results') " +
        "AND roles && ARRAY['public', 'anon', 'authenticated']::name[]" +
        "), (" +
        "SELECT count(*) FROM unnest(ARRAY['anon', 'authenticated']) AS r " +
        "CROSS JOIN unnest(ARRAY['verifier_private.claims', 'verifier_private.claim_results']) AS t " +
        "WHERE to_regclass(t) IS NOT NULL AND has_table_privilege(r, t, 'SELECT')" +
        ")",
    );
    expect(verifierIsolation.ok, verifierIsolation.stderr).toBe(true);
    expect(verifierIsolation.stdout).toBe("0|0");

    // owns_channel_destination enforces destination ownership for targets_insert_authenticated without
    // exposing channel_destinations rows to authenticated (R4.11, R8.8).
    const owner = seedUserOf("owner");
    const destOwnership = runAsRole(
      "authenticated",
      `SELECT public.owns_channel_destination('${SEED_PANEL.ownerDestinationId}'), ` +
        `public.owns_channel_destination('${SEED_PANEL.editorDestinationId}');`,
      `SELECT set_config('request.jwt.claims', '{"sub":"${owner.id}","role":"authenticated"}', true); `,
    );
    expect(destOwnership.ok, destOwnership.stderr).toBe(true);
    expect(destOwnership.stdout.split("\n").pop()).toBe("t|f");
  });
});
