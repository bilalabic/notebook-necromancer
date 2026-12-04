import type { SupabaseClient } from "@supabase/supabase-js";

import type { ChannelType, Frequency, TargetType } from "@/lib/types";

export type ResolveJobStatus =
  | "queued"
  | "claimed"
  | "deferred"
  | "done"
  | "failed"
  | "check_failed";

export interface UserTargetPaper {
  id: string;
  title: string;
  doi: string | null;
  arxivId: string | null;
  notebookUrl: string | null;
}

export interface UserTargetJob {
  id: string;
  status: ResolveJobStatus;
  reason: string | null;
  earliestRunAt: string | null;
  updatedAt: string;
}

export interface UserTargetItem {
  id: string;
  type: TargetType;
  identifier: string;
  notebookUrl: string | null;
  rorId: string | null;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
  channel: ChannelType;
  destinationLast4: string | null;
  active: boolean;
  createdAt: string;
  resolveJob: UserTargetJob | null;
  papers: UserTargetPaper[];
}

type RawTargetRow = {
  id: string;
  type: string;
  identifier: string;
  notebook_url: string | null;
  ror_id: string | null;
  link_frequency: string;
  code_frequency: string;
  channel: string | null;
  destination_last4: string | null;
  active: boolean;
  created_at: string;
};

type RawJobRow = {
  id: string;
  target_id: string | null;
  status: string;
  reason: string | null;
  earliest_run_at: string | null;
  updated_at: string;
};

type RawTargetPaperRow = {
  target_id: string;
  paper_id: string;
  first_seen_at: string;
};

type RawPaperRow = {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  notebook_url: string | null;
};

const TARGET_TYPES: readonly TargetType[] = ["paper", "person", "institution", "sub_unit"];
const FREQUENCIES: readonly Frequency[] = ["daily", "weekly", "monthly", "quarterly"];
const CHANNELS: readonly Exclude<ChannelType, "none">[] = ["slack", "telegram", "discord"];
const JOB_STATUSES: readonly ResolveJobStatus[] = [
  "queued",
  "claimed",
  "deferred",
  "done",
  "failed",
  "check_failed",
];

function asTargetType(value: string): TargetType {
  return (TARGET_TYPES as readonly string[]).includes(value) ? (value as TargetType) : "paper";
}

function asFrequency(value: string, fallback: Frequency): Frequency {
  return (FREQUENCIES as readonly string[]).includes(value) ? (value as Frequency) : fallback;
}

function asChannel(value: string | null): ChannelType {
  if (value && (CHANNELS as readonly string[]).includes(value)) {
    return value as Exclude<ChannelType, "none">;
  }
  return "none";
}

function asJobStatus(value: string): ResolveJobStatus | null {
  return (JOB_STATUSES as readonly string[]).includes(value) ? (value as ResolveJobStatus) : null;
}

/** Human-readable status text for a `resolve_target` job (web-panel R6.7). */
export function resolveJobStatusLabel(status: ResolveJobStatus | null): string {
  switch (status) {
    case "queued":
      return "Queued";
    case "claimed":
      return "Resolving";
    case "deferred":
      return "Deferred";
    case "done":
      return "Resolved";
    case "failed":
    case "check_failed":
      return "Check failed";
    case null:
      return "Not queued yet";
  }
}

/**
 * List the signed-in user's non-submission targets with each target's latest `resolve_target` job
 * read from `jobs` and any papers linked in `target_papers` (web-panel R6.7).
 */
export async function listUserTargets(
  client: SupabaseClient,
  userId: string,
): Promise<UserTargetItem[]> {
  const { data: targetRows, error: targetsError } = await client
    .from("targets")
    .select(
      "id, type, identifier, notebook_url, ror_id, link_frequency, code_frequency, channel, destination_last4, active, created_at",
    )
    .eq("owner_id", userId)
    .is("journal_space_id", null)
    .order("created_at", { ascending: false });

  if (targetsError) {
    throw new Error(`Could not load targets: ${targetsError.message}`);
  }

  const targets = (targetRows ?? []) as RawTargetRow[];
  if (targets.length === 0) return [];

  const targetIds = targets.map((t) => t.id);

  const [jobsResult, linksResult] = await Promise.all([
    client
      .from("jobs")
      .select("id, target_id, status, reason, earliest_run_at, updated_at")
      .eq("kind", "resolve_target")
      .in("target_id", targetIds)
      .order("created_at", { ascending: false }),
    client
      .from("target_papers")
      .select("target_id, paper_id, first_seen_at")
      .in("target_id", targetIds)
      .order("first_seen_at", { ascending: false }),
  ]);

  const latestJobByTarget = new Map<string, UserTargetJob>();
  if (!jobsResult.error) {
    for (const row of (jobsResult.data ?? []) as RawJobRow[]) {
      if (!row.target_id || latestJobByTarget.has(row.target_id)) continue;
      const status = asJobStatus(row.status);
      if (!status) continue;
      latestJobByTarget.set(row.target_id, {
        id: row.id,
        status,
        reason: row.reason,
        earliestRunAt: row.earliest_run_at,
        updatedAt: row.updated_at,
      });
    }
  }

  const paperIdsByTarget = new Map<string, string[]>();
  const uniquePaperIds = new Set<string>();
  if (!linksResult.error) {
    for (const link of (linksResult.data ?? []) as RawTargetPaperRow[]) {
      const list = paperIdsByTarget.get(link.target_id) ?? [];
      list.push(link.paper_id);
      paperIdsByTarget.set(link.target_id, list);
      uniquePaperIds.add(link.paper_id);
    }
  }

  const papersById = new Map<string, UserTargetPaper>();
  if (uniquePaperIds.size > 0) {
    const papersResult = await client
      .from("papers")
      .select("id, title, doi, arxiv_id, notebook_url")
      .in("id", [...uniquePaperIds]);
    if (!papersResult.error) {
      for (const p of (papersResult.data ?? []) as RawPaperRow[]) {
        papersById.set(p.id, {
          id: p.id,
          title: p.title,
          doi: p.doi,
          arxivId: p.arxiv_id,
          notebookUrl: p.notebook_url,
        });
      }
    }
  }

  return targets.map((t) => {
    const linkedIds = paperIdsByTarget.get(t.id) ?? [];
    const papers: UserTargetPaper[] = [];
    for (const pid of linkedIds) {
      const paper = papersById.get(pid);
      if (paper) papers.push(paper);
    }
    return {
      id: t.id,
      type: asTargetType(t.type),
      identifier: t.identifier,
      notebookUrl: t.notebook_url,
      rorId: t.ror_id,
      linkFrequency: asFrequency(t.link_frequency, "weekly"),
      codeFrequency: asFrequency(t.code_frequency, "monthly"),
      channel: asChannel(t.channel),
      destinationLast4: t.destination_last4,
      active: t.active,
      createdAt: t.created_at,
      resolveJob: latestJobByTarget.get(t.id) ?? null,
      papers,
    };
  });
}

/**
 * Return the user's verified ORCID iD when they do not yet monitor it as a Person target (R3.4).
 */
export async function getUnmonitoredLinkedOrcid(
  client: SupabaseClient,
  userId: string,
): Promise<string | null> {
  const { data: userRow, error: userError } = await client
    .from("users")
    .select("orcid")
    .eq("id", userId)
    .maybeSingle();

  if (userError || !userRow || typeof userRow.orcid !== "string" || userRow.orcid.trim() === "") {
    return null;
  }

  const orcid = userRow.orcid.trim();
  const { data: existing, error: targetError } = await client
    .from("targets")
    .select("id")
    .eq("owner_id", userId)
    .eq("type", "person")
    .eq("identifier", orcid)
    .maybeSingle();

  if (targetError || existing) return null;
  return orcid;
}
