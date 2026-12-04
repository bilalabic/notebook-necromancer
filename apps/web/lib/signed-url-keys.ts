// Pure key-prefix and bucket checks for private Storage signing (web-panel design.md, Decision 5;
// R12.2, R13.8). Kept separate from lib/signed-urls.ts (which starts with `import "server-only"`)
// so the Playwright unit project can test every prefix check without the Next.js server-only shim.

export type StorageBucket = "main" | "reports";
export type SignedKeyKind = "pdf" | "resurrection" | "log";

export type KeyCheckResult =
  | { ok: true; bucket: StorageBucket; key: string }
  | { ok: false; reason: string };

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
const ENCODED_TRAVERSAL_RE = /%(?:2e|2f|5c|00)/i;

const PREFIX_FOR_KIND: Record<SignedKeyKind, string> = {
  pdf: "reports",
  resurrection: "resurrection",
  log: "logs",
};

const ALLOWED_BUCKETS: Record<SignedKeyKind, readonly StorageBucket[]> = {
  pdf: ["reports"],
  resurrection: ["reports"],
  log: ["main", "reports"],
};

export function isUuid(value: string | null | undefined): value is string {
  return typeof value === "string" && UUID_RE.test(value);
}

function isAllowedBucket(kind: SignedKeyKind, bucket: string | null | undefined): bucket is StorageBucket {
  if (!bucket) return false;
  return (ALLOWED_BUCKETS[kind] as readonly string[]).includes(bucket);
}

/**
 * Validate that `key` belongs strictly inside the allowed prefix for `(kind, runId)` in an
 * allowed private bucket, with no traversal segments, backslashes, control characters, query
 * strings or encoded separators.
 */
export function checkStorageKey(params: {
  kind: SignedKeyKind;
  runId: string;
  key: string | null | undefined;
  bucket?: string | null;
}): KeyCheckResult {
  const { kind, runId, key } = params;
  const bucket = params.bucket ?? (kind === "log" ? null : "reports");

  if (!isUuid(runId)) {
    return { ok: false, reason: "invalid_run_id" };
  }
  if (!isAllowedBucket(kind, bucket)) {
    return { ok: false, reason: "disallowed_bucket" };
  }
  if (typeof key !== "string" || key.length === 0) {
    return { ok: false, reason: "missing_key" };
  }
  if (
    key.startsWith("/") ||
    key.includes("\\") ||
    key.includes("?") ||
    key.includes("#") ||
    CONTROL_CHAR_RE.test(key) ||
    ENCODED_TRAVERSAL_RE.test(key)
  ) {
    return { ok: false, reason: "unsafe_key_characters" };
  }

  const expectedPrefix = `${PREFIX_FOR_KIND[kind]}/${runId}/`;
  if (!key.startsWith(expectedPrefix)) {
    return { ok: false, reason: "prefix_mismatch" };
  }

  const remainder = key.slice(expectedPrefix.length);
  if (remainder.length === 0) {
    return { ok: false, reason: "empty_filename" };
  }

  const segments = key.split("/");
  for (const segment of segments) {
    if (segment === "" || segment === "." || segment === "..") {
      return { ok: false, reason: "path_traversal" };
    }
  }

  return { ok: true, bucket, key };
}

export function checkPdfKey(runId: string, key: string | null | undefined): KeyCheckResult {
  return checkStorageKey({ kind: "pdf", runId, bucket: "reports", key });
}

export function checkResurrectionKey(runId: string, key: string | null | undefined): KeyCheckResult {
  return checkStorageKey({ kind: "resurrection", runId, bucket: "reports", key });
}

export function checkLogKey(
  runId: string,
  store: string | null | undefined,
  key: string | null | undefined,
): KeyCheckResult {
  return checkStorageKey({ kind: "log", runId, bucket: store, key });
}
