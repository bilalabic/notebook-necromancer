// Synthetic seed data for the e2e specs (web-panel design.md, Testing strategy).
//
// Everything goes through the service-role client of helpers.ts. The harness step seeds auth
// users only: the panel and engine tables do not exist yet. Later steps add their synthetic rows
// here (users table rows, targets, papers, reports, runs, stages, jobs, heartbeats, removal
// requests) and list their tables in SEEDED_TABLES, children first, so resetSeededRows() clears
// them. The e2e database is disposable (`supabase db reset`), so a reset deletes every row of
// the listed tables.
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
  /** A signed-in member who owns targets and journal spaces. */
  owner: seedUser("owner", 1),
  /** Another member: the "foreign" user of ownership and RLS checks. */
  other: seedUser("other", 2),
  /** A member whose `users.is_operator` is set by a later step. */
  operator: seedUser("operator", 3),
  /** A member who edits a journal space (editor role of R16). */
  editor: seedUser("editor", 4),
} as const;

export type SeedUserKey = keyof typeof USER_DEFINITIONS;
export const SEED_USER_KEYS = Object.keys(USER_DEFINITIONS) as SeedUserKey[];

/**
 * The password of every seeded user. global-setup generates a random one per run and exports it
 * in E2E_SEED_PASSWORD, which the worker processes inherit.
 */
export function seedPassword(): string {
  const value = process.env.E2E_SEED_PASSWORD;
  if (!value) throw new Error("E2E_SEED_PASSWORD is not set; run through global-setup.ts");
  return value;
}

/** A seeded user with credentials, for `signInAs(seedUser("owner"))`. */
export function seedUserOf(key: SeedUserKey): SeedUser {
  return { ...USER_DEFINITIONS[key], password: seedPassword() };
}

export function newSeedPassword(): string {
  return `Seed-${randomBytes(12).toString("hex")}`;
}

/** Tables that seedRows fills and resetSeededRows clears, children first. Later steps add theirs. */
export const SEEDED_TABLES: readonly { table: string; key: string }[] = [];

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

/** Reset, then seed everything the harness step owns. Later steps extend this. */
export async function seedAll(): Promise<void> {
  await resetSeededRows();
  await seedAuthUsers();
}
