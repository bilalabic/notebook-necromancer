import "server-only";

// Server-only signed Storage URLs for private buckets `main` and `reports` (web-panel design.md,
// Report, Run timeline, Decision 5; R5.3, R11.9, R12.2, R13.8).
// Every caller MUST prove access via a user-session RLS read before calling these helpers; keys
// are checked against strict run-scoped prefixes so fix bundles, intake code and snapshots in
// `main` are never signed.
import { serverEnv } from "@/lib/env";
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
