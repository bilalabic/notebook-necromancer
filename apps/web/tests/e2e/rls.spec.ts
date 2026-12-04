// Covers web-panel R4, R10, R16: full RLS, grants, public API, removal and confidentiality suite.
// Exercises two signed-in members (owner and other), a journal-space editor, an operator and anon
// against every panel table, cross-spec read policy, definer function and HTTP confidentiality boundary.
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";
import type { SupabaseClient } from "@supabase/supabase-js";

import { adminClient, anonClient, signInAs, signInBrowser } from "./helpers";
import { SEED_ENGINE, SEED_OWNER_ORCID, SEED_PANEL, seedUserOf } from "./seed";

const PANEL_TABLES: readonly {
  name: string;
  key: string;
  sampleInsert: Record<string, unknown>;
  sampleUpdate: Record<string, unknown>;
}[] = [
  {
    name: "users",
    key: "id",
    sampleInsert: { id: "00000000-0000-4000-8000-000000000991", sign_in_method: "email" },
    sampleUpdate: { is_operator: true },
  },
  {
    name: "targets",
    key: "id",
    sampleInsert: {
      owner_id: "00000000-0000-4000-8000-0000000000a1",
      type: "paper",
      identifier: "10.0000/rls-anon-target",
    },
    sampleUpdate: { link_frequency: "daily" },
  },
  {
    name: "journal_spaces",
    key: "id",
    sampleInsert: { name: "Synthetic Anon Space" },
    sampleUpdate: { name: "Tampered Space" },
  },
  {
    name: "journal_space_editors",
    key: "space_id",
    sampleInsert: {
      space_id: SEED_PANEL.journalSpaceId,
      user_id: "00000000-0000-4000-8000-0000000000a2",
    },
    sampleUpdate: { added_at: "2026-12-05T00:00:00Z" },
  },
  {
    name: "channel_destinations",
    key: "id",
    sampleInsert: {
      owner_id: "00000000-0000-4000-8000-0000000000a1",
      channel: "telegram",
      value: "123456789",
    },
    sampleUpdate: { value: "987654321" },
  },
  {
    name: "subunit_approvals",
    key: "target_id",
    sampleInsert: {
      target_id: SEED_PANEL.ownerPaperTargetId,
      decision: "approved",
      decided_by: "00000000-0000-4000-8000-0000000000a1",
    },
    sampleUpdate: { decision: "rejected" },
  },
  {
    name: "removal_requests",
    key: "id",
    sampleInsert: {
      paper_id: SEED_ENGINE.ownerPaperId,
      contact_email: "anon-attempt@example.test",
      ip_hash: "anon-attempt-hash",
    },
    sampleUpdate: { status: "accepted_operator" },
  },
];

const ENGINE_RELATIONS_BLOCKED_FOR_ANON = [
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

const PUBLIC_DEFINER_FUNCTIONS = [
  "is_public_paper",
  "public_board",
  "public_paper",
  "public_badge",
  "engine_status",
  "public_counters",
] as const;

const TRIGGER_FUNCTIONS = [
  "handle_new_auth_user",
  "guard_is_operator",
  "apply_subunit_decision",
] as const;

const FORBIDDEN_DUE_COLUMNS = [
  "next_due_at",
  "last_run_at",
  "last_completed_at",
  "due_at",
  "next_run_at",
  "link_next_due_at",
  "code_next_due_at",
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
      "Neither `psql` nor a running local `supabase_db_*` Docker container is available for PostgreSQL catalog checks.",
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

function lastNonEmptyLine(text: string): string {
  const lines = text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  return lines[lines.length - 1] ?? "";
}

async function callPaperRpc(
  client: SupabaseClient,
  fnName: "is_public_paper" | "public_paper" | "public_badge",
  paperId: string,
) {
  let result = await client.rpc(fnName, { p: paperId });
  if (result.error?.code === "PGRST202") {
    result = await client.rpc(fnName, { p_paper_id: paperId });
  }
  return result;
}

async function callRequestRemoval(
  client: SupabaseClient,
  params: {
    paperId: string;
    requester: string | null;
    contact: string | null;
    ipHash: string;
  },
) {
  let result = await client.rpc("request_removal", {
    p: params.paperId,
    requester: params.requester,
    contact: params.contact,
    ip_hash: params.ipHash,
  });
  if (result.error?.code === "PGRST202") {
    const retry = await client.rpc("request_removal", {
      p_paper_id: params.paperId,
      p_requester: params.requester,
      p_contact: params.contact,
      p_ip_hash: params.ipHash,
    });
    if (retry.error?.code !== "PGRST202") {
      result = retry;
    }
  }
  return result;
}

function isPermissionDeniedOrHiddenRpc(code: string | undefined): boolean {
  return code === "42501" || code === "PGRST202";
}

function asBoardPaperIds(data: unknown): string[] {
  if (!Array.isArray(data)) return [];
  return data
    .map((row) =>
      row && typeof row === "object" && "paper_id" in row
        ? String((row as { paper_id: unknown }).paper_id)
        : "",
    )
    .filter(Boolean);
}

test.describe("Covers web-panel R4, R10, R16: anon privileges and public definer surface", () => {
  test("anon gets permission denied (42501) on SELECT, INSERT, UPDATE and DELETE for every panel table (R4.3, R4.10)", async () => {
    const anon = anonClient();
    const dummyId = "00000000-0000-4000-8000-0000000000a1";

    for (const table of PANEL_TABLES) {
      const sel = await anon.from(table.name).select("*").limit(1);
      expect(sel.error?.code, `anon SELECT on public.${table.name}`).toBe("42501");
      expect(sel.data, `anon SELECT data on public.${table.name}`).toBeNull();

      const ins = await anon.from(table.name).insert(table.sampleInsert);
      expect(ins.error?.code, `anon INSERT on public.${table.name}`).toBe("42501");

      const upd = await anon.from(table.name).update(table.sampleUpdate).eq(table.key, dummyId);
      expect(upd.error?.code, `anon UPDATE on public.${table.name}`).toBe("42501");

      const del = await anon.from(table.name).delete().eq(table.key, dummyId);
      expect(del.error?.code, `anon DELETE on public.${table.name}`).toBe("42501");
    }
  });

  test("anon gets permission denied on engine tables, internal helpers and request_removal (R4.3, R4.10, R10.10, R16.3)", async () => {
    const anon = anonClient();

    for (const relation of ENGINE_RELATIONS_BLOCKED_FOR_ANON) {
      const res = await anon.from(relation).select("*").limit(1);
      expect(res.error?.code, `anon SELECT on public.${relation}`).toBe("42501");
      expect(res.data, `anon rows on public.${relation}`).toBeNull();
    }

    expect((await anon.rpc("is_operator")).error?.code).toBe("42501");
    expect((await anon.rpc("can_see_paper", { p: SEED_ENGINE.ownerPaperId })).error?.code).toBe(
      "42501",
    );
    expect(
      (await anon.rpc("is_space_editor", { p_space_id: SEED_PANEL.journalSpaceId })).error?.code,
    ).toBe("42501");
    expect(
      (await anon.rpc("can_access_target", { p_target_id: SEED_PANEL.ownerPaperTargetId })).error
        ?.code,
    ).toBe("42501");
    expect(
      (
        await anon.rpc("owns_channel_destination", {
          p_destination_id: SEED_PANEL.ownerDestinationId,
        })
      ).error?.code,
    ).toBe("42501");

    const anonRemoval = await callRequestRemoval(anon, {
      paperId: SEED_ENGINE.ownerPaperId,
      requester: null,
      contact: "anon-rpc@example.test",
      ipHash: `anon-rpc-${randomUUID()}`,
    });
    expect(anonRemoval.data).toBeNull();
    expect(isPermissionDeniedOrHiddenRpc(anonRemoval.error?.code)).toBe(true);

    for (const fn of TRIGGER_FUNCTIONS) {
      const trigRes = await anon.rpc(fn);
      expect(trigRes.error, `anon rpc(${fn})`).not.toBeNull();
    }
  });

  test("anon reads public papers only through the six public definer functions and never sees confidential rows (R10.1, R10.2, R10.11, R16.3, R16.4)", async () => {
    const anon = anonClient();

    const ownerPublic = await callPaperRpc(anon, "is_public_paper", SEED_ENGINE.ownerPaperId);
    expect(ownerPublic.error).toBeNull();
    expect(ownerPublic.data).toBe(true);

    const otherPublic = await callPaperRpc(anon, "is_public_paper", SEED_ENGINE.otherPaperId);
    expect(otherPublic.error).toBeNull();
    expect(otherPublic.data).toBe(true);

    const confidentialPublic = await callPaperRpc(
      anon,
      "is_public_paper",
      SEED_ENGINE.submissionPaperId,
    );
    expect(confidentialPublic.error).toBeNull();
    expect(confidentialPublic.data).toBe(false);

    const unknownPublic = await callPaperRpc(anon, "is_public_paper", randomUUID());
    expect(unknownPublic.error).toBeNull();
    expect(unknownPublic.data).toBe(false);

    const board = await anon.rpc("public_board");
    expect(board.error).toBeNull();
    const boardIds = asBoardPaperIds(board.data);
    expect(boardIds).toContain(SEED_ENGINE.ownerPaperId);
    expect(boardIds).toContain(SEED_ENGINE.otherPaperId);
    expect(boardIds).not.toContain(SEED_ENGINE.submissionPaperId);

    const pubPaper = await callPaperRpc(anon, "public_paper", SEED_ENGINE.ownerPaperId);
    expect(pubPaper.error).toBeNull();
    expect(pubPaper.data).not.toBeNull();

    const confPaper = await callPaperRpc(anon, "public_paper", SEED_ENGINE.submissionPaperId);
    expect(confPaper.error).toBeNull();
    expect(confPaper.data).toBeNull();

    const pubBadge = await callPaperRpc(anon, "public_badge", SEED_ENGINE.ownerPaperId);
    expect(pubBadge.error).toBeNull();
    expect(pubBadge.data).toMatchObject({
      badge_text: expect.stringMatching(/^Necromancer: /),
    });

    const confBadge = await callPaperRpc(anon, "public_badge", SEED_ENGINE.submissionPaperId);
    expect(confBadge.error).toBeNull();
    expect(confBadge.data).toBeNull();

    const engineStatus = await anon.rpc("engine_status");
    expect(engineStatus.error).toBeNull();
    expect(typeof (engineStatus.data as { paused?: unknown } | null)?.paused).toBe("boolean");

    const counters = await anon.rpc("public_counters");
    expect(counters.error).toBeNull();
    const counterObj = counters.data as Record<string, unknown> | null;
    expect(counterObj).not.toBeNull();
    expect(Number(counterObj?.public_papers)).toBeGreaterThanOrEqual(2);
    expect(Number(counterObj?.notebooks_rerun_week)).toBeGreaterThanOrEqual(0);
    expect(Number(counterObj?.tested_fixes)).toBeGreaterThanOrEqual(0);

    // Catalog-level execute privileges: the 6 public functions for anon + authenticated,
    // request_removal strictly for service_role only (R10.10).
    const quotedPublicFns = PUBLIC_DEFINER_FUNCTIONS.map((name) => `'${name}'`).join(", ");
    const publicFnPrivs = runSql(
      "SELECT count(*), " +
        "bool_and(has_function_privilege('anon', p.oid, 'EXECUTE')), " +
        "bool_and(has_function_privilege('authenticated', p.oid, 'EXECUTE')) " +
        "FROM pg_proc AS p " +
        "JOIN pg_namespace AS n ON n.oid = p.pronamespace " +
        `WHERE n.nspname = 'public' AND p.proname IN (${quotedPublicFns})`,
    );
    expect(publicFnPrivs.ok, publicFnPrivs.stderr).toBe(true);
    expect(lastNonEmptyLine(publicFnPrivs.stdout)).toBe("6|t|t");

    const removalFnPrivs = runSql(
      "SELECT count(*), " +
        "bool_or(has_function_privilege('anon', p.oid, 'EXECUTE')), " +
        "bool_or(has_function_privilege('authenticated', p.oid, 'EXECUTE')), " +
        "bool_and(has_function_privilege('service_role', p.oid, 'EXECUTE')) " +
        "FROM pg_proc AS p " +
        "JOIN pg_namespace AS n ON n.oid = p.pronamespace " +
        "WHERE n.nspname = 'public' AND p.proname = 'request_removal'",
    );
    expect(removalFnPrivs.ok, removalFnPrivs.stderr).toBe(true);
    expect(lastNonEmptyLine(removalFnPrivs.stdout)).toBe("1|f|f|t");
  });
});

test.describe("Covers web-panel R4, R8.8, R10.10: authenticated isolation, write restrictions and verifier boundary", () => {
  test("two users, an editor and an operator each read only the rows R4 and R16 allow", async () => {
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const editor = seedUserOf("editor");
    const operator = seedUserOf("operator");

    const { client: ownerClient } = await signInAs(owner);
    const { client: otherClient } = await signInAs(other);
    const { client: editorClient } = await signInAs(editor);
    const { client: operatorClient } = await signInAs(operator);

    // users: every role reads only their own row (R4.1, R4.9).
    for (const [label, client, expectedId] of [
      ["owner", ownerClient, owner.id],
      ["other", otherClient, other.id],
      ["editor", editorClient, editor.id],
      ["operator", operatorClient, operator.id],
    ] as const) {
      const res = await client.from("users").select("id");
      expect(res.error, `${label} users SELECT`).toBeNull();
      expect((res.data ?? []).map((r) => r.id), `${label} visible users`).toEqual([expectedId]);
    }

    // targets: isolated by owner or space editor; operator flag does not bypass target RLS (R4.2).
    const ownerTargets = ((await ownerClient.from("targets").select("id")).data ?? []).map(
      (r) => r.id,
    );
    expect(ownerTargets).toContain(SEED_PANEL.ownerPaperTargetId);
    expect(ownerTargets).toContain(SEED_PANEL.ownerSubunitTargetId);
    expect(ownerTargets).not.toContain(SEED_PANEL.otherPaperTargetId);
    expect(ownerTargets).not.toContain(SEED_PANEL.submissionTargetId);

    const otherTargets = ((await otherClient.from("targets").select("id")).data ?? []).map(
      (r) => r.id,
    );
    expect(otherTargets).toContain(SEED_PANEL.otherPaperTargetId);
    expect(otherTargets).not.toContain(SEED_PANEL.ownerPaperTargetId);
    expect(otherTargets).not.toContain(SEED_PANEL.ownerSubunitTargetId);
    expect(otherTargets).not.toContain(SEED_PANEL.submissionTargetId);

    const editorTargets = ((await editorClient.from("targets").select("id")).data ?? []).map(
      (r) => r.id,
    );
    expect(editorTargets).toContain(SEED_PANEL.submissionTargetId);
    expect(editorTargets).not.toContain(SEED_PANEL.ownerPaperTargetId);
    expect(editorTargets).not.toContain(SEED_PANEL.otherPaperTargetId);

    const operatorTargets = ((await operatorClient.from("targets").select("id")).data ?? []).map(
      (r) => r.id,
    );
    expect(operatorTargets).not.toContain(SEED_PANEL.ownerPaperTargetId);
    expect(operatorTargets).not.toContain(SEED_PANEL.otherPaperTargetId);
    expect(operatorTargets).not.toContain(SEED_PANEL.ownerSubunitTargetId);
    expect(operatorTargets).not.toContain(SEED_PANEL.submissionTargetId);

    // jobs: scoped to the user's own targets/requests and edited spaces only (R4.8).
    const ownerJobs = ((await ownerClient.from("jobs").select("id")).data ?? []).map((r) => r.id);
    expect(ownerJobs).toContain(SEED_ENGINE.ownerRunJobId);
    expect(ownerJobs).toContain(SEED_ENGINE.ownerInstSearchJobId);
    expect(ownerJobs).not.toContain(SEED_ENGINE.otherRunJobId);
    expect(ownerJobs).not.toContain(SEED_ENGINE.submissionRunJobId);

    const otherJobs = ((await otherClient.from("jobs").select("id")).data ?? []).map((r) => r.id);
    expect(otherJobs).toContain(SEED_ENGINE.otherRunJobId);
    expect(otherJobs).not.toContain(SEED_ENGINE.ownerRunJobId);
    expect(otherJobs).not.toContain(SEED_ENGINE.ownerInstSearchJobId);
    expect(otherJobs).not.toContain(SEED_ENGINE.submissionRunJobId);

    const editorJobs = ((await editorClient.from("jobs").select("id")).data ?? []).map((r) => r.id);
    expect(editorJobs).toContain(SEED_ENGINE.submissionRunJobId);
    expect(editorJobs).not.toContain(SEED_ENGINE.ownerRunJobId);
    expect(editorJobs).not.toContain(SEED_ENGINE.otherRunJobId);
    expect(editorJobs).not.toContain(SEED_ENGINE.ownerInstSearchJobId);

    const operatorJobs = ((await operatorClient.from("jobs").select("id")).data ?? []).map(
      (r) => r.id,
    );
    expect(operatorJobs).not.toContain(SEED_ENGINE.ownerRunJobId);
    expect(operatorJobs).not.toContain(SEED_ENGINE.otherRunJobId);
    expect(operatorJobs).not.toContain(SEED_ENGINE.ownerInstSearchJobId);
    expect(operatorJobs).not.toContain(SEED_ENGINE.submissionRunJobId);

    // target-scoped helper tables: institution_candidates, subunit_author_matches, subunit_approvals.
    expect(
      ((await ownerClient.from("institution_candidates").select("job_id")).data ?? []).map(
        (r) => r.job_id,
      ),
    ).toContain(SEED_ENGINE.ownerInstSearchJobId);
    for (const foreignClient of [otherClient, editorClient, operatorClient]) {
      expect(
        ((await foreignClient.from("institution_candidates").select("job_id")).data ?? []).map(
          (r) => r.job_id,
        ),
      ).not.toContain(SEED_ENGINE.ownerInstSearchJobId);
      expect(
        (
          await foreignClient
            .from("subunit_author_matches")
            .select("target_id")
            .eq("target_id", SEED_PANEL.ownerSubunitTargetId)
        ).data ?? [],
      ).toEqual([]);
      expect(
        (
          await foreignClient
            .from("subunit_approvals")
            .select("target_id")
            .eq("target_id", SEED_PANEL.ownerSubunitTargetId)
        ).data ?? [],
      ).toEqual([]);
    }

    // Public papers and their runs, stages, reports, badges, findings and specs are readable by signed-in users (R4.4).
    for (const client of [ownerClient, otherClient, editorClient, operatorClient]) {
      expect(
        (await client.from("papers").select("id").eq("id", SEED_ENGINE.ownerPaperId)).data,
      ).toHaveLength(1);
      expect(
        (await client.from("runs").select("id").eq("id", SEED_ENGINE.ownerRunId)).data,
      ).toHaveLength(1);
      expect(
        (await client.from("run_stages").select("id").eq("id", SEED_ENGINE.ownerStageId)).data,
      ).toHaveLength(1);
      expect(
        (await client.from("reports").select("id").eq("id", SEED_ENGINE.ownerReportId)).data,
      ).toHaveLength(1);
      expect(
        (await client.from("badges").select("paper_id").eq("paper_id", SEED_ENGINE.ownerPaperId))
          .data,
      ).toHaveLength(1);
      expect(
        (await client.from("findings").select("id").eq("id", SEED_ENGINE.otherFindingId)).data,
      ).toHaveLength(1);
      expect(
        (
          await client
            .from("resurrection_specs")
            .select("run_id")
            .eq("run_id", SEED_ENGINE.ownerRunId)
        ).data,
      ).toHaveLength(1);
      expect((await client.from("worker_heartbeats").select("worker_id")).data ?? []).toEqual([]);
    }
  });

  test("authenticated cannot write users.orcid/sign_in_method/is_operator, read channel_destinations or insert forbidden targets (R4.2, R4.6, R4.7, R4.9, R4.11, R8.8, R10.10)", async () => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const editor = seedUserOf("editor");
    const operator = seedUserOf("operator");

    const { client: ownerClient } = await signInAs(owner);
    const { client: otherClient } = await signInAs(other);
    const { client: editorClient } = await signInAs(editor);
    const { client: operatorClient } = await signInAs(operator);

    // users self-write and promotion attempts are rejected (R4.9, R10.10).
    for (const [user, client] of [
      [owner, ownerClient],
      [other, otherClient],
    ] as const) {
      expect(
        (await client.from("users").update({ is_operator: true }).eq("id", user.id)).error?.code,
      ).toBe("42501");
      expect(
        (await client.from("users").update({ orcid: "0000-0002-1825-0097" }).eq("id", user.id))
          .error?.code,
      ).toBe("42501");
      expect(
        (await client.from("users").update({ sign_in_method: "orcid" }).eq("id", user.id)).error
          ?.code,
      ).toBe("42501");
      expect(
        (await client.from("users").insert({ id: randomUUID(), sign_in_method: "orcid" })).error
          ?.code,
      ).toBe("42501");
      expect((await client.from("users").delete().eq("id", user.id)).error?.code).toBe("42501");
    }

    const ownerAfter = await admin
      .from("users")
      .select("is_operator, orcid, sign_in_method")
      .eq("id", owner.id)
      .single();
    expect(ownerAfter.error).toBeNull();
    expect(ownerAfter.data).toEqual({
      is_operator: false,
      orcid: SEED_OWNER_ORCID,
      sign_in_method: "email",
    });

    // channel_destinations is completely unreadable and unwritable by authenticated (R8.8).
    for (const [label, client] of [
      ["owner", ownerClient],
      ["other", otherClient],
      ["editor", editorClient],
      ["operator", operatorClient],
    ] as const) {
      expect(
        (await client.from("channel_destinations").select("id, value")).error?.code,
        `${label} channel_destinations SELECT`,
      ).toBe("42501");
      expect(
        (
          await client.from("channel_destinations").insert({
            owner_id: owner.id,
            channel: "telegram",
            value: "123456",
          })
        ).error?.code,
        `${label} channel_destinations INSERT`,
      ).toBe("42501");
      expect(
        (
          await client
            .from("channel_destinations")
            .update({ value: "000000" })
            .eq("id", SEED_PANEL.ownerDestinationId)
        ).error?.code,
        `${label} channel_destinations UPDATE`,
      ).toBe("42501");
      expect(
        (
          await client
            .from("channel_destinations")
            .delete()
            .eq("id", SEED_PANEL.ownerDestinationId)
        ).error?.code,
        `${label} channel_destinations DELETE`,
      ).toBe("42501");
    }

    // targets schema has no due-time or last-run columns (R4.7).
    const targetSample = await admin
      .from("targets")
      .select("*")
      .eq("id", SEED_PANEL.ownerPaperTargetId)
      .single();
    expect(targetSample.error).toBeNull();
    const targetColumns = Object.keys(targetSample.data as Record<string, unknown>);
    for (const col of targetColumns) {
      expect(col).not.toMatch(/due|last_run|next_run|last_completed/i);
    }
    for (const forbidden of FORBIDDEN_DUE_COLUMNS) {
      expect(targetColumns).not.toContain(forbidden);
    }

    // Forbidden targets inserts are all rejected with 42501 (R4.11).
    const forbiddenTargetInserts: Record<string, unknown>[] = [
      {
        owner_id: other.id,
        type: "paper",
        identifier: `10.0000/rls-foreign-owner-${randomUUID()}`,
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/rls-with-space-${randomUUID()}`,
        journal_space_id: SEED_PANEL.journalSpaceId,
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/rls-with-sub-${randomUUID()}`,
        submission_id: `SUB-FORBIDDEN-${randomUUID()}`,
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/rls-foreign-dest-${randomUUID()}`,
        destination_id: SEED_PANEL.editorDestinationId,
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/rls-channel-col-${randomUUID()}`,
        channel: "slack",
      },
      {
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/rls-active-col-${randomUUID()}`,
        active: false,
      },
    ];
    for (const row of forbiddenTargetInserts) {
      const res = await ownerClient.from("targets").insert(row);
      expect(res.error?.code, `forbidden target insert ${JSON.stringify(row)}`).toBe("42501");
    }

    // Foreign and journal-space target updates/deletes modify zero rows (R4.2).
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

    // Ungranted target column updates fail with 42501.
    for (const patch of [
      { owner_id: other.id },
      { active: false },
      { channel: "discord" },
      { destination_id: SEED_PANEL.editorDestinationId },
      { journal_space_id: SEED_PANEL.journalSpaceId },
      { identifier: "10.0000/rls-tampered" },
    ]) {
      const res = await ownerClient
        .from("targets")
        .update(patch)
        .eq("id", SEED_PANEL.ownerPaperTargetId);
      expect(res.error?.code, `forbidden target update ${JSON.stringify(patch)}`).toBe("42501");
    }

    // Valid own target insert omits `active` -> defaults to true (R4.6); frequency update and delete succeed.
    const ownTarget = await ownerClient
      .from("targets")
      .insert({
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/rls-suite-crud-${randomUUID()}`,
      })
      .select("id, active, link_frequency, code_frequency, confidential")
      .single();
    expect(ownTarget.error).toBeNull();
    expect(ownTarget.data).toMatchObject({
      active: true,
      link_frequency: "weekly",
      code_frequency: "monthly",
      confidential: false,
    });
    const createdId = String(ownTarget.data!.id);
    try {
      const updated = await ownerClient
        .from("targets")
        .update({ link_frequency: "daily", code_frequency: "quarterly" })
        .eq("id", createdId)
        .select("link_frequency, code_frequency")
        .single();
      expect(updated.error).toBeNull();
      expect(updated.data).toEqual({ link_frequency: "daily", code_frequency: "quarterly" });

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

    // subunit_approvals forbids foreign target inserts, forged decided_by, UPDATE and DELETE.
    const foreignApproval = await otherClient.from("subunit_approvals").insert({
      target_id: SEED_PANEL.ownerPaperTargetId,
      decision: "approved",
      decided_by: other.id,
    });
    expect(foreignApproval.error?.code).toBe("42501");

    const forgedDecider = await ownerClient.from("subunit_approvals").insert({
      target_id: SEED_PANEL.ownerPaperTargetId,
      decision: "approved",
      decided_by: other.id,
    });
    expect(forgedDecider.error?.code).toBe("42501");

    expect(
      (
        await ownerClient
          .from("subunit_approvals")
          .update({ decision: "rejected" })
          .eq("target_id", SEED_PANEL.ownerSubunitTargetId)
      ).error?.code,
    ).toBe("42501");
    expect(
      (
        await ownerClient
          .from("subunit_approvals")
          .delete()
          .eq("target_id", SEED_PANEL.ownerSubunitTargetId)
      ).error?.code,
    ).toBe("42501");
  });

  test("verifier_private.claims and claim_results are unreachable for anon and authenticated (R4.5)", async () => {
    const anon = anonClient();
    const { client: ownerClient } = await signInAs(seedUserOf("owner"));

    // PostgREST does not expose verifier_private or any public.claims / public.claim_results.
    for (const [label, client] of [
      ["anon", anon],
      ["authenticated", ownerClient],
    ] as const) {
      for (const table of ["claims", "claim_results"] as const) {
        const privateRes = await client.schema("verifier_private").from(table).select("*").limit(1);
        expect(privateRes.error, `${label} verifier_private.${table}`).not.toBeNull();
        expect(privateRes.data, `${label} verifier_private.${table} rows`).toBeNull();

        const publicRes = await client.from(table).select("*").limit(1);
        expect(publicRes.error, `${label} public.${table}`).not.toBeNull();
        expect(publicRes.data, `${label} public.${table} rows`).toBeNull();
      }
    }

    // PostgreSQL catalog + direct SET LOCAL ROLE probes confirm zero policies and zero privileges.
    const catalogCheck = runSql(
      "SELECT (" +
        "SELECT count(*) FROM pg_policies " +
        "WHERE schemaname = 'verifier_private' AND tablename IN ('claims', 'claim_results') " +
        "AND roles && ARRAY['public', 'anon', 'authenticated']::name[]" +
        "), (" +
        "SELECT count(*) FROM unnest(ARRAY['anon', 'authenticated']) AS r " +
        "WHERE has_schema_privilege(r, 'verifier_private', 'USAGE')" +
        "), (" +
        "SELECT count(*) FROM unnest(ARRAY['anon', 'authenticated']) AS r " +
        "CROSS JOIN unnest(ARRAY['verifier_private.claims', 'verifier_private.claim_results']) AS t " +
        "CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE']) AS priv " +
        "WHERE to_regclass(t) IS NOT NULL AND has_table_privilege(r, t, priv)" +
        ")",
    );
    expect(catalogCheck.ok, catalogCheck.stderr).toBe(true);
    expect(lastNonEmptyLine(catalogCheck.stdout)).toBe("0|0|0");

    for (const role of ["anon", "authenticated"] as const) {
      for (const table of ["verifier_private.claims", "verifier_private.claim_results"] as const) {
        const directRead = runSql(
          `BEGIN; SET LOCAL ROLE ${role}; SELECT * FROM ${table} LIMIT 1; ROLLBACK;`,
        );
        expect(directRead.ok, `${role} direct SELECT ${table}`).toBe(false);
        expect(directRead.stderr, `${role} direct SELECT ${table} stderr`).toMatch(
          /permission denied/i,
        );
      }
    }
  });
});

test.describe("Covers web-panel R10, R10.4, R10.6, R10.7, R10.10: removal_requests RLS and request_removal", () => {
  test("authenticated roles cannot call request_removal or directly insert/delete removal_requests (R10.10)", async () => {
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const editor = seedUserOf("editor");
    const operator = seedUserOf("operator");

    const { client: ownerClient } = await signInAs(owner);
    const { client: otherClient } = await signInAs(other);
    const { client: editorClient } = await signInAs(editor);
    const { client: operatorClient } = await signInAs(operator);

    for (const [label, user, client] of [
      ["owner", owner, ownerClient],
      ["other", other, otherClient],
      ["editor", editor, editorClient],
      ["operator", operator, operatorClient],
    ] as const) {
      const rpcRes = await callRequestRemoval(client, {
        paperId: SEED_ENGINE.ownerPaperId,
        requester: user.id,
        contact: `${label}@example.test`,
        ipHash: `auth-rpc-${label}-${randomUUID()}`,
      });
      expect(rpcRes.data, `${label} request_removal data`).toBeNull();
      expect(
        isPermissionDeniedOrHiddenRpc(rpcRes.error?.code),
        `${label} request_removal error=${rpcRes.error?.code}`,
      ).toBe(true);

      const directInsert = await client.from("removal_requests").insert({
        paper_id: SEED_ENGINE.ownerPaperId,
        requester_user_id: user.id,
        contact_email: `${label}@example.test`,
        ip_hash: `direct-ins-${label}-${randomUUID()}`,
      });
      expect(directInsert.error?.code, `${label} removal_requests direct INSERT`).toBe("42501");

      const directDelete = await client
        .from("removal_requests")
        .delete()
        .eq("paper_id", SEED_ENGINE.ownerPaperId);
      expect(directDelete.error?.code, `${label} removal_requests direct DELETE`).toBe("42501");
    }

    // Direct PostgreSQL EXECUTE attempt as authenticated must fail with permission denied.
    const directExec = runSql(
      "BEGIN; " +
        `SELECT set_config('request.jwt.claims', '{"sub":"${owner.id}","role":"authenticated"}', true); ` +
        "SET LOCAL ROLE authenticated; " +
        `SELECT public.request_removal('${SEED_ENGINE.ownerPaperId}'::uuid, '${owner.id}'::uuid, 'x@example.test', 'hash'); ` +
        "ROLLBACK;",
    );
    expect(directExec.ok).toBe(false);
    expect(directExec.stderr).toMatch(/permission denied/i);
  });

  test("removal_requests enforces requester/operator SELECT, operator-only UPDATE, transition trigger and hiding (R10.4-R10.7)", async () => {
    const admin = adminClient();
    const anon = anonClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const operator = seedUserOf("operator");

    const { client: ownerClient } = await signInAs(owner);
    const { client: otherClient } = await signInAs(other);
    const { client: operatorClient } = await signInAs(operator);

    const authorPaperId = randomUUID();
    const acceptPaperId = randomUUID();
    const rejectPaperId = randomUUID();
    const createdPaperIds = [authorPaperId, acceptPaperId, rejectPaperId];

    try {
      const papersInsert = await admin.from("papers").insert([
        {
          id: authorPaperId,
          doi: `10.0000/rls-rem-author-${authorPaperId.slice(0, 8)}`,
          title: "Synthetic RLS Author Removal Paper",
          publication_date: "2026-01-10",
          publication_date_precision: "day",
          publication_date_source: "journal",
          confidential: false,
        },
        {
          id: acceptPaperId,
          doi: `10.0000/rls-rem-accept-${acceptPaperId.slice(0, 8)}`,
          title: "Synthetic RLS Operator Accept Paper",
          publication_date: "2026-01-11",
          publication_date_precision: "day",
          publication_date_source: "journal",
          confidential: false,
        },
        {
          id: rejectPaperId,
          doi: `10.0000/rls-rem-reject-${rejectPaperId.slice(0, 8)}`,
          title: "Synthetic RLS Operator Reject Paper",
          publication_date: "2026-01-12",
          publication_date_precision: "day",
          publication_date_source: "journal",
          confidential: false,
        },
      ]);
      expect(papersInsert.error).toBeNull();

      const authorshipInsert = await admin.from("authorships").insert({
        paper_id: authorPaperId,
        position: 1,
        author_name: "Synthetic Verified Owner Author",
        orcid: SEED_OWNER_ORCID,
      });
      expect(authorshipInsert.error).toBeNull();

      for (const pid of createdPaperIds) {
        const pub = await callPaperRpc(anon, "is_public_paper", pid);
        expect(pub.error).toBeNull();
        expect(pub.data).toBe(true);
      }

      // 1. Verified-ORCID author removal hides paper immediately (R10.4).
      const authorOutcome = await callRequestRemoval(admin, {
        paperId: authorPaperId,
        requester: owner.id,
        contact: null,
        ipHash: `rls-author-${randomUUID()}`,
      });
      expect(authorOutcome.error).toBeNull();
      expect(authorOutcome.data).toBe("accepted_author");

      expect((await callPaperRpc(anon, "is_public_paper", authorPaperId)).data).toBe(false);
      expect((await callPaperRpc(anon, "public_paper", authorPaperId)).data).toBeNull();
      expect((await callPaperRpc(anon, "public_badge", authorPaperId)).data).toBeNull();
      expect(asBoardPaperIds((await anon.rpc("public_board")).data)).not.toContain(authorPaperId);
      expect(
        (await otherClient.from("papers").select("id").eq("id", authorPaperId)).data ?? [],
      ).toEqual([]);

      // 2. Non-author requests stay pending and papers stay public until operator decides (R10.5).
      const ownerPendingOutcome = await callRequestRemoval(admin, {
        paperId: acceptPaperId,
        requester: owner.id,
        contact: "owner-pending@example.test",
        ipHash: `rls-accept-${randomUUID()}`,
      });
      expect(ownerPendingOutcome.error).toBeNull();
      expect(ownerPendingOutcome.data).toBe("pending");

      const unsignedPendingOutcome = await callRequestRemoval(admin, {
        paperId: rejectPaperId,
        requester: null,
        contact: "unsigned-pending@example.test",
        ipHash: `rls-reject-${randomUUID()}`,
      });
      expect(unsignedPendingOutcome.error).toBeNull();
      expect(unsignedPendingOutcome.data).toBe("pending");

      const seededReqs = await admin
        .from("removal_requests")
        .select("id, paper_id, status")
        .in("paper_id", [acceptPaperId, rejectPaperId]);
      expect(seededReqs.error).toBeNull();
      const acceptReqId = String(
        (seededReqs.data ?? []).find((r) => r.paper_id === acceptPaperId)?.id ?? "",
      );
      const rejectReqId = String(
        (seededReqs.data ?? []).find((r) => r.paper_id === rejectPaperId)?.id ?? "",
      );
      expect(acceptReqId).not.toBe("");
      expect(rejectReqId).not.toBe("");

      expect((await callPaperRpc(anon, "is_public_paper", acceptPaperId)).data).toBe(true);
      expect((await callPaperRpc(anon, "is_public_paper", rejectPaperId)).data).toBe(true);

      // SELECT scoping: requester sees own row only; unrelated user sees neither; operator sees all.
      const ownerVisibleReqs = (
        (
          await ownerClient
            .from("removal_requests")
            .select("id")
            .in("id", [acceptReqId, rejectReqId])
        ).data ?? []
      ).map((r) => r.id);
      expect(ownerVisibleReqs).toEqual([acceptReqId]);

      const otherVisibleReqs = (
        await otherClient.from("removal_requests").select("id").in("id", [acceptReqId, rejectReqId])
      ).data;
      expect(otherVisibleReqs ?? []).toEqual([]);

      const operatorVisibleReqs = (
        (
          await operatorClient
            .from("removal_requests")
            .select("id")
            .in("id", [acceptReqId, rejectReqId])
        ).data ?? []
      ).map((r) => r.id);
      expect(operatorVisibleReqs.sort()).toEqual([acceptReqId, rejectReqId].sort());

      // Non-operator UPDATE attempts (even by the requester!) modify zero rows or return 42501 (R10.7).
      for (const [label, user, client] of [
        ["owner-requester", owner, ownerClient],
        ["other-user", other, otherClient],
      ] as const) {
        const attempt = await client
          .from("removal_requests")
          .update({
            status: "accepted_operator",
            decided_at: new Date().toISOString(),
            decided_by: user.id,
          })
          .eq("id", acceptReqId)
          .select("id");
        if (attempt.error) {
          expect(attempt.error.code, `${label} removal_requests UPDATE`).toBe("42501");
        } else {
          expect(attempt.data, `${label} removal_requests UPDATE rows`).toEqual([]);
        }
      }

      // Column-level UPDATE restriction: contact_email / ip_hash / paper_id are never updatable.
      const opBadCol = await operatorClient
        .from("removal_requests")
        .update({ contact_email: "tampered@example.test" })
        .eq("id", acceptReqId);
      expect(opBadCol.error?.code).toBe("42501");

      // Invalid operator transition (pending -> accepted_author) is rejected by the transition trigger.
      const invalidTransition = await operatorClient
        .from("removal_requests")
        .update({
          status: "accepted_author",
          decided_at: new Date().toISOString(),
          decided_by: operator.id,
        })
        .eq("id", acceptReqId);
      expect(invalidTransition.error).not.toBeNull();

      // 3. Operator accept sets accepted_operator and immediately hides the paper (R10.6).
      const acceptRes = await operatorClient
        .from("removal_requests")
        .update({
          status: "accepted_operator",
          decided_at: new Date().toISOString(),
          decided_by: operator.id,
        })
        .eq("id", acceptReqId)
        .select("id, status")
        .single();
      expect(acceptRes.error).toBeNull();
      expect(acceptRes.data).toEqual({ id: acceptReqId, status: "accepted_operator" });

      expect((await callPaperRpc(anon, "is_public_paper", acceptPaperId)).data).toBe(false);
      expect((await callPaperRpc(anon, "public_paper", acceptPaperId)).data).toBeNull();
      expect((await callPaperRpc(anon, "public_badge", acceptPaperId)).data).toBeNull();
      expect(asBoardPaperIds((await anon.rpc("public_board")).data)).not.toContain(acceptPaperId);
      expect(
        (await otherClient.from("papers").select("id").eq("id", acceptPaperId)).data ?? [],
      ).toEqual([]);

      // Re-deciding a non-pending request is refused by the transition trigger/RLS.
      const redecideRes = await operatorClient
        .from("removal_requests")
        .update({
          status: "rejected",
          decided_at: new Date().toISOString(),
          decided_by: operator.id,
        })
        .eq("id", acceptReqId)
        .select("id, status");
      if (!redecideRes.error) {
        expect(redecideRes.data).toEqual([]);
      }
      const acceptVerify = await admin
        .from("removal_requests")
        .select("status")
        .eq("id", acceptReqId)
        .single();
      expect(acceptVerify.data?.status).toBe("accepted_operator");

      // 4. Operator reject sets rejected and keeps the paper public (R10.6).
      const rejectRes = await operatorClient
        .from("removal_requests")
        .update({
          status: "rejected",
          decided_at: new Date().toISOString(),
          decided_by: operator.id,
        })
        .eq("id", rejectReqId)
        .select("id, status")
        .single();
      expect(rejectRes.error).toBeNull();
      expect(rejectRes.data).toEqual({ id: rejectReqId, status: "rejected" });
      expect((await callPaperRpc(anon, "is_public_paper", rejectPaperId)).data).toBe(true);
    } finally {
      await admin.from("removal_requests").delete().in("paper_id", createdPaperIds);
      await admin.from("authorships").delete().in("paper_id", createdPaperIds);
      await admin.from("papers").delete().in("id", createdPaperIds);
    }
  });
});

test.describe("Covers web-panel R16, R16.2, R16.3, R16.4, R16.7: confidential journal space isolation", () => {
  test("two journal spaces are isolated from each other and non-editors, and editors cannot self-add (R16.3, R16.4, R16.7)", async () => {
    const admin = adminClient();
    const anon = anonClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const editor = seedUserOf("editor");
    const operator = seedUserOf("operator");

    const { client: ownerClient } = await signInAs(owner);
    const { client: otherClient } = await signInAs(other);
    const { client: editorClient } = await signInAs(editor);
    const { client: operatorClient } = await signInAs(operator);

    const suffix = randomUUID().slice(0, 8);
    const secondSpaceId = randomUUID();
    const secondTargetId = randomUUID();
    const secondPaperId = randomUUID();
    const secondArtifactId = randomUUID();
    const secondJobId = randomUUID();
    const secondRunId = randomUUID();
    const secondStageId = randomUUID();
    const secondReportId = randomUUID();
    const secondFindingId = randomUUID();
    const secondSubId = `SUB-RLS-B-${suffix}`;

    try {
      expect(
        (
          await admin.from("journal_spaces").insert({
            id: secondSpaceId,
            name: `Synthetic Isolated Space ${suffix}`,
            intake_owner_id: other.id,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("journal_space_editors").insert({
            space_id: secondSpaceId,
            user_id: other.id,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("targets").insert({
            id: secondTargetId,
            owner_id: other.id,
            type: "paper",
            identifier: secondSubId,
            journal_space_id: secondSpaceId,
            submission_id: secondSubId,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("papers").insert({
            id: secondPaperId,
            submission_id: secondSubId,
            title: `Synthetic Confidential Manuscript B ${suffix}`,
            confidential: true,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("artifacts").insert({
            id: secondArtifactId,
            paper_id: secondPaperId,
            kind: "notebook",
            source: "code",
            url: `https://example.test/submissions/${secondSubId}/analysis.ipynb`,
            normalized_url: `https://example.test/submissions/${secondSubId}/analysis.ipynb`,
            repo_path: "analysis.ipynb",
            discovery_step: "submission_bundle",
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("authorships").insert({
            paper_id: secondPaperId,
            position: 1,
            author_name: "Synthetic Confidential Author B",
            orcid: null,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("target_papers").insert({
            target_id: secondTargetId,
            paper_id: secondPaperId,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("jobs").insert({
            id: secondJobId,
            kind: "code_pulse",
            phase: "reported",
            status: "done",
            target_id: secondTargetId,
            paper_id: secondPaperId,
            run_id: secondRunId,
            journal_space_id: secondSpaceId,
            request_source: "submission",
            requested_level: 2,
            confidential: true,
            requesting_account: other.id,
            priority: 20,
            first_claimed_at: "2026-11-01T10:30:00Z",
            created_at: "2026-11-01T10:29:00Z",
            updated_at: "2026-11-01T10:35:00Z",
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("runs").insert({
            id: secondRunId,
            paper_id: secondPaperId,
            job_id: secondJobId,
            target_id: secondTargetId,
            journal_space_id: secondSpaceId,
            run_type: "code_pulse",
            requested_level: 2,
            achieved_level: 2,
            stage: "reported",
            confidential: true,
            outcome: "working",
            closed_reason: "reported",
            created_at: "2026-11-01T10:30:00Z",
            closed_at: "2026-11-01T10:35:00Z",
            elapsed_s: 40,
            cost_usd: 0.03,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("run_stages").insert({
            id: secondStageId,
            run_id: secondRunId,
            stage: "running",
            started_at: "2026-11-01T10:31:00Z",
            ended_at: "2026-11-01T10:32:00Z",
            duration_s: 60,
            outcome: "ok",
            log_store: null,
            log_key: null,
            cost_usd: 0.01,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("reports").insert({
            id: secondReportId,
            run_id: secondRunId,
            paper_id: secondPaperId,
            run_type: "code_pulse",
            schema_version: 1,
            report: {
              schema_version: 1,
              overall_status: "working",
              public_label: null,
              findings: [],
            },
            overall_status: "working",
            public_label: null,
            achieved_level: 2,
            confidential: true,
            checked_at: "2026-11-01T10:35:00Z",
            pdf_state: "done",
            pdf_key: `reports/${secondRunId}/report.pdf`,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("findings").insert({
            id: secondFindingId,
            run_id: secondRunId,
            stage: "link_check",
            what_broke: "Synthetic Space B finding",
            why: "Synthetic fixture",
            class: "plumbing",
            priority: "low",
            finding_key: `rls-space-b-${suffix}`,
          })
        ).error,
      ).toBeNull();

      expect(
        (
          await admin.from("resurrection_specs").insert({
            run_id: secondRunId,
            requirements_key: `resurrection/${secondRunId}/requirements.md`,
            design_key: `resurrection/${secondRunId}/design.md`,
            tasks_key: `resurrection/${secondRunId}/tasks.md`,
          })
        ).error,
      ).toBeNull();

      // Editor of Space A sees Space A rows and ZERO Space B rows.
      const editorSpaceIds = (
        (await editorClient.from("journal_spaces").select("id")).data ?? []
      ).map((r) => r.id);
      expect(editorSpaceIds).toContain(SEED_PANEL.journalSpaceId);
      expect(editorSpaceIds).not.toContain(secondSpaceId);
      expect(
        (await editorClient.from("targets").select("id").eq("id", secondTargetId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("papers").select("id").eq("id", secondPaperId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("artifacts").select("id").eq("id", secondArtifactId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("jobs").select("id").eq("id", secondJobId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("runs").select("id").eq("id", secondRunId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("run_stages").select("id").eq("id", secondStageId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("reports").select("id").eq("id", secondReportId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("findings").select("id").eq("id", secondFindingId)).data ?? [],
      ).toEqual([]);
      expect(
        (await editorClient.from("resurrection_specs").select("run_id").eq("run_id", secondRunId))
          .data ?? [],
      ).toEqual([]);

      // Editor of Space B (other) sees Space B rows and ZERO Space A rows.
      const otherSpaceIds = (
        (await otherClient.from("journal_spaces").select("id")).data ?? []
      ).map((r) => r.id);
      expect(otherSpaceIds).toContain(secondSpaceId);
      expect(otherSpaceIds).not.toContain(SEED_PANEL.journalSpaceId);
      expect(
        (await otherClient.from("papers").select("id").eq("id", secondPaperId)).data,
      ).toHaveLength(1);
      expect(
        (await otherClient.from("reports").select("id").eq("id", secondReportId)).data,
      ).toHaveLength(1);
      expect(
        (await otherClient.from("targets").select("id").eq("id", SEED_PANEL.submissionTargetId))
          .data ?? [],
      ).toEqual([]);
      expect(
        (await otherClient.from("papers").select("id").eq("id", SEED_ENGINE.submissionPaperId))
          .data ?? [],
      ).toEqual([]);
      expect(
        (await otherClient.from("reports").select("id").eq("id", SEED_ENGINE.submissionReportId))
          .data ?? [],
      ).toEqual([]);

      // Owner and operator see ZERO rows from either confidential space.
      for (const nonEditor of [ownerClient, operatorClient]) {
        expect(
          (
            await nonEditor
              .from("journal_spaces")
              .select("id")
              .in("id", [SEED_PANEL.journalSpaceId, secondSpaceId])
          ).data ?? [],
        ).toEqual([]);
        expect(
          (
            await nonEditor
              .from("journal_space_editors")
              .select("space_id")
              .in("space_id", [SEED_PANEL.journalSpaceId, secondSpaceId])
          ).data ?? [],
        ).toEqual([]);
        expect(
          (
            await nonEditor
              .from("papers")
              .select("id")
              .in("id", [SEED_ENGINE.submissionPaperId, secondPaperId])
          ).data ?? [],
        ).toEqual([]);
        expect(
          (
            await nonEditor
              .from("runs")
              .select("id")
              .in("id", [SEED_ENGINE.submissionRunId, secondRunId])
          ).data ?? [],
        ).toEqual([]);
        expect(
          (
            await nonEditor
              .from("reports")
              .select("id")
              .in("id", [SEED_ENGINE.submissionReportId, secondReportId])
          ).data ?? [],
        ).toEqual([]);
        expect(
          (
            await nonEditor
              .from("findings")
              .select("id")
              .in("id", [SEED_ENGINE.submissionFindingId, secondFindingId])
          ).data ?? [],
        ).toEqual([]);
        expect(
          (
            await nonEditor
              .from("resurrection_specs")
              .select("run_id")
              .in("run_id", [SEED_ENGINE.submissionRunId, secondRunId])
          ).data ?? [],
        ).toEqual([]);
      }

      // Public API hides Space B confidential paper as well (R16.3, R16.4).
      expect((await callPaperRpc(anon, "is_public_paper", secondPaperId)).data).toBe(false);
      expect((await callPaperRpc(anon, "public_paper", secondPaperId)).data).toBeNull();
      expect((await callPaperRpc(anon, "public_badge", secondPaperId)).data).toBeNull();
      expect(asBoardPaperIds((await anon.rpc("public_board")).data)).not.toContain(secondPaperId);

      // No authenticated role (including space editors and operators) can write journal_spaces or add editors (R16.7).
      for (const [label, client] of [
        ["owner", ownerClient],
        ["other", otherClient],
        ["editor", editorClient],
        ["operator", operatorClient],
      ] as const) {
        expect(
          (
            await client.from("journal_space_editors").insert({
              space_id: SEED_PANEL.journalSpaceId,
              user_id: owner.id,
            })
          ).error?.code,
          `${label} journal_space_editors INSERT`,
        ).toBe("42501");
        expect(
          (
            await client
              .from("journal_space_editors")
              .delete()
              .eq("space_id", SEED_PANEL.journalSpaceId)
          ).error?.code,
          `${label} journal_space_editors DELETE`,
        ).toBe("42501");
        expect(
          (await client.from("journal_spaces").insert({ name: "Unauthorized Space" })).error?.code,
          `${label} journal_spaces INSERT`,
        ).toBe("42501");
        expect(
          (
            await client
              .from("journal_spaces")
              .update({ name: "Renamed Space" })
              .eq("id", SEED_PANEL.journalSpaceId)
          ).error?.code,
          `${label} journal_spaces UPDATE`,
        ).toBe("42501");
        expect(
          (await client.from("journal_spaces").delete().eq("id", SEED_PANEL.journalSpaceId)).error
            ?.code,
          `${label} journal_spaces DELETE`,
        ).toBe("42501");
      }
    } finally {
      await admin.from("resurrection_specs").delete().eq("run_id", secondRunId);
      await admin.from("findings").delete().eq("id", secondFindingId);
      await admin.from("reports").delete().eq("id", secondReportId);
      await admin.from("run_stages").delete().eq("id", secondStageId);
      await admin.from("runs").delete().eq("id", secondRunId);
      await admin.from("jobs").delete().eq("id", secondJobId);
      await admin.from("target_papers").delete().eq("target_id", secondTargetId);
      await admin.from("authorships").delete().eq("paper_id", secondPaperId);
      await admin.from("artifacts").delete().eq("id", secondArtifactId);
      await admin.from("papers").delete().eq("id", secondPaperId);
      await admin.from("targets").delete().eq("id", secondTargetId);
      await admin.from("journal_space_editors").delete().eq("space_id", secondSpaceId);
      await admin.from("journal_spaces").delete().eq("id", secondSpaceId);
    }
  });

  test("HTTP endpoints return 404/403 for confidential resources requested by anon or non-editors and 200 for the editor (R16.2, R16.4)", async ({
    browser,
    request,
  }) => {
    // Signed-out (anon) requests to confidential resources fail closed.
    for (const path of [
      `/p/${SEED_ENGINE.submissionPaperId}`,
      `/badge/${SEED_ENGINE.submissionPaperId}`,
      `/spaces/${SEED_PANEL.journalSpaceId}`,
      `/reports/${SEED_ENGINE.submissionReportId}`,
      `/reports/${SEED_ENGINE.submissionReportId}/spec`,
      `/runs/${SEED_ENGINE.submissionRunId}`,
    ]) {
      const res = await request.get(path, { maxRedirects: 0 });
      expect(res.status(), `anon GET ${path}`).toBe(404);
    }
    const anonPdf = await request.get(`/reports/${SEED_ENGINE.submissionReportId}/pdf`, {
      maxRedirects: 0,
    });
    expect(anonPdf.status()).toBe(403);

    // Non-editor member (owner) and operator both get HTTP 404 on confidential pages and 403 on PDF.
    for (const role of ["owner", "operator"] as const) {
      const ctx = await browser.newContext();
      try {
        await signInBrowser(ctx, seedUserOf(role));
        for (const path of [
          `/spaces/${SEED_PANEL.journalSpaceId}`,
          `/targets/${SEED_PANEL.submissionTargetId}`,
          `/reports/${SEED_ENGINE.submissionReportId}`,
          `/reports/${SEED_ENGINE.submissionReportId}/spec`,
          `/runs/${SEED_ENGINE.submissionRunId}`,
        ]) {
          const res = await ctx.request.get(path, { maxRedirects: 0 });
          expect(res.status(), `${role} GET ${path}`).toBe(404);
        }

        const pdfRes = await ctx.request.get(`/reports/${SEED_ENGINE.submissionReportId}/pdf`, {
          maxRedirects: 0,
        });
        expect(pdfRes.status(), `${role} GET confidential PDF`).toBe(403);

        const page = await ctx.newPage();
        const navRes = await page.goto(`/spaces/${SEED_PANEL.journalSpaceId}`);
        expect(navRes?.status(), `${role} page.goto confidential space`).toBe(404);
        await expect(
          page.getByRole("heading", { level: 1, name: "This page is not on the board" }),
        ).toBeVisible();
      } finally {
        await ctx.close();
      }
    }

    // Space editor gets HTTP 200 on their space, confidential report and confidential run.
    const editorCtx = await browser.newContext();
    try {
      await signInBrowser(editorCtx, seedUserOf("editor"));
      for (const path of [
        `/spaces/${SEED_PANEL.journalSpaceId}`,
        `/reports/${SEED_ENGINE.submissionReportId}`,
        `/runs/${SEED_ENGINE.submissionRunId}`,
      ]) {
        const res = await editorCtx.request.get(path, { maxRedirects: 0 });
        expect(res.status(), `editor GET ${path}`).toBe(200);
      }

      const page = await editorCtx.newPage();
      const navRes = await page.goto(`/spaces/${SEED_PANEL.journalSpaceId}`);
      expect(navRes?.status()).toBe(200);
      await expect(
        page.getByRole("heading", { level: 1, name: "Synthetic Journal of Reproducibility" }),
      ).toBeVisible();
    } finally {
      await editorCtx.close();
    }
  });
});
