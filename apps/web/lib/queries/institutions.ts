import type { SupabaseClient } from "@supabase/supabase-js";

import type { Frequency } from "@/lib/types";

export type InstitutionSearchJobStatus =
  | "queued"
  | "claimed"
  | "deferred"
  | "done"
  | "failed"
  | "check_failed";

export interface InstitutionCandidate {
  jobId: string;
  rank: number | null;
  rorId: string;
  name: string;
  country: string | null;
  parentRorId: string | null;
}

export interface InstitutionSearchState {
  jobId: string;
  status: InstitutionSearchJobStatus;
  /** True while the engine has not yet finished writing candidates for this job. */
  isOpen: boolean;
  reason: string | null;
  earliestRunAt: string | null;
  queryName: string | null;
  queryRorId: string | null;
  candidates: InstitutionCandidate[];
}

export interface SubunitAuthorMatch {
  openalexAuthorId: string;
  authorName: string;
  matchingWorks: number;
  evidence: string[];
}

export interface SubunitApprovalRecord {
  decision: "approved" | "rejected";
  decidedBy: string;
  decidedAt: string;
}

export interface SubunitResolveJob {
  id: string;
  status: InstitutionSearchJobStatus;
  reason: string | null;
  earliestRunAt: string | null;
}

export interface SubunitApprovalData {
  target: {
    id: string;
    identifier: string;
    rorId: string | null;
    parentRorId: string | null;
    active: boolean;
    linkFrequency: Frequency;
    codeFrequency: Frequency;
    createdAt: string;
  };
  authors: SubunitAuthorMatch[];
  approval: SubunitApprovalRecord | null;
  latestResolveJob: SubunitResolveJob | null;
}

type RawJobRow = {
  id: string;
  kind: string;
  status: string;
  reason: string | null;
  earliest_run_at: string | null;
  payload: unknown;
};

type RawCandidateRow = {
  job_id: string;
  rank: number | null;
  ror_id: string;
  name: string | null;
  country: string | null;
  parent_ror_id: string | null;
};

type RawSubunitTargetRow = {
  id: string;
  identifier: string;
  ror_id: string | null;
  subunit_selection: unknown;
  active: boolean;
  link_frequency: string;
  code_frequency: string;
  created_at: string;
};

type RawAuthorMatchRow = {
  openalex_author_id: string;
  author_name: string | null;
  matching_works: number | null;
  evidence: unknown;
};

type RawApprovalRow = {
  decision: string;
  decided_by: string;
  decided_at: string;
};

const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const JOB_STATUSES: readonly InstitutionSearchJobStatus[] = [
  "queued",
  "claimed",
  "deferred",
  "done",
  "failed",
  "check_failed",
];

const OPEN_STATUSES: readonly InstitutionSearchJobStatus[] = ["queued", "claimed", "deferred"];

const FREQUENCIES: readonly Frequency[] = ["daily", "weekly", "monthly", "quarterly"];

export function isUuid(value: string): boolean {
  return UUID_PATTERN.test(value.trim());
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value.trim() : null;
}

function asJobStatus(value: string): InstitutionSearchJobStatus | null {
  return (JOB_STATUSES as readonly string[]).includes(value)
    ? (value as InstitutionSearchJobStatus)
    : null;
}

function asFrequency(value: string, fallback: Frequency): Frequency {
  return (FREQUENCIES as readonly string[]).includes(value) ? (value as Frequency) : fallback;
}

function extractParentRorId(selection: unknown): string | null {
  const direct = nonEmptyString(selection);
  if (direct) return direct;
  if (isRecord(selection)) {
    return nonEmptyString(selection.parent_ror_id) ?? nonEmptyString(selection.ror_id);
  }
  return null;
}

/** Human-readable status text for an `institution_search` job (web-panel R7.1, R7.3). */
export function institutionSearchStatusLabel(status: InstitutionSearchJobStatus): string {
  switch (status) {
    case "queued":
      return "Queued";
    case "claimed":
      return "Searching";
    case "deferred":
      return "Deferred";
    case "done":
      return "Finished";
    case "failed":
    case "check_failed":
      return "Search failed";
  }
}

/**
 * Read an `institution_search` job and the candidate rows written by the resolver to
 * `public.institution_candidates` under the signed-in user's RLS session (web-panel R7.1, R7.3, R7.9).
 */
export async function getInstitutionSearchState(
  client: SupabaseClient,
  jobId: string,
): Promise<InstitutionSearchState | null> {
  const trimmedId = jobId.trim();
  if (!isUuid(trimmedId)) return null;

  const [jobResult, candidatesResult] = await Promise.all([
    client
      .from("jobs")
      .select("id, kind, status, reason, earliest_run_at, payload")
      .eq("id", trimmedId)
      .eq("kind", "institution_search")
      .maybeSingle(),
    client
      .from("institution_candidates")
      .select("job_id, rank, ror_id, name, country, parent_ror_id")
      .eq("job_id", trimmedId)
      .order("rank", { ascending: true, nullsFirst: false })
      .order("name", { ascending: true, nullsFirst: false }),
  ]);

  if (jobResult.error || !jobResult.data) return null;
  const rawJob = jobResult.data as RawJobRow;
  const status = asJobStatus(rawJob.status);
  if (!status) return null;

  const payload = isRecord(rawJob.payload) ? rawJob.payload : null;
  const queryName = payload ? nonEmptyString(payload.name) : null;
  const queryRorId = payload ? nonEmptyString(payload.ror_id) : null;

  const rawCandidates = candidatesResult.error
    ? []
    : ((candidatesResult.data ?? []) as RawCandidateRow[]);

  const candidates: InstitutionCandidate[] = rawCandidates.map((row) => ({
    jobId: row.job_id,
    rank: typeof row.rank === "number" && Number.isFinite(row.rank) ? row.rank : null,
    rorId: row.ror_id,
    name: nonEmptyString(row.name) ?? row.ror_id,
    country: nonEmptyString(row.country),
    parentRorId: nonEmptyString(row.parent_ror_id),
  }));

  return {
    jobId: rawJob.id,
    status,
    isOpen: OPEN_STATUSES.includes(status),
    reason: rawJob.reason,
    earliestRunAt: rawJob.earliest_run_at,
    queryName,
    queryRorId,
    candidates,
  };
}

/**
 * Read a sub-unit target, the matched author list written by the resolver to
 * `public.subunit_author_matches`, and any recorded `public.subunit_approvals` decision
 * under the signed-in owner's RLS session (web-panel R7.5-R7.10).
 */
export async function getSubunitApprovalData(
  client: SupabaseClient,
  targetId: string,
  userId: string,
): Promise<SubunitApprovalData | null> {
  const trimmedId = targetId.trim();
  if (!isUuid(trimmedId)) return null;

  const { data: targetRow, error: targetError } = await client
    .from("targets")
    .select(
      "id, identifier, ror_id, subunit_selection, active, link_frequency, code_frequency, created_at",
    )
    .eq("id", trimmedId)
    .eq("owner_id", userId)
    .eq("type", "sub_unit")
    .maybeSingle();

  if (targetError || !targetRow) return null;
  const rawTarget = targetRow as RawSubunitTargetRow;

  const [authorsResult, approvalResult, jobResult] = await Promise.all([
    client
      .from("subunit_author_matches")
      .select("openalex_author_id, author_name, matching_works, evidence")
      .eq("target_id", trimmedId)
      .order("matching_works", { ascending: false, nullsFirst: false })
      .order("author_name", { ascending: true, nullsFirst: false }),
    client
      .from("subunit_approvals")
      .select("decision, decided_by, decided_at")
      .eq("target_id", trimmedId)
      .maybeSingle(),
    client
      .from("jobs")
      .select("id, kind, status, reason, earliest_run_at, payload")
      .eq("target_id", trimmedId)
      .eq("kind", "resolve_target")
      .order("created_at", { ascending: false })
      .limit(1)
      .maybeSingle(),
  ]);

  const rawAuthors = authorsResult.error
    ? []
    : ((authorsResult.data ?? []) as RawAuthorMatchRow[]);

  const authors: SubunitAuthorMatch[] = rawAuthors.map((row) => ({
    openalexAuthorId: row.openalex_author_id,
    authorName: nonEmptyString(row.author_name) ?? row.openalex_author_id,
    matchingWorks:
      typeof row.matching_works === "number" && Number.isFinite(row.matching_works)
        ? row.matching_works
        : 0,
    evidence: Array.isArray(row.evidence)
      ? row.evidence.filter((item): item is string => typeof item === "string" && item.trim() !== "")
      : [],
  }));

  let approval: SubunitApprovalRecord | null = null;
  if (!approvalResult.error && approvalResult.data) {
    const rawApproval = approvalResult.data as RawApprovalRow;
    if (rawApproval.decision === "approved" || rawApproval.decision === "rejected") {
      approval = {
        decision: rawApproval.decision,
        decidedBy: rawApproval.decided_by,
        decidedAt: rawApproval.decided_at,
      };
    }
  }

  let latestResolveJob: SubunitResolveJob | null = null;
  if (!jobResult.error && jobResult.data) {
    const rawJob = jobResult.data as RawJobRow;
    const status = asJobStatus(rawJob.status);
    if (status) {
      latestResolveJob = {
        id: rawJob.id,
        status,
        reason: rawJob.reason,
        earliestRunAt: rawJob.earliest_run_at,
      };
    }
  }

  return {
    target: {
      id: rawTarget.id,
      identifier: rawTarget.identifier,
      rorId: nonEmptyString(rawTarget.ror_id),
      parentRorId: extractParentRorId(rawTarget.subunit_selection),
      active: rawTarget.active,
      linkFrequency: asFrequency(rawTarget.link_frequency, "weekly"),
      codeFrequency: asFrequency(rawTarget.code_frequency, "monthly"),
      createdAt: rawTarget.created_at,
    },
    authors,
    approval,
    latestResolveJob,
  };
}
