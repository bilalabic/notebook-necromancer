import "server-only";

// Server-only signed Storage URLs for private buckets `main` and `reports` (web-panel design.md,
// Report, Run timeline, Decision 5; R5.3, R11.9, R12.2, R13.8).
// Every caller MUST prove access via a user-session RLS read before calling these helpers; keys
// are checked against strict run-scoped prefixes so fix bundles, intake code and snapshots in
// `main` are never signed.
import type { SupabaseClient } from "@supabase/supabase-js";

import { serverEnv } from "@/lib/env";
import { tailLogText } from "@/lib/queries/run";
import {
  checkLogKey,
  checkPdfKey,
  checkResurrectionKey,
  checkStorageKey,
  isUuid,
  type KeyCheckResult,
  type SignedKeyKind,
  type StorageBucket,
} from "@/lib/signed-url-keys";
import { createAdminClient } from "@/lib/supabase/admin";
import { createClient } from "@/lib/supabase/server";

export {
  checkLogKey,
  checkPdfKey,
  checkResurrectionKey,
  checkStorageKey,
  isUuid,
  type KeyCheckResult,
  type SignedKeyKind,
  type StorageBucket,
};

export type SignedUrlResult =
  | { ok: true; url: string; bucket: StorageBucket; key: string }
  | { ok: false; reason: string };

/** Validate the key prefix and bucket, then sign a short-lived Storage URL with the admin client. */
export async function createCheckedSignedUrl(params: {
  kind: SignedKeyKind;
  runId: string;
  key: string | null | undefined;
  bucket?: string | null;
  ttlS?: number;
}): Promise<SignedUrlResult> {
  const checked = checkStorageKey(params);
  if (!checked.ok) {
    console.warn(
      `[signed-urls] refused signing ${params.kind} key for run ${params.runId}: ${checked.reason}`,
    );
    return checked;
  }

  const ttlS = params.ttlS ?? serverEnv().pdfLinkTtlS;
  const admin = createAdminClient();
  const { data, error } = await admin.storage
    .from(checked.bucket)
    .createSignedUrl(checked.key, ttlS);
  if (error || !data?.signedUrl) {
    console.warn(
      `[signed-urls] storage signing failed for ${params.kind} in ${checked.bucket}: ${error?.message ?? "no url"}`,
    );
    return { ok: false, reason: "storage_sign_failed" };
  }

  return { ok: true, url: data.signedUrl, bucket: checked.bucket, key: checked.key };
}

/** Sign a report PDF under `reports/<run_id>/` in the private `reports` bucket (R12.2). */
export async function signPdfUrl(
  runId: string,
  pdfKey: string | null | undefined,
): Promise<SignedUrlResult> {
  return createCheckedSignedUrl({ kind: "pdf", runId, bucket: "reports", key: pdfKey });
}

/** Sign a resurrection spec document under `resurrection/<run_id>/` in `reports` (R11.9). */
export async function signResurrectionUrl(
  runId: string,
  docKey: string | null | undefined,
): Promise<SignedUrlResult> {
  return createCheckedSignedUrl({ kind: "resurrection", runId, bucket: "reports", key: docKey });
}

/** Sign a stage log under `logs/<run_id>/` in the recorded store (`main` or `reports`, R13.8). */
export async function signCheckedLogUrl(
  runId: string,
  logStore: string | null | undefined,
  logKey: string | null | undefined,
): Promise<SignedUrlResult> {
  return createCheckedSignedUrl({ kind: "log", runId, bucket: logStore, key: logKey });
}

export type SignLogUrlResult =
  | { status: "ok"; url: string; bucket: StorageBucket; key: string }
  | { status: "not_found" }
  | { status: "deleted" }
  | { status: "unavailable"; reason: string };

type StageLogRow = {
  id: string;
  run_id: string;
  log_store: string | null;
  log_key: string | null;
};

/**
 * Resolve and sign a stage log URL (web-panel design.md, Run timeline and stage logs; R13.8):
 * 1. Reads `run_stages (id, run_id, log_store, log_key)` for `stageId` using the user's RLS session.
 *    No row -> `not_found` (404).
 * 2. Refuses if `row.run_id !== runId` (logged -> `unavailable`).
 * 3. `log_key === null` -> `deleted` ("log deleted").
 * 4. Validates `log_store` (`main` or `reports`) and strict `logs/<run_id>/` prefix with no traversal,
 *    logging refusals (`unavailable`), then signs with the admin client for `PANEL_PDF_LINK_TTL_S`.
 */
export async function signLogUrl(
  runId: string,
  stageId: string,
  client?: SupabaseClient,
): Promise<SignLogUrlResult> {
  if (!isUuid(runId) || !isUuid(stageId)) {
    return { status: "not_found" };
  }

  const supabase = client ?? (await createClient());
  const { data, error } = await supabase
    .from("run_stages")
    .select("id, run_id, log_store, log_key")
    .eq("id", stageId)
    .maybeSingle();

  if (error || !data) {
    return { status: "not_found" };
  }

  const row = data as StageLogRow;
  if (row.run_id !== runId) {
    console.warn(
      `[signed-urls] refused signing log for stage ${stageId}: run_id_mismatch (expected ${runId})`,
    );
    return { status: "unavailable", reason: "run_id_mismatch" };
  }

  if (row.log_key === null) {
    return { status: "deleted" };
  }

  const signed = await signCheckedLogUrl(runId, row.log_store, row.log_key);
  if (!signed.ok) {
    return { status: "unavailable", reason: signed.reason };
  }

  return { status: "ok", url: signed.url, bucket: signed.bucket, key: signed.key };
}

export type StageLogTailResult =
  | { status: "ok"; tail: string; totalLines: number; truncated: boolean }
  | { status: "not_found"; tail: null; totalLines: 0; truncated: false }
  | { status: "deleted"; tail: null; totalLines: 0; truncated: false }
  | { status: "unavailable"; tail: null; totalLines: 0; truncated: false };

/**
 * Fetch the last `PANEL_TIMELINE_LOG_LINES` lines of a stage log server-side through `signLogUrl`.
 * Never exposes the signed Storage URL to the caller.
 */
export async function fetchStageLogTail(
  runId: string,
  stageId: string,
  options: { client?: SupabaseClient; maxLines?: number } = {},
): Promise<StageLogTailResult> {
  const signed = await signLogUrl(runId, stageId, options.client);
  if (signed.status !== "ok") {
    return { status: signed.status, tail: null, totalLines: 0, truncated: false };
  }

  const maxLines = options.maxLines ?? serverEnv().timelineLogLines;
  try {
    const response = await fetch(signed.url, { cache: "no-store" });
    if (!response.ok) {
      console.warn(
        `[signed-urls] failed fetching log tail for stage ${stageId}: HTTP ${response.status}`,
      );
      return { status: "unavailable", tail: null, totalLines: 0, truncated: false };
    }
    const raw = await response.text();
    const tailed = tailLogText(raw, maxLines);
    return {
      status: "ok",
      tail: tailed.text,
      totalLines: tailed.totalLines,
      truncated: tailed.truncated,
    };
  } catch (err) {
    console.warn(
      `[signed-urls] error fetching log tail for stage ${stageId}: ${err instanceof Error ? err.message : "unknown"}`,
    );
    return { status: "unavailable", tail: null, totalLines: 0, truncated: false };
  }
}
