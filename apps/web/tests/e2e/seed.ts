// Synthetic seed data for the e2e specs (web-panel design.md, Testing strategy).
//
// Everything goes through the service-role client of helpers.ts. The auth.users insert trigger
// populates public.users when seedAuthUsers() runs; seedPanelRows() then sets operator/ORCID
// fields and inserts the synthetic panel rows (channel_destinations, journal_spaces,
// journal_space_editors, targets, subunit_approvals). Later steps add engine rows (papers,
// reports, runs, stages, jobs, heartbeats, removal requests) and prepend their tables to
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

/** Insert (or upsert, when onConflict names the unique columns) synthetic rows; returns them. */
export async function seedRows(
  table: string,
  rows: readonly Record<string, unknown>[],
  options: { onConflict?: string } = {},
): Promise<Record<string, unknown>[]> {
  if (rows.length === 0) return [];
  const admin = adminClient();
  const query = options.onConflict
    ? admin.from(table).upsert([...rows], { onConflict: options.onConflict })
    : admin.from(table).insert([...rows]);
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
      channel: "slack",
      destination_id: SEED_PANEL.ownerDestinationId,
      destination_last4: "1234",
    },
    {
      id: SEED_PANEL.otherPaperTargetId,
      owner_id: USER_DEFINITIONS.other.id,
      type: "paper",
      identifier: SEED_PANEL.otherPaperDoi,
    },
    {
      id: SEED_PANEL.ownerSubunitTargetId,
      owner_id: USER_DEFINITIONS.owner.id,
      type: "sub_unit",
      identifier: SEED_PANEL.ownerSubunitName,
      subunit_selection: { name: SEED_PANEL.ownerSubunitName, authors: ["A0000000001"] },
    },
    {
      id: SEED_PANEL.submissionTargetId,
      owner_id: USER_DEFINITIONS.editor.id,
      type: "paper",
      identifier: SEED_PANEL.submissionId,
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

/** Reset, then seed auth users and panel rows. Later steps extend this. */
export async function seedAll(): Promise<void> {
  await resetSeededRows();
  await seedAuthUsers();
  await seedPanelRows();
}
