import "server-only";

// Server-side ORCID OAuth flow and Supabase session issuance (web-panel design.md, Sign-in;
// R2.3, R2.4, R2.7, R3.1-R3.3, R10.10).
//
// The ORCID client secret is read only here via serverEnv() and never sent to the browser.
// users.orcid and users.sign_in_method are written only through the service-role admin client.
import { randomBytes, timingSafeEqual } from "node:crypto";

import type { SupabaseClient } from "@supabase/supabase-js";

import { serverEnv, siteUrl } from "@/lib/env";
import { orcidChecksumOk } from "@/lib/inputs";
import { createAdminClient } from "@/lib/supabase/admin";

export const ORCID_STATE_COOKIE = "necro_orcid_state";
export const NEXT_PATH_COOKIE = "necro_next";
export const ORCID_STATE_TTL_S = 600;
export const ORCID_SCOPE = "/authenticate";
export const ORCID_CALLBACK_PATH = "/auth/orcid/callback";
export const DEFAULT_SIGN_IN_NEXT = "/explore";
export const DEFAULT_LINK_NEXT = "/settings/account";

const ORCID_ID_RE = /^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$/;
const TOKEN_TIMEOUT_MS = 15_000;

function hasControlChar(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
}

export type OrcidFlowMode = "sign-in" | "link";

export interface OrcidStatePayload {
  state: string;
  mode: OrcidFlowMode;
  next: string;
}

export interface OrcidTokenResult {
  orcid: string;
  name: string | null;
}

export type OrcidErrorCode =
  | "state_mismatch"
  | "authorize_denied"
  | "missing_code"
  | "token_exchange_failed"
  | "invalid_orcid"
  | "account_error"
  | "not_signed_in"
  | "orcid_conflict";

export class OrcidError extends Error {
  readonly code: OrcidErrorCode;

  constructor(code: OrcidErrorCode, message: string) {
    super(message);
    this.name = "OrcidError";
    this.code = code;
  }
}

export interface OrcidStateCookieOptions {
  httpOnly: true;
  sameSite: "lax";
  secure: boolean;
  path: string;
  maxAge: number;
}

/**
 * Restrict post-auth redirects to single-leading-slash relative paths on this origin, rejecting
 * protocol-relative URLs, backslashes, control characters and auth endpoints that would loop.
 */
export function sanitizeNextPath(raw: string | null | undefined, fallback: string): string {
  if (!raw || raw !== raw.trim() || hasControlChar(raw)) {
    return fallback;
  }
  if (!raw.startsWith("/") || raw.startsWith("//") || raw.includes("\\")) {
    return fallback;
  }
  let parsed: URL;
  try {
    parsed = new URL(raw, "http://placeholder.invalid");
  } catch {
    return fallback;
  }
  if (parsed.origin !== "http://placeholder.invalid") {
    return fallback;
  }
  if (
    parsed.pathname === "/sign-in" ||
    parsed.pathname.startsWith("/sign-in/") ||
    parsed.pathname === "/auth" ||
    parsed.pathname.startsWith("/auth/")
  ) {
    return fallback;
  }
  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}

export function parseOrcidMode(raw: string | null | undefined): OrcidFlowMode {
  return raw === "link" ? "link" : "sign-in";
}

export function orcidCallbackUrl(): string {
  return `${siteUrl()}${ORCID_CALLBACK_PATH}`;
}

export function orcidStateCookieOptions(maxAge = ORCID_STATE_TTL_S): OrcidStateCookieOptions {
  let secure = false;
  try {
    secure = new URL(siteUrl()).protocol === "https:";
  } catch {
    secure = false;
  }
  return {
    httpOnly: true,
    sameSite: "lax",
    secure,
    path: "/auth/orcid",
    maxAge,
  };
}

/** Create a random OAuth state token and its HttpOnly cookie encoding. */
export function createOrcidState(
  mode: OrcidFlowMode,
  next: string,
): { state: string; cookieValue: string } {
  const state = randomBytes(32).toString("base64url");
  const fallback = mode === "link" ? DEFAULT_LINK_NEXT : DEFAULT_SIGN_IN_NEXT;
  const payload: OrcidStatePayload = {
    state,
    mode,
    next: sanitizeNextPath(next, fallback),
  };
  const cookieValue = Buffer.from(JSON.stringify(payload), "utf8").toString("base64url");
  return { state, cookieValue };
}

export function parseOrcidStateCookie(raw: string | undefined): OrcidStatePayload | null {
  if (!raw || raw.trim() === "") return null;
  try {
    const decoded = Buffer.from(raw, "base64url").toString("utf8");
    const parsed: unknown = JSON.parse(decoded);
    if (typeof parsed !== "object" || parsed === null) return null;
    const record = parsed as Record<string, unknown>;
    if (typeof record.state !== "string" || record.state.length < 16) return null;
    if (record.mode !== "sign-in" && record.mode !== "link") return null;
    if (typeof record.next !== "string") return null;
    const fallback = record.mode === "link" ? DEFAULT_LINK_NEXT : DEFAULT_SIGN_IN_NEXT;
    return {
      state: record.state,
      mode: record.mode,
      next: sanitizeNextPath(record.next, fallback),
    };
  } catch {
    return null;
  }
}

/** Constant-time state check against the stored HttpOnly cookie. */
export function verifyOrcidState(
  payload: OrcidStatePayload | null,
  queryState: string | null,
): payload is OrcidStatePayload {
  if (!payload || !queryState) return false;
  const expected = Buffer.from(payload.state, "utf8");
  const actual = Buffer.from(queryState, "utf8");
  if (expected.length !== actual.length) return false;
  return timingSafeEqual(expected, actual);
}

/** Build the ORCID `/oauth/authorize` redirect URL (never carries the client secret). */
export function buildOrcidAuthorizeUrl(state: string): string {
  const env = serverEnv();
  const url = new URL(`${env.orcidBaseUrl}/oauth/authorize`);
  url.searchParams.set("client_id", env.orcidClientId);
  url.searchParams.set("response_type", "code");
  url.searchParams.set("scope", ORCID_SCOPE);
  url.searchParams.set("redirect_uri", orcidCallbackUrl());
  url.searchParams.set("state", state);
  return url.toString();
}

/** Non-deliverable placeholder address for accounts created directly via ORCID (R2.4, Decisions 1). */
export function placeholderEmailForOrcid(orcid: string): string {
  return `orcid-${orcid.toLowerCase()}@orcid.invalid`;
}

/** Validate the canonical ORCID iD format and ISO 7064 11,2 check character. */
export function normalizeVerifiedOrcid(raw: unknown): string {
  if (typeof raw !== "string") {
    throw new OrcidError("invalid_orcid", "ORCID token response did not include an iD");
  }
  const normalized = raw.trim().toUpperCase();
  if (!ORCID_ID_RE.test(normalized) || !orcidChecksumOk(normalized)) {
    throw new OrcidError("invalid_orcid", "ORCID token response contained an invalid iD");
  }
  return normalized;
}

/** Exchange an authorization code with ORCID on the server and return the verified iD. */
export async function exchangeOrcidCode(code: string): Promise<OrcidTokenResult> {
  const env = serverEnv();
  const body = new URLSearchParams({
    client_id: env.orcidClientId,
    client_secret: env.orcidClientSecret,
    grant_type: "authorization_code",
    code,
    redirect_uri: orcidCallbackUrl(),
  });

  let response: Response;
  try {
    response = await fetch(`${env.orcidBaseUrl}/oauth/token`, {
      method: "POST",
      headers: {
        accept: "application/json",
        "content-type": "application/x-www-form-urlencoded",
      },
      body,
      cache: "no-store",
      signal: AbortSignal.timeout(TOKEN_TIMEOUT_MS),
    });
  } catch (error) {
    const reason = error instanceof Error ? error.message : "network error";
    throw new OrcidError("token_exchange_failed", `ORCID token request failed: ${reason}`);
  }

  if (!response.ok) {
    throw new OrcidError(
      "token_exchange_failed",
      `ORCID token endpoint returned HTTP ${response.status}`,
    );
  }

  let data: unknown;
  try {
    data = await response.json();
  } catch {
    throw new OrcidError("token_exchange_failed", "ORCID token response was not valid JSON");
  }

  if (typeof data !== "object" || data === null) {
    throw new OrcidError("token_exchange_failed", "ORCID token response was empty");
  }

  const record = data as Record<string, unknown>;
  const orcid = normalizeVerifiedOrcid(record.orcid);
  const name =
    typeof record.name === "string" && record.name.trim() !== "" ? record.name.trim() : null;
  return { orcid, name };
}

async function loadExistingOrcidAccount(
  admin: SupabaseClient,
  orcid: string,
): Promise<{ userId: string; email: string } | null> {
  const { data: existing, error: lookupError } = await admin
    .from("users")
    .select("id")
    .eq("orcid", orcid)
    .maybeSingle();

  if (lookupError) {
    throw new OrcidError("account_error", `Looking up ORCID user failed: ${lookupError.message}`);
  }
  if (!existing) return null;

  const userId = existing.id as string;
  const { data: authData, error: authError } = await admin.auth.admin.getUserById(userId);
  if (authError || !authData.user?.email) {
    throw new OrcidError(
      "account_error",
      `Loading auth account for ORCID user failed: ${authError?.message ?? "missing email"}`,
    );
  }
  return { userId, email: authData.user.email };
}

/**
 * Find the account linked to `orcid`, or create a new Supabase Auth user with the non-deliverable
 * `orcid-<iD>@orcid.invalid` address and write `users.orcid` and `users.sign_in_method = 'orcid'`
 * through the service-role client (R2.3, R2.4, R10.10).
 */
export async function findOrCreateOrcidAccount(
  orcid: string,
  name: string | null,
): Promise<{ userId: string; email: string }> {
  const admin = createAdminClient();
  const existing = await loadExistingOrcidAccount(admin, orcid);
  if (existing) return existing;

  const placeholderEmail = placeholderEmailForOrcid(orcid);
  const { data: created, error: createError } = await admin.auth.admin.createUser({
    email: placeholderEmail,
    email_confirm: true,
    app_metadata: { provider: "orcid", providers: ["orcid"] },
    user_metadata: name ? { full_name: name, orcid } : { orcid },
  });

  if (createError || !created.user) {
    // Handle a concurrent first sign-in for the same ORCID iD cleanly.
    const raced = await loadExistingOrcidAccount(admin, orcid);
    if (raced) return raced;
    throw new OrcidError(
      "account_error",
      `Creating ORCID auth user failed: ${createError?.message ?? "no user returned"}`,
    );
  }

  const userId = created.user.id;
  const { data: updated, error: updateError } = await admin
    .from("users")
    .update({ orcid, sign_in_method: "orcid" })
    .eq("id", userId)
    .select("id")
    .maybeSingle();

  if (updateError || !updated) {
    await admin.auth.admin.deleteUser(userId);
    if (updateError?.code === "23505") {
      const raced = await loadExistingOrcidAccount(admin, orcid);
      if (raced) return raced;
    }
    throw new OrcidError(
      "account_error",
      `Writing ORCID user row failed: ${updateError?.message ?? "user row missing"}`,
    );
  }

  return { userId, email: created.user.email ?? placeholderEmail };
}

/**
 * Issue a Supabase Auth session for `(userId, email)` without sending any email: generate a
 * magiclink token hash with the admin client and verify it on the request's SSR server client so
 * the session cookies are written to the response (design.md, Sign-in; Decisions 1).
 */
export async function issueSupabaseSession(
  supabase: SupabaseClient,
  userId: string,
  email: string,
): Promise<void> {
  const admin = createAdminClient();
  const { data: linkData, error: linkError } = await admin.auth.admin.generateLink({
    type: "magiclink",
    email,
  });

  if (linkError || !linkData.properties?.hashed_token) {
    throw new OrcidError(
      "account_error",
      `Generating session link failed: ${linkError?.message ?? "missing hashed token"}`,
    );
  }

  const { data: verified, error: verifyError } = await supabase.auth.verifyOtp({
    token_hash: linkData.properties.hashed_token,
    type: "magiclink",
  });

  const sessionUser = verified.user ?? verified.session?.user;
  if (verifyError || !verified.session || !sessionUser || sessionUser.id !== userId) {
    throw new OrcidError(
      "account_error",
      `Verifying session token failed: ${verifyError?.message ?? "session mismatch"}`,
    );
  }
}

/**
 * Link a verified ORCID iD to an already signed-in user through the admin client (R3.1-R3.3).
 * Preserves the account's original `sign_in_method`.
 */
export async function linkOrcidToUser(userId: string, orcid: string): Promise<void> {
  const admin = createAdminClient();
  const { data, error } = await admin
    .from("users")
    .update({ orcid })
    .eq("id", userId)
    .select("id")
    .maybeSingle();

  if (error) {
    if (error.code === "23505") {
      throw new OrcidError("orcid_conflict", "This ORCID iD is linked to another account");
    }
    throw new OrcidError("account_error", `Linking ORCID failed: ${error.message}`);
  }
  if (!data) {
    throw new OrcidError("account_error", "User row not found while linking ORCID");
  }
}
