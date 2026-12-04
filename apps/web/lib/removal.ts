import "server-only";

import { createHmac } from "node:crypto";

import { serverEnv } from "@/lib/env";
import { createAdminClient } from "@/lib/supabase/admin";

/**
 * Server-only removal request helpers (web-panel R10.4, R10.5, R10.9, R10.10; Decision 3).
 *
 * The client IP is hashed with HMAC-SHA256 using `REMOVAL_IP_SALT` and never leaves the server.
 * `public.request_removal` is executable only by `service_role`, so only the server's verified
 * session user ID and verified `users.orcid` decide `accepted_author`.
 */

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const MAX_EMAIL_LENGTH = 320;

export type RemovalSubmissionResult =
  | { status: "accepted_author" }
  | { status: "pending" }
  | { status: "rate_limited" }
  | { status: "contact_required" }
  | { status: "not_found" }
  | { status: "error" };

/** Extract the originating client IP address from incoming request headers. */
export function extractClientIp(requestHeaders: Headers): string {
  const forwarded = requestHeaders.get("x-forwarded-for");
  if (forwarded) {
    const first = forwarded.split(",")[0]?.trim();
    if (first) return first.toLowerCase();
  }
  const realIp = requestHeaders.get("x-real-ip")?.trim();
  if (realIp) return realIp.toLowerCase();
  const cfIp = requestHeaders.get("cf-connecting-ip")?.trim();
  if (cfIp) return cfIp.toLowerCase();
  return "unknown";
}

/** Deterministic HMAC-SHA256 hex digest of the client IP using `REMOVAL_IP_SALT`. */
export function hashClientIp(ip: string, salt?: string): string {
  const key = salt ?? serverEnv().removalIpSalt;
  const normalized = ip.trim().toLowerCase() || "unknown";
  return createHmac("sha256", key).update(normalized).digest("hex");
}

/** Validate and trim a contact e-mail address; returns `null` when missing or malformed. */
export function normalizeContactEmail(value: string | null | undefined): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (trimmed === "" || trimmed.length > MAX_EMAIL_LENGTH) return null;
  return EMAIL_PATTERN.test(trimmed) ? trimmed : null;
}

/**
 * Return true when the signed-in user has a verified `users.orcid` matching an `authorships` row
 * of `paperId`. Returns only a boolean so no ORCID or author metadata is leaked to the browser.
 */
export async function isVerifiedAuthorForPaper(paperId: string, userId: string): Promise<boolean> {
  const admin = createAdminClient();
  const { data: userRow, error: userError } = await admin
    .from("users")
    .select("orcid")
    .eq("id", userId)
    .maybeSingle<{ orcid: string | null }>();

  if (userError || !userRow?.orcid) {
    return false;
  }

  const { data: matches, error: matchError } = await admin
    .from("authorships")
    .select("orcid")
    .eq("paper_id", paperId)
    .eq("orcid", userRow.orcid)
    .limit(1);

  if (matchError) {
    return false;
  }
  return Array.isArray(matches) && matches.length > 0;
}

function utcDayStartIso(now: Date = new Date()): string {
  return new Date(
    Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 0, 0, 0, 0),
  ).toISOString();
}

/**
 * Submit a removal request through `public.request_removal` using the server-only admin client.
 * `requesterUserId` must come exclusively from the server session (never from client input).
 */
export async function submitRemovalRequest(input: {
  paperId: string;
  requesterUserId: string | null;
  contactEmail: string | null;
  ip: string;
}): Promise<RemovalSubmissionResult> {
  const admin = createAdminClient();
  const ipHash = hashClientIp(input.ip);

  // Enforce `PANEL_REMOVAL_REQUESTS_PER_DAY` for unsigned requests ahead of calling the RPC
  // (the SQL function also enforces the daily limit atomically).
  if (input.requesterUserId === null) {
    const limit = serverEnv().removalRequestsPerDay;
    const { count, error: countError } = await admin
      .from("removal_requests")
      .select("id", { count: "exact", head: true })
      .is("requester_user_id", null)
      .eq("ip_hash", ipHash)
      .gte("created_at", utcDayStartIso());

    if (!countError && typeof count === "number" && count >= limit) {
      return { status: "rate_limited" };
    }
  }

  // `web-panel/design.md` defines `request_removal(p, requester, contact, ip_hash)`; fall back
  // only on PostgREST parameter-name mismatch (`PGRST202`).
  let result = await admin.rpc("request_removal", {
    p: input.paperId,
    requester: input.requesterUserId,
    contact: input.contactEmail,
    ip_hash: ipHash,
  });

  if (result.error?.code === "PGRST202") {
    result = await admin.rpc("request_removal", {
      p_paper_id: input.paperId,
      p_requester: input.requesterUserId,
      p_contact: input.contactEmail,
      p_ip_hash: ipHash,
    });
  }

  if (result.error) {
    if (result.error.code === "23514") {
      return { status: "contact_required" };
    }
    if (result.error.code === "22P02") {
      return { status: "not_found" };
    }
    return { status: "error" };
  }

  const outcome = typeof result.data === "string" ? result.data.trim() : "";
  if (outcome === "accepted_author") return { status: "accepted_author" };
  if (outcome === "pending") return { status: "pending" };
  if (outcome === "rate_limited") return { status: "rate_limited" };
  if (outcome === "contact_required") return { status: "contact_required" };
  if (outcome === "not_found" || outcome === "not_public") return { status: "not_found" };
  return { status: "error" };
}
