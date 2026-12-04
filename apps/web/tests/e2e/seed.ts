// Synthetic seed data for the e2e specs (web-panel design.md, Testing strategy).
//
// Everything goes through the service-role client of helpers.ts. The auth.users insert trigger
// populates public.users when seedAuthUsers() runs; seedPanelRows() then sets operator/ORCID
// fields and inserts the synthetic panel rows (channel_destinations, journal_spaces,
// journal_space_editors, targets, subunit_approvals); seedEngineRows() inserts synthetic papers,
// artifacts, authorships, target links/resolutions, jobs, runs, stages, reports, findings, badges,
// resurrection specs and matching Storage objects linked to the seeded targets; seedPublicRows()
// adds public, demo, unchecked, confidential-recent and removed-candidate papers with runs,
// notebooks, findings and a fresh worker heartbeat. Later steps prepend any new tables to
// SEEDED_TABLES, children first, so resetSeededRows() clears them cleanly. The e2e database is
// disposable (`supabase db reset`), so a reset deletes every row of the listed tables.
import { randomBytes } from "node:crypto";

import { adminClient, type Credentials } from "./helpers";

export type SeedRole = "owner" | "other" | "operator" | "editor";

export type SeedUser = Credentials & {
  /** Fixed id, so later seed rows can reference the user without a lookup. */
  id: string;
  role: SeedRole;
};

const SEED_EMAIL_DOMAIN = "seed.example.test";

const SYNTHETIC_SEED_PDF = Buffer.from(
  "%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
  "utf8",
);

function seedUser(role: SeedRole, index: number): Omit<SeedUser, "password"> {
  return {
    id: `00000000-0000-4000-8000-0000000000a${index}`,
    email: `${role}@${SEED_EMAIL_DOMAIN}`,
    role,
  };
}

const USER_DEFINITIONS = {
  /** A signed-in member who owns targets and a verified synthetic ORCID iD. */
  owner: seedUser("owner", 1),
  /** Another member: the "foreign" user of ownership and RLS checks. */
  other: seedUser("other", 2),
  /** A member with `users.is_operator = true`. */
  operator: seedUser("operator", 3),
  /** A member who edits a journal space (editor role of R16). */
  editor: seedUser("editor", 4),
} as const;

export type SeedUserKey = keyof typeof USER_DEFINITIONS;
export const SEED_USER_KEYS = Object.keys(USER_DEFINITIONS) as SeedUserKey[];

/** Synthetic verified ORCID iD (valid ISO 7064 11,2 check digit) linked to the seeded owner. */
export const SEED_OWNER_ORCID = "0000-0001-9000-0001";

/** Fixed identifiers for the synthetic panel rows seeded by seedPanelRows(). */
export const SEED_PANEL = {
  ownerDestinationId: "00000000-0000-4000-8000-000000000101",
  editorDestinationId: "00000000-0000-4000-8000-000000000102",
  journalSpaceId: "00000000-0000-4000-8000-000000000201",
  ownerPaperTargetId: "00000000-0000-4000-8000-000000000301",
  otherPaperTargetId: "00000000-0000-4000-8000-000000000302",
  ownerSubunitTargetId: "00000000-0000-4000-8000-000000000303",
  submissionTargetId: "00000000-0000-4000-8000-000000000304",
  ownerPaperDoi: "10.0000/seed-owner-paper-1",
  otherPaperDoi: "10.0000/seed-other-paper-1",
  ownerSubunitName: "Synthetic Methods Lab",
  submissionId: "SUB-SEED-001",
} as const;

/** Fixed identifiers for synthetic resolver, scheduler and report rows seeded by seedEngineRows(). */
export const SEED_ENGINE = {
  ownerPaperId: "00000000-0000-4000-8000-000000000401",
  otherPaperId: "00000000-0000-4000-8000-000000000402",
  submissionPaperId: "00000000-0000-4000-8000-000000000403",
  ownerArtifactId: "00000000-0000-4000-8000-000000000501",
  submissionArtifactId: "00000000-0000-4000-8000-000000000502",
  ownerRunJobId: "00000000-0000-4000-8000-000000000601",
  otherRunJobId: "00000000-0000-4000-8000-000000000602",
  submissionRunJobId: "00000000-0000-4000-8000-000000000603",
  ownerInstSearchJobId: "00000000-0000-4000-8000-000000000604",
  ownerRunId: "00000000-0000-4000-8000-000000000701",
  otherRunId: "00000000-0000-4000-8000-000000000702",
  submissionRunId: "00000000-0000-4000-8000-000000000703",
  ownerStageId: "00000000-0000-4000-8000-000000000801",
  submissionStageId: "00000000-0000-4000-8000-000000000802",
  ownerReportId: "00000000-0000-4000-8000-000000000901",
  otherReportId: "00000000-0000-4000-8000-000000000902",
  submissionReportId: "00000000-0000-4000-8000-000000000903",
  otherFindingId: "00000000-0000-4000-8000-000000000a01",
  submissionFindingId: "00000000-0000-4000-8000-000000000a02",
  ownerInstCandidateRor: "https://ror.org/000000001",
  ownerSubunitAuthorId: "A0000000001",
} as const;

/** Fixed identifiers for synthetic public/demo/unchecked/confidential/removed fixtures (t08+). */
export const SEED_PUBLIC = {
  demoPaperId: "00000000-0000-4000-8000-000000000404",
  uncheckedPaperId: "00000000-0000-4000-8000-000000000405",
  confidentialRecentPaperId: "00000000-0000-4000-8000-000000000406",
  removedPaperId: "00000000-0000-4000-8000-000000000407",
  demoPaperDoi: "10.0000/seed-demo-paper-1",
  uncheckedArxivId: "2603.00001",
  removedPaperDoi: "10.0000/seed-removed-paper-1",
  demoCodeArtifactId: "00000000-0000-4000-8000-000000000503",
  demoNotebook1Id: "00000000-0000-4000-8000-000000000504",
  demoNotebook2Id: "00000000-0000-4000-8000-000000000505",
  uncheckedNotebookId: "00000000-0000-4000-8000-000000000506",
  confidentialRecentNotebookId: "00000000-0000-4000-8000-000000000507",
  removedNotebookId: "00000000-0000-4000-8000-000000000508",
  demoRunJobId: "00000000-0000-4000-8000-000000000605",
  confidentialRecentJobId: "00000000-0000-4000-8000-000000000606",
  removedRunJobId: "00000000-0000-4000-8000-000000000607",
  demoRunId: "00000000-0000-4000-8000-000000000704",
  confidentialRecentRunId: "00000000-0000-4000-8000-000000000705",
  removedRunId: "00000000-0000-4000-8000-000000000706",
  demoReportId: "00000000-0000-4000-8000-000000000904",
  confidentialRecentReportId: "00000000-0000-4000-8000-000000000905",
  removedReportId: "00000000-0000-4000-8000-000000000906",
  demoFixedFindingId: "00000000-0000-4000-8000-000000000a03",
  demoFailedFindingId: "00000000-0000-4000-8000-000000000a04",
  confidentialRecentFindingId: "00000000-0000-4000-8000-000000000a05",
  removedFindingId: "00000000-0000-4000-8000-000000000a06",
  removedRequestId: "00000000-0000-4000-8000-000000000b01",
  heartbeatWorkerId: "seed-general-worker-1",
} as const;

/**
 * The password of every seeded user. global-setup generates a random one per run and exports it
 * in E2E_SEED_PASSWORD, which the worker processes inherit.
 */
export function seedPassword(): string {
  const value = process.env.E2E_SEED_PASSWORD;
  if (!value) throw new Error("E2E_SEED_PASSWORD is not set; run through global-setup.ts");
  return value;
}

/** A seeded user with credentials, for `signInAs(seedUserOf("owner"))`. */
export function seedUserOf(key: SeedUserKey): SeedUser {
  return { ...USER_DEFINITIONS[key], password: seedPassword() };
}

export function newSeedPassword(): string {
  return `Seed-${randomBytes(12).toString("hex")}`;
}

/** Tables that seedRows fills and resetSeededRows clears, children first. Later steps prepend theirs. */
export const SEEDED_TABLES: readonly { table: string; key: string }[] = [
  { table: "worker_heartbeats", key: "worker_id" },
  { table: "badges", key: "paper_id" },
  { table: "resurrection_specs", key: "run_id" },
  { table: "findings", key: "id" },
  { table: "reports", key: "id" },
  { table: "run_stages", key: "id" },
  { table: "runs", key: "id" },
  { table: "institution_candidates", key: "job_id" },
  { table: "jobs", key: "id" },
  { table: "subunit_author_matches", key: "target_id" },
  { table: "target_resolutions", key: "target_id" },
  { table: "target_papers", key: "target_id" },
  { table: "authorships", key: "paper_id" },
  { table: "artifacts", key: "id" },
  { table: "papers", key: "id" },
  { table: "subunit_approvals", key: "target_id" },
  { table: "targets", key: "id" },
  { table: "journal_space_editors", key: "space_id" },
  { table: "journal_spaces", key: "id" },
  { table: "channel_destinations", key: "id" },
  { table: "users", key: "id" },
];

/** Delete every seeded row and every seeded auth user. Safe to run on an empty database. */
export async function resetSeededRows(): Promise<void> {
  const admin = adminClient();
  // Clean removal_requests when t09's migration is applied without failing pre-t09.
  const clearRemovals = await admin.from("removal_requests").delete().not("id", "is", null);
  if (
    clearRemovals.error &&
    clearRemovals.error.code !== "42P01" &&
    clearRemovals.error.code !== "PGRST205"
  ) {
    throw new Error(`Reset of removal_requests failed: ${clearRemovals.error.message}`);
  }
  for (const { table, key } of SEEDED_TABLES) {
    const { error } = await admin.from(table).delete().not(key, "is", null);
    if (error) throw new Error(`Reset of ${table} failed: ${error.message}`);
  }
  const emails = new Set<string>(SEED_USER_KEYS.map((key) => USER_DEFINITIONS[key].email));
  const ids = new Set<string>(SEED_USER_KEYS.map((key) => USER_DEFINITIONS[key].id));
  const { data, error } = await admin.auth.admin.listUsers({ page: 1, perPage: 1000 });
  if (error) throw new Error(`Listing auth users failed: ${error.message}`);
  for (const user of data.users) {
    if ((user.email && emails.has(user.email)) || ids.has(user.id)) {
      const removed = await admin.auth.admin.deleteUser(user.id);
      if (removed.error) throw new Error(`Deleting ${user.email} failed: ${removed.error.message}`);
    }
  }
}

/** Create one confirmed auth user per role, with a password, through auth.admin.createUser. */
export async function seedAuthUsers(): Promise<Record<SeedUserKey, SeedUser>> {
  const admin = adminClient();
  const created = {} as Record<SeedUserKey, SeedUser>;
  for (const key of SEED_USER_KEYS) {
    const user = seedUserOf(key);
    const { error } = await admin.auth.admin.createUser({
      id: user.id,
      email: user.email,
      password: user.password,
      email_confirm: true,
      user_metadata: { seed_role: user.role },
    });
    if (error) throw new Error(`Creating seeded user ${user.email} failed: ${error.message}`);
    created[key] = user;
  }
  return created;
}

/**
 * Insert (or upsert, when onConflict names the unique columns) synthetic rows; returns them.
 * Passes `defaultToNull: false` so PostgREST applies column DEFAULTs rather than NULL when a
 * multi-row batch omits a column on some rows.
 */
export async function seedRows(
  table: string,
  rows: readonly Record<string, unknown>[],
  options: { onConflict?: string } = {},
): Promise<Record<string, unknown>[]> {
  if (rows.length === 0) return [];
  const admin = adminClient();
  const query = options.onConflict
    ? admin.from(table).upsert([...rows], { onConflict: options.onConflict, defaultToNull: false })
    : admin.from(table).insert([...rows], { defaultToNull: false });
  const { data, error } = await query.select();
  if (error) throw new Error(`Seeding ${table} failed: ${error.message}`);
  return (data ?? []) as Record<string, unknown>[];
}

/** Seed panel tables (users flags/ORCID, destinations, journal space, targets, approvals). */
export async function seedPanelRows(): Promise<void> {
  const admin = adminClient();

  const { error: operatorError } = await admin
    .from("users")
    .update({ is_operator: true })
    .eq("id", USER_DEFINITIONS.operator.id);
  if (operatorError) {
    throw new Error(`Setting seeded operator flag failed: ${operatorError.message}`);
  }

  const { error: orcidError } = await admin
    .from("users")
    .update({ orcid: SEED_OWNER_ORCID })
    .eq("id", USER_DEFINITIONS.owner.id);
  if (orcidError) {
    throw new Error(`Setting seeded owner ORCID failed: ${orcidError.message}`);
  }

  await seedRows("channel_destinations", [
    {
      id: SEED_PANEL.ownerDestinationId,
      owner_id: USER_DEFINITIONS.owner.id,
      channel: "slack",
      value: "https://hooks.slack.com/services/T00000000/B00000000/SyntheticToken1234",
    },
    {
      id: SEED_PANEL.editorDestinationId,
      owner_id: USER_DEFINITIONS.editor.id,
      channel: "telegram",
      value: "-1001234567890",
    },
  ]);

  await seedRows("journal_spaces", [
    {
      id: SEED_PANEL.journalSpaceId,
      name: "Synthetic Journal of Reproducibility",
      intake_owner_id: USER_DEFINITIONS.editor.id,
      channel: "telegram",
      destination_id: SEED_PANEL.editorDestinationId,
      destination_last4: "7890",
    },
  ]);

  await seedRows("journal_space_editors", [
    {
      space_id: SEED_PANEL.journalSpaceId,
      user_id: USER_DEFINITIONS.editor.id,
    },
  ]);

  await seedRows("targets", [
    {
      id: SEED_PANEL.ownerPaperTargetId,
      owner_id: USER_DEFINITIONS.owner.id,
      type: "paper",
      identifier: SEED_PANEL.ownerPaperDoi,
      subunit_selection: null,
      channel: "slack",
      destination_id: SEED_PANEL.ownerDestinationId,
      destination_last4: "1234",
      journal_space_id: null,
      submission_id: null,
    },
    {
      id: SEED_PANEL.otherPaperTargetId,
      owner_id: USER_DEFINITIONS.other.id,
      type: "paper",
      identifier: SEED_PANEL.otherPaperDoi,
      subunit_selection: null,
      channel: null,
      destination_id: null,
      destination_last4: null,
      journal_space_id: null,
      submission_id: null,
    },
    {
      id: SEED_PANEL.ownerSubunitTargetId,
      owner_id: USER_DEFINITIONS.owner.id,
      type: "sub_unit",
      identifier: SEED_PANEL.ownerSubunitName,
      subunit_selection: { name: SEED_PANEL.ownerSubunitName, authors: ["A0000000001"] },
      channel: null,
      destination_id: null,
      destination_last4: null,
      journal_space_id: null,
      submission_id: null,
    },
    {
      id: SEED_PANEL.submissionTargetId,
      owner_id: USER_DEFINITIONS.editor.id,
      type: "paper",
      identifier: SEED_PANEL.submissionId,
      subunit_selection: null,
      channel: null,
      destination_id: null,
      destination_last4: null,
      journal_space_id: SEED_PANEL.journalSpaceId,
      submission_id: SEED_PANEL.submissionId,
    },
  ]);

  await seedRows("subunit_approvals", [
    {
      target_id: SEED_PANEL.ownerSubunitTargetId,
      decision: "approved",
      decided_by: USER_DEFINITIONS.owner.id,
    },
  ]);
}

async function seedStorageObjects(): Promise<void> {
  const admin = adminClient();

  for (const bucket of ["main", "reports"] as const) {
    const check = await admin.storage.getBucket(bucket);
    if (check.error) {
      const created = await admin.storage.createBucket(bucket, { public: false });
      if (created.error && !/already exists/i.test(created.error.message)) {
        throw new Error(`Ensuring private bucket ${bucket} failed: ${created.error.message}`);
      }
    }
  }

  const uploads: readonly {
    bucket: "main" | "reports";
    key: string;
    body: Buffer;
    contentType: string;
  }[] = [
    {
      bucket: "reports",
      key: `reports/${SEED_ENGINE.ownerRunId}/report.pdf`,
      body: SYNTHETIC_SEED_PDF,
      contentType: "application/pdf",
    },
    {
      bucket: "reports",
      key: `reports/${SEED_ENGINE.submissionRunId}/report.pdf`,
      body: SYNTHETIC_SEED_PDF,
      contentType: "application/pdf",
    },
    {
      bucket: "main",
      key: `logs/${SEED_ENGINE.ownerRunId}/running.log`,
      body: Buffer.from("synthetic-seed-log line 1\nsynthetic-seed-log line 2\n", "utf8"),
      contentType: "text/plain",
    },
    {
      bucket: "reports",
      key: `resurrection/${SEED_ENGINE.ownerRunId}/requirements.md`,
      body: Buffer.from("# Requirements\nSynthetic seeded owner requirements.\n", "utf8"),
      contentType: "text/markdown",
    },
    {
      bucket: "reports",
      key: `resurrection/${SEED_ENGINE.ownerRunId}/design.md`,
      body: Buffer.from("# Design\nSynthetic seeded owner design.\n", "utf8"),
      contentType: "text/markdown",
    },
    {
      bucket: "reports",
      key: `resurrection/${SEED_ENGINE.ownerRunId}/tasks.md`,
      body: Buffer.from("# Tasks\n1. Synthetic seeded owner task.\n", "utf8"),
      contentType: "text/markdown",
    },
    {
      bucket: "reports",
      key: `resurrection/${SEED_ENGINE.submissionRunId}/requirements.md`,
      body: Buffer.from("# Requirements\nSynthetic seeded confidential requirements.\n", "utf8"),
      contentType: "text/markdown",
    },
    {
      bucket: "reports",
      key: `resurrection/${SEED_ENGINE.submissionRunId}/design.md`,
      body: Buffer.from("# Design\nSynthetic seeded confidential design.\n", "utf8"),
      contentType: "text/markdown",
    },
    {
      bucket: "reports",
      key: `resurrection/${SEED_ENGINE.submissionRunId}/tasks.md`,
      body: Buffer.from("# Tasks\n1. Synthetic seeded confidential task.\n", "utf8"),
      contentType: "text/markdown",
    },
  ];

  for (const item of uploads) {
    const up = await admin.storage
      .from(item.bucket)
      .upload(item.key, item.body, { contentType: item.contentType, upsert: true });
    if (up.error) {
      throw new Error(`Seeding storage ${item.bucket}/${item.key} failed: ${up.error.message}`);
    }
  }
}

/** Seed resolver, scheduler-events and reports rows linked to the seeded targets. */
export async function seedEngineRows(): Promise<void> {
  await seedRows("papers", [
    {
      id: SEED_ENGINE.ownerPaperId,
      doi: SEED_PANEL.ownerPaperDoi,
      submission_id: null,
      title: "Synthetic Owner Reproducible Notebook Study",
      publication_date: "2026-01-15",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
    {
      id: SEED_ENGINE.otherPaperId,
      doi: SEED_PANEL.otherPaperDoi,
      submission_id: null,
      title: "Synthetic Other Member Paper",
      publication_date: "2026-02-10",
      publication_date_precision: "day",
      publication_date_source: "preprint",
      confidential: false,
    },
    {
      id: SEED_ENGINE.submissionPaperId,
      doi: null,
      submission_id: SEED_PANEL.submissionId,
      title: "Synthetic Confidential Submission Manuscript",
      publication_date: null,
      publication_date_precision: null,
      publication_date_source: null,
      confidential: true,
    },
  ]);

  await seedRows("artifacts", [
    {
      id: SEED_ENGINE.ownerArtifactId,
      paper_id: SEED_ENGINE.ownerPaperId,
      kind: "notebook",
      source: "github",
      url: "https://github.com/example-org/seed-owner/blob/main/analysis.ipynb",
      normalized_url: "https://github.com/example-org/seed-owner/blob/main/analysis.ipynb",
      repo_path: "analysis.ipynb",
      discovery_step: "github_tree",
    },
    {
      id: SEED_ENGINE.submissionArtifactId,
      paper_id: SEED_ENGINE.submissionPaperId,
      kind: "notebook",
      source: "code",
      url: "https://example.test/submissions/sub-seed-001/analysis.ipynb",
      normalized_url: "https://example.test/submissions/sub-seed-001/analysis.ipynb",
      repo_path: "analysis.ipynb",
      discovery_step: "submission_bundle",
    },
  ]);

  await seedRows("authorships", [
    {
      paper_id: SEED_ENGINE.ownerPaperId,
      position: 1,
      author_name: "Synthetic Owner Author",
      orcid: SEED_OWNER_ORCID,
    },
    {
      paper_id: SEED_ENGINE.submissionPaperId,
      position: 1,
      author_name: "Synthetic Confidential Author",
      orcid: null,
    },
  ]);

  await seedRows("target_papers", [
    {
      target_id: SEED_PANEL.ownerPaperTargetId,
      paper_id: SEED_ENGINE.ownerPaperId,
    },
    {
      target_id: SEED_PANEL.otherPaperTargetId,
      paper_id: SEED_ENGINE.otherPaperId,
    },
    {
      target_id: SEED_PANEL.submissionTargetId,
      paper_id: SEED_ENGINE.submissionPaperId,
    },
  ]);

  await seedRows("target_resolutions", [
    {
      target_id: SEED_PANEL.ownerPaperTargetId,
      result: "resolved",
      paper_count: 1,
      last_added_paper_ids: [SEED_ENGINE.ownerPaperId],
    },
    {
      target_id: SEED_PANEL.otherPaperTargetId,
      result: "resolved",
      paper_count: 1,
      last_added_paper_ids: [SEED_ENGINE.otherPaperId],
    },
    {
      target_id: SEED_PANEL.submissionTargetId,
      result: "resolved",
      paper_count: 1,
      last_added_paper_ids: [SEED_ENGINE.submissionPaperId],
    },
  ]);

  await seedRows("subunit_author_matches", [
    {
      target_id: SEED_PANEL.ownerSubunitTargetId,
      openalex_author_id: SEED_ENGINE.ownerSubunitAuthorId,
      author_name: "Synthetic Lab Member",
      matching_works: 3,
      evidence: [SEED_PANEL.ownerSubunitName],
    },
  ]);

  // Historical timestamps keep seeded runs out of today's daily run limit window.
  await seedRows("jobs", [
    {
      id: SEED_ENGINE.ownerRunJobId,
      kind: "code_pulse",
      phase: "reported",
      status: "done",
      target_id: SEED_PANEL.ownerPaperTargetId,
      paper_id: SEED_ENGINE.ownerPaperId,
      run_id: SEED_ENGINE.ownerRunId,
      journal_space_id: null,
      request_source: "panel",
      requested_level: 1,
      confidential: false,
      requesting_account: USER_DEFINITIONS.owner.id,
      priority: 50,
      payload: {},
      first_claimed_at: "2026-11-01T10:00:00Z",
      created_at: "2026-11-01T09:59:00Z",
      updated_at: "2026-11-01T10:05:00Z",
    },
    {
      id: SEED_ENGINE.otherRunJobId,
      kind: "code_pulse",
      phase: "reported",
      status: "done",
      target_id: SEED_PANEL.otherPaperTargetId,
      paper_id: SEED_ENGINE.otherPaperId,
      run_id: SEED_ENGINE.otherRunId,
      journal_space_id: null,
      request_source: "panel",
      requested_level: 1,
      confidential: false,
      requesting_account: USER_DEFINITIONS.other.id,
      priority: 50,
      payload: {},
      first_claimed_at: "2026-11-01T10:10:00Z",
      created_at: "2026-11-01T10:09:00Z",
      updated_at: "2026-11-01T10:15:00Z",
    },
    {
      id: SEED_ENGINE.submissionRunJobId,
      kind: "code_pulse",
      phase: "reported",
      status: "done",
      target_id: SEED_PANEL.submissionTargetId,
      paper_id: SEED_ENGINE.submissionPaperId,
      run_id: SEED_ENGINE.submissionRunId,
      journal_space_id: SEED_PANEL.journalSpaceId,
      request_source: "submission",
      requested_level: 2,
      confidential: true,
      requesting_account: USER_DEFINITIONS.editor.id,
      priority: 20,
      payload: {},
      first_claimed_at: "2026-11-01T10:20:00Z",
      created_at: "2026-11-01T10:19:00Z",
      updated_at: "2026-11-01T10:25:00Z",
    },
    {
      id: SEED_ENGINE.ownerInstSearchJobId,
      kind: "institution_search",
      phase: "general",
      status: "done",
      target_id: null,
      paper_id: null,
      run_id: null,
      journal_space_id: null,
      request_source: "panel",
      requested_level: null,
      confidential: false,
      requesting_account: USER_DEFINITIONS.owner.id,
      priority: 10,
      payload: { name: "Synthetic University" },
      first_claimed_at: "2026-11-01T09:50:00Z",
      created_at: "2026-11-01T09:49:00Z",
      updated_at: "2026-11-01T09:51:00Z",
    },
  ]);

  await seedRows("institution_candidates", [
    {
      job_id: SEED_ENGINE.ownerInstSearchJobId,
      rank: 1,
      ror_id: SEED_ENGINE.ownerInstCandidateRor,
      name: "Synthetic University",
      country: "US",
    },
  ]);

  await seedRows("runs", [
    {
      id: SEED_ENGINE.ownerRunId,
      paper_id: SEED_ENGINE.ownerPaperId,
      job_id: SEED_ENGINE.ownerRunJobId,
      target_id: SEED_PANEL.ownerPaperTargetId,
      journal_space_id: null,
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 1,
      stage: "reported",
      confidential: false,
      outcome: "working",
      closed_reason: "reported",
      created_at: "2026-11-01T10:00:00Z",
      closed_at: "2026-11-01T10:05:00Z",
      elapsed_s: 42.5,
      cost_usd: 0.02,
    },
    {
      id: SEED_ENGINE.otherRunId,
      paper_id: SEED_ENGINE.otherPaperId,
      job_id: SEED_ENGINE.otherRunJobId,
      target_id: SEED_PANEL.otherPaperTargetId,
      journal_space_id: null,
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 1,
      stage: "reported",
      confidential: false,
      outcome: "repaired",
      closed_reason: "reported",
      created_at: "2026-11-01T10:10:00Z",
      closed_at: "2026-11-01T10:15:00Z",
      elapsed_s: 55.0,
      cost_usd: 0.04,
    },
    {
      id: SEED_ENGINE.submissionRunId,
      paper_id: SEED_ENGINE.submissionPaperId,
      job_id: SEED_ENGINE.submissionRunJobId,
      target_id: SEED_PANEL.submissionTargetId,
      journal_space_id: SEED_PANEL.journalSpaceId,
      run_type: "code_pulse",
      requested_level: 2,
      achieved_level: 2,
      stage: "reported",
      confidential: true,
      outcome: "working",
      closed_reason: "reported",
      created_at: "2026-11-01T10:20:00Z",
      closed_at: "2026-11-01T10:25:00Z",
      elapsed_s: 61.0,
      cost_usd: 0.06,
    },
  ]);

  await seedRows("run_stages", [
    {
      id: SEED_ENGINE.ownerStageId,
      run_id: SEED_ENGINE.ownerRunId,
      stage: "running",
      started_at: "2026-11-01T10:01:00Z",
      ended_at: "2026-11-01T10:02:00Z",
      duration_s: 60,
      outcome: "ok",
      log_store: "main",
      log_key: `logs/${SEED_ENGINE.ownerRunId}/running.log`,
      cost_usd: 0.01,
    },
    {
      id: SEED_ENGINE.submissionStageId,
      run_id: SEED_ENGINE.submissionRunId,
      stage: "running",
      started_at: "2026-11-01T10:21:00Z",
      ended_at: "2026-11-01T10:22:00Z",
      duration_s: 60,
      outcome: "ok",
      log_store: null,
      log_key: null,
      cost_usd: 0.02,
    },
  ]);

  await seedRows("reports", [
    {
      id: SEED_ENGINE.ownerReportId,
      run_id: SEED_ENGINE.ownerRunId,
      paper_id: SEED_ENGINE.ownerPaperId,
      run_type: "code_pulse",
      schema_version: 1,
      report: {
        schema_version: 1,
        overall_status: "working",
        public_label: "Reproducible",
        findings: [],
      },
      overall_status: "working",
      public_label: "Reproducible",
      achieved_level: 1,
      confidential: false,
      checked_at: "2026-11-01T10:05:00Z",
      pdf_state: "done",
      pdf_key: `reports/${SEED_ENGINE.ownerRunId}/report.pdf`,
    },
    {
      id: SEED_ENGINE.otherReportId,
      run_id: SEED_ENGINE.otherRunId,
      paper_id: SEED_ENGINE.otherPaperId,
      run_type: "code_pulse",
      schema_version: 1,
      report: {
        schema_version: 1,
        overall_status: "repairable",
        public_label: "Reproducible with a tested fix",
        findings: [],
      },
      overall_status: "repairable",
      public_label: "Reproducible with a tested fix",
      achieved_level: 1,
      confidential: false,
      checked_at: "2026-11-01T10:15:00Z",
      pdf_state: "pending",
      pdf_key: null,
    },
    {
      id: SEED_ENGINE.submissionReportId,
      run_id: SEED_ENGINE.submissionRunId,
      paper_id: SEED_ENGINE.submissionPaperId,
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
      checked_at: "2026-11-01T10:25:00Z",
      pdf_state: "done",
      pdf_key: `reports/${SEED_ENGINE.submissionRunId}/report.pdf`,
    },
  ]);

  await seedRows("findings", [
    {
      id: SEED_ENGINE.otherFindingId,
      run_id: SEED_ENGINE.otherRunId,
      stage: "repairing",
      what_broke: "Synthetic deprecated import",
      why: "Removed in newer package version",
      before_snippet: "import old_pkg",
      after_snippet: "import new_pkg",
      fix_status: "works_in_sandbox",
      class: "plumbing",
      priority: "medium",
      finding_key: "seed-other-finding-1",
    },
    {
      id: SEED_ENGINE.submissionFindingId,
      run_id: SEED_ENGINE.submissionRunId,
      stage: "link_check",
      what_broke: "Synthetic confidential broken link",
      why: "404 on synthetic fixture",
      before_snippet: null,
      after_snippet: null,
      fix_status: null,
      class: "plumbing",
      priority: "low",
      finding_key: "seed-submission-finding-1",
    },
  ]);

  await seedRows("badges", [
    {
      paper_id: SEED_ENGINE.ownerPaperId,
      report_id: SEED_ENGINE.ownerReportId,
      badge_text: "Necromancer: Reproducible",
      level_label: "Notebook runs",
      checked_at: "2026-11-01T10:05:00Z",
      issuer: "Notebook Necromancer, Ilynt Labs",
      criteria_path: "/badge/criteria",
    },
  ]);

  await seedRows("resurrection_specs", [
    {
      run_id: SEED_ENGINE.ownerRunId,
      requirements_key: `resurrection/${SEED_ENGINE.ownerRunId}/requirements.md`,
      design_key: `resurrection/${SEED_ENGINE.ownerRunId}/design.md`,
      tasks_key: `resurrection/${SEED_ENGINE.ownerRunId}/tasks.md`,
    },
    {
      run_id: SEED_ENGINE.submissionRunId,
      requirements_key: `resurrection/${SEED_ENGINE.submissionRunId}/requirements.md`,
      design_key: `resurrection/${SEED_ENGINE.submissionRunId}/design.md`,
      tasks_key: `resurrection/${SEED_ENGINE.submissionRunId}/tasks.md`,
    },
  ]);

  await seedStorageObjects();
}

/**
 * Seed public/demo, never-checked, confidential-recent and removed papers with runs, notebooks,
 * findings and a fresh worker heartbeat (web-panel t08).
 */
export async function seedPublicRows(): Promise<void> {
  const now = Date.now();
  const twoDaysAgo = new Date(now - 2 * 24 * 60 * 60 * 1000).toISOString();
  const oneDayAgo = new Date(now - 24 * 60 * 60 * 1000).toISOString();
  const nowIso = new Date(now).toISOString();

  await seedRows("papers", [
    {
      id: SEED_PUBLIC.demoPaperId,
      doi: SEED_PUBLIC.demoPaperDoi,
      arxiv_id: null,
      submission_id: null,
      title: "Synthetic Demo Public Reproducibility Paper",
      publication_date: "2026-03-01",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
    {
      id: SEED_PUBLIC.uncheckedPaperId,
      doi: null,
      arxiv_id: SEED_PUBLIC.uncheckedArxivId,
      submission_id: null,
      title: "Synthetic Never-Checked Public Preprint",
      publication_date: "2026-03-10",
      publication_date_precision: "day",
      publication_date_source: "preprint",
      confidential: false,
    },
    {
      id: SEED_PUBLIC.confidentialRecentPaperId,
      doi: null,
      arxiv_id: null,
      submission_id: "SUB-SEED-RECENT-CONF",
      title: "Synthetic Recent Confidential Paper",
      publication_date: null,
      publication_date_precision: null,
      publication_date_source: null,
      confidential: true,
    },
    {
      id: SEED_PUBLIC.removedPaperId,
      doi: SEED_PUBLIC.removedPaperDoi,
      arxiv_id: null,
      submission_id: null,
      title: "Synthetic Removed Public Paper",
      publication_date: "2026-03-12",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
  ]);

  await seedRows("artifacts", [
    {
      id: SEED_PUBLIC.demoCodeArtifactId,
      paper_id: SEED_PUBLIC.demoPaperId,
      kind: "code",
      source: "github",
      url: "https://github.com/example-org/seed-demo-repo",
      normalized_url: "https://github.com/example-org/seed-demo-repo",
      repo_path: null,
      discovery_step: "github_repo",
    },
    {
      id: SEED_PUBLIC.demoNotebook1Id,
      paper_id: SEED_PUBLIC.demoPaperId,
      kind: "notebook",
      source: "github",
      url: "https://github.com/example-org/seed-demo-repo/blob/main/fig1.ipynb",
      normalized_url: "https://github.com/example-org/seed-demo-repo/blob/main/fig1.ipynb",
      repo_path: "fig1.ipynb",
      discovery_step: "github_tree",
    },
    {
      id: SEED_PUBLIC.demoNotebook2Id,
      paper_id: SEED_PUBLIC.demoPaperId,
      kind: "notebook",
      source: "github",
      url: "https://github.com/example-org/seed-demo-repo/blob/main/fig2.ipynb",
      normalized_url: "https://github.com/example-org/seed-demo-repo/blob/main/fig2.ipynb",
      repo_path: "fig2.ipynb",
      discovery_step: "github_tree",
    },
    {
      id: SEED_PUBLIC.uncheckedNotebookId,
      paper_id: SEED_PUBLIC.uncheckedPaperId,
      kind: "notebook",
      source: "github",
      url: "https://github.com/example-org/seed-unchecked/blob/main/main.ipynb",
      normalized_url: "https://github.com/example-org/seed-unchecked/blob/main/main.ipynb",
      repo_path: "main.ipynb",
      discovery_step: "github_tree",
    },
    {
      id: SEED_PUBLIC.confidentialRecentNotebookId,
      paper_id: SEED_PUBLIC.confidentialRecentPaperId,
      kind: "notebook",
      source: "code",
      url: "https://example.test/submissions/sub-seed-recent/main.ipynb",
      normalized_url: "https://example.test/submissions/sub-seed-recent/main.ipynb",
      repo_path: "main.ipynb",
      discovery_step: "submission_bundle",
    },
    {
      id: SEED_PUBLIC.removedNotebookId,
      paper_id: SEED_PUBLIC.removedPaperId,
      kind: "notebook",
      source: "github",
      url: "https://github.com/example-org/seed-removed/blob/main/removed.ipynb",
      normalized_url: "https://github.com/example-org/seed-removed/blob/main/removed.ipynb",
      repo_path: "removed.ipynb",
      discovery_step: "github_tree",
    },
  ]);

  await seedRows("runs", [
    {
      id: SEED_PUBLIC.demoRunId,
      paper_id: SEED_PUBLIC.demoPaperId,
      job_id: SEED_PUBLIC.demoRunJobId,
      journal_space_id: null,
      run_type: "code_pulse",
      requested_level: 2,
      achieved_level: 2,
      stage: "reported",
      confidential: false,
      outcome: "repaired",
      reason_code: "dependency_repaired",
      closed_reason: "reported",
      created_at: twoDaysAgo,
      closed_at: twoDaysAgo,
      elapsed_s: 38.0,
      cost_usd: 0.03,
    },
    {
      id: SEED_PUBLIC.confidentialRecentRunId,
      paper_id: SEED_PUBLIC.confidentialRecentPaperId,
      job_id: SEED_PUBLIC.confidentialRecentJobId,
      journal_space_id: SEED_PANEL.journalSpaceId,
      run_type: "code_pulse",
      requested_level: 2,
      achieved_level: 2,
      stage: "reported",
      confidential: true,
      outcome: "repaired",
      reason_code: null,
      closed_reason: "reported",
      created_at: oneDayAgo,
      closed_at: oneDayAgo,
      elapsed_s: 41.0,
      cost_usd: 0.05,
    },
    {
      id: SEED_PUBLIC.removedRunId,
      paper_id: SEED_PUBLIC.removedPaperId,
      job_id: SEED_PUBLIC.removedRunJobId,
      journal_space_id: null,
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 1,
      stage: "reported",
      confidential: false,
      outcome: "repaired",
      reason_code: null,
      closed_reason: "reported",
      created_at: oneDayAgo,
      closed_at: oneDayAgo,
      elapsed_s: 29.0,
      cost_usd: 0.02,
    },
  ]);

  await seedRows("reports", [
    {
      id: SEED_PUBLIC.demoReportId,
      run_id: SEED_PUBLIC.demoRunId,
      paper_id: SEED_PUBLIC.demoPaperId,
      run_type: "code_pulse",
      schema_version: 1,
      report: {
        schema_version: 1,
        summary: {
          overall_status: "repairable",
          reason_code: "dependency_repaired",
          public_label: "Reproducible with a tested fix",
          achieved_level: 2,
          achieved_level_label: "Replicated on critical cells",
          publication_date: "2026-03-01",
          publication_date_source: "journal",
        },
        findings: [],
        result_comparison: { claims: [] },
        links: { dead: [], could_not_check: [], recovered: [], alive: [], outages: [] },
      },
      overall_status: "repairable",
      reason_code: "dependency_repaired",
      public_label: "Reproducible with a tested fix",
      achieved_level: 2,
      confidential: false,
      checked_at: twoDaysAgo,
      pdf_state: "pending",
      pdf_key: null,
    },
    {
      id: SEED_PUBLIC.confidentialRecentReportId,
      run_id: SEED_PUBLIC.confidentialRecentRunId,
      paper_id: SEED_PUBLIC.confidentialRecentPaperId,
      run_type: "code_pulse",
      schema_version: 1,
      report: {
        schema_version: 1,
        overall_status: "repairable",
        public_label: null,
        findings: [],
      },
      overall_status: "repairable",
      reason_code: null,
      public_label: null,
      achieved_level: 2,
      confidential: true,
      checked_at: oneDayAgo,
      pdf_state: "pending",
      pdf_key: null,
    },
    {
      id: SEED_PUBLIC.removedReportId,
      run_id: SEED_PUBLIC.removedRunId,
      paper_id: SEED_PUBLIC.removedPaperId,
      run_type: "code_pulse",
      schema_version: 1,
      report: {
        schema_version: 1,
        overall_status: "repairable",
        public_label: "Reproducible with a tested fix",
        findings: [],
      },
      overall_status: "repairable",
      reason_code: null,
      public_label: "Reproducible with a tested fix",
      achieved_level: 1,
      confidential: false,
      checked_at: oneDayAgo,
      pdf_state: "pending",
      pdf_key: null,
    },
  ]);

  await seedRows("findings", [
    {
      id: SEED_PUBLIC.demoFixedFindingId,
      run_id: SEED_PUBLIC.demoRunId,
      stage: "repairing",
      what_broke: "Synthetic demo pin mismatch",
      why: "API changed in newer minor release",
      before_snippet: "np.float(1)",
      after_snippet: "float(1)",
      fix_status: "works_in_sandbox",
      class: "plumbing",
      priority: "high",
      finding_key: "seed-demo-finding-works",
    },
    {
      id: SEED_PUBLIC.demoFailedFindingId,
      run_id: SEED_PUBLIC.demoRunId,
      stage: "repairing",
      what_broke: "Synthetic demo failed repair attempt",
      why: "Alternate package still errored",
      before_snippet: "import legacy_x",
      after_snippet: "import legacy_y",
      fix_status: "failed_in_sandbox",
      class: "plumbing",
      priority: "low",
      finding_key: "seed-demo-finding-failed",
    },
    {
      id: SEED_PUBLIC.confidentialRecentFindingId,
      run_id: SEED_PUBLIC.confidentialRecentRunId,
      stage: "repairing",
      what_broke: "Synthetic confidential tested fix",
      why: "Must never be counted in public_counters",
      before_snippet: "old_call()",
      after_snippet: "new_call()",
      fix_status: "works_in_sandbox",
      class: "plumbing",
      priority: "medium",
      finding_key: "seed-conf-recent-finding-works",
    },
    {
      id: SEED_PUBLIC.removedFindingId,
      run_id: SEED_PUBLIC.removedRunId,
      stage: "repairing",
      what_broke: "Synthetic removed paper tested fix",
      why: "Must not count once removed",
      before_snippet: "old_fn()",
      after_snippet: "new_fn()",
      fix_status: "works_in_sandbox",
      class: "plumbing",
      priority: "medium",
      finding_key: "seed-removed-finding-works",
    },
  ]);

  await seedRows("badges", [
    {
      paper_id: SEED_PUBLIC.demoPaperId,
      report_id: SEED_PUBLIC.demoReportId,
      badge_text: "Necromancer: Reproducible with a tested fix",
      level_label: "Replicated on critical cells",
      checked_at: twoDaysAgo,
      issuer: "Notebook Necromancer, Ilynt Labs",
      criteria_path: "/badge/criteria",
    },
    {
      paper_id: SEED_PUBLIC.removedPaperId,
      report_id: SEED_PUBLIC.removedReportId,
      badge_text: "Necromancer: Reproducible with a tested fix",
      level_label: "Code runs",
      checked_at: oneDayAgo,
      issuer: "Notebook Necromancer, Ilynt Labs",
      criteria_path: "/badge/criteria",
    },
  ]);

  // Seed one fresh running non-private-key heartbeat so engine_status() reflects an active worker
  // while confidential private-key checks still see private_key_configured = false.
  await seedRows("worker_heartbeats", [
    {
      worker_id: SEED_PUBLIC.heartbeatWorkerId,
      pool: "general",
      host: "seed-host",
      version: "0.0.0-seed",
      started_at: nowIso,
      last_seen_at: nowIso,
      current_job_id: null,
      state: "running",
      private_key_configured: false,
    },
  ]);

  // Mark SEED_PUBLIC.removedPaperId as author-removed when t09's removal_requests table exists.
  const admin = adminClient();
  const removal = await admin.from("removal_requests").insert({
    id: SEED_PUBLIC.removedRequestId,
    paper_id: SEED_PUBLIC.removedPaperId,
    requester_user_id: USER_DEFINITIONS.owner.id,
    contact_email: "author@seed.example.test",
    ip_hash: "seed-removed-paper-ip-hash",
    status: "accepted_author",
  });
  if (
    removal.error &&
    removal.error.code !== "42P01" &&
    removal.error.code !== "PGRST205"
  ) {
    throw new Error(`Seeding removal_requests failed: ${removal.error.message}`);
  }
}

/** Reset, then seed auth users, panel rows, engine rows and public rows. */
export async function seedAll(): Promise<void> {
  await resetSeededRows();
  await seedAuthUsers();
  await seedPanelRows();
  await seedEngineRows();
  await seedPublicRows();
}
