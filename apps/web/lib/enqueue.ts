import type { SupabaseClient } from "@supabase/supabase-js";

/** Request source passed on every panel enqueue call (web-panel R17.6). */
export const ENQUEUE_SOURCE = "panel" as const;

/** Confidential flag passed by the panel; enqueue_job derives confidentiality server-side (R17.6). */
export const ENQUEUE_CONFIDENTIAL = false as const;

export type EnqueueKind =
  | "resolve_target"
  | "institution_search"
  | "link_pulse"
  | "code_pulse"
  | "full_replication";

export type EnqueuePayload = {
  /** Institution name expected by scheduler-events' public.enqueue_job. */
  name?: string;
  /** Alias accepted from web-panel callers and mapped to `name` for institution_search. */
  query?: string;
  ror_id?: string;
};

export type EnqueueRequest = {
  kind: EnqueueKind;
  target_id?: string;
  paper_id?: string;
  level?: 1 | 2 | 3;
  payload?: EnqueuePayload;
};

export type EnqueueQueued = {
  job_id: string;
  status: "queued";
  reason: null;
  earliest_run_at: null;
};

export type EnqueueDailyLimit = {
  job_id: string;
  status: "queued";
  reason: "daily_limit";
  earliest_run_at: string;
};

export type EnqueueRefused = {
  job_id: null;
  status: "refused";
  reason: "forbidden" | "private_key_missing" | (string & {});
  earliest_run_at: null;
};

export type EnqueueValidationError = {
  error: "validation";
  field: string;
};

export type EnqueueResult =
  | EnqueueQueued
  | EnqueueDailyLimit
  | EnqueueRefused
  | EnqueueValidationError;

/** Raised when the RPC transport fails or returns an unrecognized JSON shape. */
export class EnqueueError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "EnqueueError";
  }
}

const ISO_DATE_PREFIX = /^(\d{4}-\d{2}-\d{2})/;

/** Format an ISO timestamp or date from `earliest_run_at` as an ISO `YYYY-MM-DD` date. */
export function dailyLimitDate(earliestRunAt: string): string {
  const trimmed = earliestRunAt.trim();
  const match = ISO_DATE_PREFIX.exec(trimmed);
  if (match) return match[1];
  const parsed = Date.parse(trimmed);
  if (!Number.isNaN(parsed)) return new Date(parsed).toISOString().slice(0, 10);
  return trimmed;
}

/** Plain-language notice copy for a non-validation `EnqueueResult` (design.md, Error handling). */
export function enqueueNoticeText(
  result: EnqueueQueued | EnqueueDailyLimit | EnqueueRefused,
): { title: string; description: string } {
  if (result.status === "refused") {
    if (result.reason === "forbidden") {
      return {
        title: "Request not queued",
        description: "You can only check your own targets.",
      };
    }
    if (result.reason === "private_key_missing") {
      return {
        title: "Request not queued",
        description: "Confidential checks are not available right now; nothing was queued.",
      };
    }
    return {
      title: "Request not queued",
      description: "This request could not be queued.",
    };
  }
  if (result.reason === "daily_limit") {
    const date = dailyLimitDate(result.earliest_run_at);
    return {
      title: "Request queued",
      description: `Daily run limit reached; your request is queued and will run on ${date}.`,
    };
  }
  return {
    title: "Request queued",
    description: "Your check has been added to the queue.",
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value : null;
}

function buildPayload(kind: EnqueueKind, payload?: EnqueuePayload): Record<string, unknown> {
  if (!payload) return {};
  if (kind === "institution_search") {
    const out: Record<string, unknown> = {};
    const name = payload.name ?? payload.query;
    if (name !== undefined) out.name = name;
    if (payload.ror_id !== undefined) out.ror_id = payload.ror_id;
    return out;
  }
  const out: Record<string, unknown> = {};
  if (payload.name !== undefined) out.name = payload.name;
  if (payload.query !== undefined) out.query = payload.query;
  if (payload.ror_id !== undefined) out.ror_id = payload.ror_id;
  return out;
}

/** Map the raw jsonb payload returned by `public.enqueue_job` to a typed `EnqueueResult`. */
export function parseEnqueueResponse(raw: unknown): EnqueueResult {
  if (!isRecord(raw)) {
    throw new EnqueueError("Unexpected response from enqueue_job");
  }

  if (raw.error === "validation") {
    return {
      error: "validation",
      field: nonEmptyString(raw.field) ?? "request",
    };
  }

  if (raw.error === "forbidden") {
    return {
      job_id: null,
      status: "refused",
      reason: "forbidden",
      earliest_run_at: null,
    };
  }

  if (raw.status === "refused") {
    return {
      job_id: null,
      status: "refused",
      reason: nonEmptyString(raw.reason) ?? "refused",
      earliest_run_at: null,
    };
  }

  // Open deduplicated jobs may be `claimed` or `deferred`; normalize open jobs to `queued`.
  if (raw.status === "queued" || raw.status === "claimed" || raw.status === "deferred") {
    const jobId = nonEmptyString(raw.job_id);
    if (!jobId) {
      throw new EnqueueError("enqueue_job returned an open job without a job_id");
    }
    const earliest = nonEmptyString(raw.earliest_run_at);
    if (raw.reason === "daily_limit" && earliest) {
      return {
        job_id: jobId,
        status: "queued",
        reason: "daily_limit",
        earliest_run_at: earliest,
      };
    }
    return {
      job_id: jobId,
      status: "queued",
      reason: null,
      earliest_run_at: null,
    };
  }

  throw new EnqueueError("Unexpected response shape from enqueue_job");
}

export type EnqueueRpcError = {
  code?: string;
  message: string;
};

/** Minimal RPC interface satisfied by `SupabaseClient` and unit-test fakes. */
export type EnqueueRpcClient = {
  rpc(
    fn: string,
    args?: Record<string, unknown>,
  ): PromiseLike<{ data: unknown; error: EnqueueRpcError | null }>;
};

/**
 * Call scheduler-events' `public.enqueue_job` through the signed-in user's Supabase client.
 *
 * Always passes `p_source = 'panel'` and `p_confidential = false`: confidentiality and private-key
 * readiness are decided solely inside `enqueue_job` (web-panel R17.6).
 */
export async function enqueue(
  client: SupabaseClient | EnqueueRpcClient,
  req: EnqueueRequest,
): Promise<EnqueueResult> {
  const { data, error } = await client.rpc("enqueue_job", {
    p_kind: req.kind,
    p_target_id: req.target_id ?? null,
    p_paper_id: req.paper_id ?? null,
    p_level: req.level ?? null,
    p_source: ENQUEUE_SOURCE,
    p_confidential: ENQUEUE_CONFIDENTIAL,
    p_payload: buildPayload(req.kind, req.payload),
  });

  if (error) {
    if (error.code === "42501") {
      return {
        job_id: null,
        status: "refused",
        reason: "forbidden",
        earliest_run_at: null,
      };
    }
    throw new EnqueueError(`enqueue_job RPC failed: ${error.message}`);
  }

  return parseEnqueueResponse(data);
}
