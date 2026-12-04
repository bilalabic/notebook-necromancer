import type { SupabaseClient } from "@supabase/supabase-js";

import {
  fetchBoardPulseLines,
  fetchPaperStatuses,
  toIsoDate,
  type PaperStatusRow,
} from "@/lib/queries/pulse";
import type {
  BoardRow,
  ChannelType,
  Frequency,
  TargetType,
  VerificationLevel,
} from "@/lib/types";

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

export interface TargetPaperCheckJob {
  id: string;
  paperId: string;
  kind: "code_pulse" | "full_replication";
  requestedLevel: number | null;
  status: ResolveJobStatus;
  reason: string | null;
  earliestRunAt: string | null;
  updatedAt: string;
}

export interface TargetDetail {
  id: string;
  ownerId: string;
  isOwner: boolean;
  type: TargetType;
  identifier: string;
  notebookUrl: string | null;
  rorId: string | null;
  subUnitName: string | null;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
  channel: ChannelType;
  destinationLast4: string | null;
  active: boolean;
  createdAt: string;
  latestResolveFailedAt: string | null;
  papers: BoardRow[];
  openPaperChecks: Record<string, { criticalCells: TargetPaperCheckJob | null; fullReplication: TargetPaperCheckJob | null }>;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

type RawTargetDetailRow = RawTargetRow & {
  owner_id: string;
  subunit_selection: unknown;
  journal_space_id: string | null;
};

type RawDetailPaperRow = RawPaperRow & {
  publication_date: string | null;
  created_at: string;
};

type RawArtifactRow = {
  paper_id: string;
  kind: string;
  source: string;
  normalized_url: string;
};

type RawReportLevelRow = {
  paper_id: string;
  achieved_level: number | null;
  checked_at: string;
};

type RawCheckJobRow = {
  id: string;
  kind: string;
  paper_id: string | null;
  requested_level: number | null;
  status: string;
  reason: string | null;
  earliest_run_at: string | null;
  updated_at: string;
};

function isVerificationLevel(value: number | null | undefined): value is VerificationLevel {
  return value === 0 || value === 1 || value === 2 || value === 3;
}

function extractSubUnitName(selection: unknown): string | null {
  if (selection === null || typeof selection !== "object" || Array.isArray(selection)) return null;
  const name = (selection as Record<string, unknown>).name;
  return typeof name === "string" && name.trim() !== "" ? name.trim() : null;
}

function repoLabelFromUrl(url: string): string {
  try {
    const parsed = new URL(url);
    const segments = parsed.pathname.split("/").filter((s) => s !== "");
    if (parsed.hostname.endsWith("github.com") && segments.length >= 2) {
      return `${segments[0]}/${segments[1]}`;
    }
    return parsed.hostname;
  } catch {
    return "";
  }
}

/**
 * Load one target and its linked register papers under the caller's RLS session (web-panel R8).
 * Returns `null` when the id is invalid or RLS hides the target. Never selects stored destination
 * values from `channel_destinations` (only `destination_last4`).
 */
export async function getTargetDetail(
  client: SupabaseClient,
  targetId: string,
  viewerUserId: string,
): Promise<TargetDetail | null> {
  if (!UUID_RE.test(targetId)) return null;

  const { data: targetData, error: targetError } = await client
    .from("targets")
    .select(
      "id, owner_id, type, identifier, notebook_url, ror_id, subunit_selection, link_frequency, code_frequency, channel, destination_last4, journal_space_id, active, created_at",
    )
    .eq("id", targetId)
    .maybeSingle();

  if (targetError || !targetData) return null;
  const target = targetData as RawTargetDetailRow;
  const isOwner = target.owner_id === viewerUserId && target.journal_space_id === null;

  const [linksResult, resolveJobResult, checkJobsResult] = await Promise.all([
    client
      .from("target_papers")
      .select("target_id, paper_id, first_seen_at")
      .eq("target_id", target.id)
      .order("first_seen_at", { ascending: false }),
    client
      .from("jobs")
      .select("id, status, updated_at")
      .eq("target_id", target.id)
      .eq("kind", "resolve_target")
      .order("created_at", { ascending: false })
      .limit(1)
      .maybeSingle(),
    client
      .from("jobs")
      .select("id, kind, paper_id, requested_level, status, reason, earliest_run_at, updated_at")
      .eq("target_id", target.id)
      .in("kind", ["code_pulse", "full_replication"])
      .in("status", ["queued", "claimed", "deferred"])
      .order("created_at", { ascending: false }),
  ]);

  let latestResolveFailedAt: string | null = null;
  if (
    !resolveJobResult.error &&
    resolveJobResult.data &&
    (resolveJobResult.data.status === "check_failed" || resolveJobResult.data.status === "failed")
  ) {
    latestResolveFailedAt = toIsoDate(resolveJobResult.data.updated_at as string | null);
  }

  const openPaperChecks: Record<
    string,
    { criticalCells: TargetPaperCheckJob | null; fullReplication: TargetPaperCheckJob | null }
  > = {};
  if (!checkJobsResult.error) {
    for (const raw of (checkJobsResult.data ?? []) as RawCheckJobRow[]) {
      if (!raw.paper_id) continue;
      if (raw.kind !== "code_pulse" && raw.kind !== "full_replication") continue;
      const status = asJobStatus(raw.status);
      if (!status) continue;
      const entry = openPaperChecks[raw.paper_id] ?? {
        criticalCells: null,
        fullReplication: null,
      };
      const job: TargetPaperCheckJob = {
        id: raw.id,
        paperId: raw.paper_id,
        kind: raw.kind,
        requestedLevel: raw.requested_level,
        status,
        reason: raw.reason,
        earliestRunAt: raw.earliest_run_at,
        updatedAt: raw.updated_at,
      };
      if (raw.kind === "code_pulse" && raw.requested_level === 2 && !entry.criticalCells) {
        entry.criticalCells = job;
      } else if (raw.kind === "full_replication" && !entry.fullReplication) {
        entry.fullReplication = job;
      }
      openPaperChecks[raw.paper_id] = entry;
    }
  }

  const paperIds = !linksResult.error
    ? ((linksResult.data ?? []) as RawTargetPaperRow[]).map((row) => row.paper_id)
    : [];

  const papers: BoardRow[] = [];
  if (paperIds.length > 0) {
    const [papersRes, artifactsRes, statusMap, pulseMap, reportsRes] = await Promise.all([
      client
        .from("papers")
        .select("id, title, doi, arxiv_id, notebook_url, publication_date, created_at")
        .in("id", paperIds),
      client
        .from("artifacts")
        .select("paper_id, kind, source, normalized_url")
        .in("paper_id", paperIds),
      fetchPaperStatuses(client, paperIds).catch(() => new Map<string, PaperStatusRow>()),
      fetchBoardPulseLines(client, paperIds).catch(() => new Map()),
      client
        .from("reports")
        .select("paper_id, achieved_level, checked_at")
        .in("paper_id", paperIds)
        .order("checked_at", { ascending: false }),
    ]);

    const papersById = new Map<string, RawDetailPaperRow>();
    if (!papersRes.error) {
      for (const row of (papersRes.data ?? []) as RawDetailPaperRow[]) {
        papersById.set(row.id, row);
      }
    }

    const repoByPaper = new Map<string, string>();
    const notebookCountByPaper = new Map<string, number>();
    if (!artifactsRes.error) {
      for (const art of (artifactsRes.data ?? []) as RawArtifactRow[]) {
        if (art.kind === "notebook") {
          notebookCountByPaper.set(art.paper_id, (notebookCountByPaper.get(art.paper_id) ?? 0) + 1);
        }
        if ((art.kind === "code" || art.source === "github") && !repoByPaper.has(art.paper_id)) {
          const label = repoLabelFromUrl(art.normalized_url);
          if (label) repoByPaper.set(art.paper_id, label);
        }
      }
    }

    const levelByPaper = new Map<string, VerificationLevel>();
    if (!reportsRes.error) {
      for (const report of (reportsRes.data ?? []) as RawReportLevelRow[]) {
        if (!levelByPaper.has(report.paper_id) && isVerificationLevel(report.achieved_level)) {
          levelByPaper.set(report.paper_id, report.achieved_level);
        }
      }
    }

    for (const paperId of paperIds) {
      const paper = papersById.get(paperId);
      if (!paper) continue;
      const status = statusMap.get(paperId);
      const pulseProps = pulseMap.get(paperId);
      const publicLabel = status?.public_label ?? "Not checked yet";
      const checkedAt = toIsoDate(status?.checked_at);
      const lastCheckFailedAt = toIsoDate(status?.last_check_failed_at);
      const publishedOn = toIsoDate(paper.publication_date) ?? paper.created_at.slice(0, 10);
      const notebooks = notebookCountByPaper.get(paperId) ?? (paper.notebook_url ? 1 : 0);

      papers.push({
        paperId: paper.id,
        title: paper.title,
        venue: "",
        publishedOn,
        doi: paper.doi ?? paper.arxiv_id ?? "",
        label: publicLabel,
        reasonCode: status?.reason_code ?? null,
        checkedAt,
        lastCheckFailedAt,
        badgeText: `Necromancer: ${publicLabel}`,
        pulse: pulseProps ? [...pulseProps.points] : [],
        levelReached: levelByPaper.get(paperId) ?? null,
        running: Boolean(pulseProps?.running),
        repositoryName: repoByPaper.get(paperId) ?? "",
        notebookCount: notebooks,
        dataKind: "demo",
      });
    }
  }

  return {
    id: target.id,
    ownerId: target.owner_id,
    isOwner,
    type: asTargetType(target.type),
    identifier: target.identifier,
    notebookUrl: target.notebook_url,
    rorId: target.ror_id,
    subUnitName: extractSubUnitName(target.subunit_selection),
    linkFrequency: asFrequency(target.link_frequency, "weekly"),
    codeFrequency: asFrequency(target.code_frequency, "monthly"),
    channel: asChannel(target.channel),
    destinationLast4: target.destination_last4,
    active: target.active,
    createdAt: target.created_at,
    latestResolveFailedAt,
    papers,
    openPaperChecks,
  };
}
