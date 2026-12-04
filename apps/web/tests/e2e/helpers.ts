// Helpers shared by the e2e specs (web-panel design.md, Testing strategy).
//
// The settings come from the environment. In CI the web-e2e job exports them from
// `supabase status -o env`; on a developer machine run `supabase start`, then export
// NEXT_PUBLIC_SUPABASE_URL, NEXT_PUBLIC_SUPABASE_ANON_KEY and SUPABASE_SERVICE_ROLE_KEY from the
// same command. Everything here is test-only: the keys belong to the local stack.
import { createServerClient } from "@supabase/ssr";
import { createClient, type Session, type SupabaseClient } from "@supabase/supabase-js";
import type { BrowserContext } from "@playwright/test";

import { DEFAULT_FAKE_ORCID_PORT } from "./fakes/orcid-server";

export type Credentials = { email: string; password: string };

export type E2eEnv = {
  supabaseUrl: string;
  anonKey: string;
  serviceRoleKey: string;
  mailpitUrl: string;
  siteUrl: string;
  orcidBaseUrl: string;
};

function required(name: string, value: string | undefined): string {
  if (value === undefined || value.trim() === "") {
    throw new Error(
      `Missing ${name}. Start the local stack (supabase start) and export its keys; ` +
        "see apps/web/tests/e2e/helpers.ts.",
    );
  }
  return value;
}

function origin(value: string): string {
  return value.replace(/\/+$/, "");
}

/** Read the harness settings; keys are required only when read. */
export function e2eEnv(): E2eEnv {
  const fakePort = process.env.ORCID_FAKE_PORT || String(DEFAULT_FAKE_ORCID_PORT);
  return {
    supabaseUrl: origin(process.env.NEXT_PUBLIC_SUPABASE_URL || "http://127.0.0.1:54321"),
    get anonKey() {
      return required("NEXT_PUBLIC_SUPABASE_ANON_KEY", process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY);
    },
    get serviceRoleKey() {
      return required("SUPABASE_SERVICE_ROLE_KEY", process.env.SUPABASE_SERVICE_ROLE_KEY);
    },
    mailpitUrl: origin(process.env.MAILPIT_URL || "http://127.0.0.1:54324"),
    siteUrl: origin(process.env.NEXT_PUBLIC_SITE_URL || "http://localhost:3000"),
    orcidBaseUrl: origin(process.env.ORCID_BASE_URL || `http://127.0.0.1:${fakePort}`),
  };
}

const noSession = { auth: { persistSession: false, autoRefreshToken: false } } as const;

/** Service-role client: bypasses RLS. Test setup and assertions only. */
export function adminClient(): SupabaseClient {
  const env = e2eEnv();
  return createClient(env.supabaseUrl, env.serviceRoleKey, noSession);
}

/** Anonymous client: the `anon` role, as a visitor without a session. */
export function anonClient(): SupabaseClient {
  const env = e2eEnv();
  return createClient(env.supabaseUrl, env.anonKey, noSession);
}

/** Sign in with e-mail and password; the returned client acts as that user (role `authenticated`). */
export async function signInAs(
  credentials: Credentials,
): Promise<{ client: SupabaseClient; session: Session }> {
  const client = anonClient();
  const { data, error } = await client.auth.signInWithPassword(credentials);
  if (error || !data.session) {
    throw new Error(`Sign-in failed for ${credentials.email}: ${error?.message ?? "no session"}`);
  }
  return { client, session: data.session };
}

/**
 * The session cookies of a signed-in user, in the exact format (names, chunking, encoding) the
 * panel's @supabase/ssr server client reads.
 */
export async function sessionCookies(
  credentials: Credentials,
): Promise<{ name: string; value: string }[]> {
  const env = e2eEnv();
  const captured = new Map<string, string>();
  const ssr = createServerClient(env.supabaseUrl, env.anonKey, {
    cookies: {
      getAll: () => [],
      setAll: (cookies) => {
        for (const cookie of cookies) captured.set(cookie.name, cookie.value);
      },
    },
  });
  const { error } = await ssr.auth.signInWithPassword(credentials);
  if (error) throw new Error(`Browser sign-in failed for ${credentials.email}: ${error.message}`);
  if (captured.size === 0) throw new Error("The SSR client wrote no session cookie");
  return [...captured].map(([name, value]) => ({ name, value }));
}

/** Sign in and add the session cookies to a browser context, so a page starts signed in. */
export async function signInBrowser(
  context: BrowserContext,
  credentials: Credentials,
): Promise<string[]> {
  const cookies = await sessionCookies(credentials);
  await context.addCookies(
    cookies.map((cookie) => ({
      ...cookie,
      url: e2eEnv().siteUrl,
      httpOnly: false,
      sameSite: "Lax" as const,
    })),
  );
  return cookies.map((cookie) => cookie.name);
}

// Fake ORCID server control (the server runs in the global-setup process).

export async function configureFakeOrcid(patch: Record<string, unknown>): Promise<void> {
  const response = await fetch(`${e2eEnv().orcidBaseUrl}/__fake/config`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!response.ok) throw new Error(`Fake ORCID config failed: ${response.status}`);
}

export async function resetFakeOrcid(): Promise<void> {
  const response = await fetch(`${e2eEnv().orcidBaseUrl}/__fake/reset`, { method: "POST" });
  if (!response.ok) throw new Error(`Fake ORCID reset failed: ${response.status}`);
}

// Mailpit (the local e-mail testing server of the Supabase stack).

type MailpitAddress = { Name: string; Address: string };

export type MailpitSummary = {
  ID: string;
  Subject: string;
  To: MailpitAddress[];
  Created: string;
};

export type MailpitMessage = MailpitSummary & { Text: string; HTML: string };

async function mailpit<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${e2eEnv().mailpitUrl}${path}`, init);
  if (!response.ok) throw new Error(`Mailpit ${path} answered ${response.status}`);
  return (await response.json()) as T;
}

export async function mailpitVersion(): Promise<string> {
  return (await mailpit<{ Version: string }>("/api/v1/info")).Version;
}

export async function clearMailbox(): Promise<void> {
  // Mailpit answers a plain "ok", not JSON.
  const response = await fetch(`${e2eEnv().mailpitUrl}/api/v1/messages`, { method: "DELETE" });
  if (!response.ok) throw new Error(`Mailpit clear answered ${response.status}`);
}

/** Messages addressed to `address`, newest first. */
export async function mailsTo(address: string): Promise<MailpitSummary[]> {
  const query = encodeURIComponent(`to:${address}`);
  const result = await mailpit<{ messages: MailpitSummary[] | null }>(
    `/api/v1/search?query=${query}`,
  );
  return result.messages ?? [];
}

export async function readMail(id: string): Promise<MailpitMessage> {
  return mailpit<MailpitMessage>(`/api/v1/message/${encodeURIComponent(id)}`);
}

/** Poll until a mail to `address` arrives (optionally with a subject part) and return it in full. */
export async function waitForMail(
  address: string,
  options: { subjectIncludes?: string; timeoutMs?: number } = {},
): Promise<MailpitMessage> {
  const deadline = Date.now() + (options.timeoutMs ?? 15_000);
  for (;;) {
    const found = (await mailsTo(address)).find(
      (mail) => !options.subjectIncludes || mail.Subject.includes(options.subjectIncludes),
    );
    if (found) return readMail(found.ID);
    if (Date.now() > deadline) throw new Error(`No mail to ${address} within the timeout`);
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
}

/** http(s) links in a mail body, in order. */
export function linksIn(mail: MailpitMessage): string[] {
  return [...(mail.Text || mail.HTML).matchAll(/https?:\/\/[^\s"'<>)\]]+/g)].map((match) => match[0]);
}
