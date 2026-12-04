import type { SupabaseClient } from "@supabase/supabase-js";

import { toIsoDate } from "@/lib/queries/pulse";
import type { ChannelType } from "@/lib/types";

export interface JournalSpaceSummary {
  id: string;
  name: string;
  channel: ChannelType;
  destinationLast4: string | null;
  submissionCount: number;
  createdAt: string;
}

export interface SpaceSubmissionRun {
  id: string;
  runType: string;
  stage: string;
  outcome: string | null;
  closedReason: string | null;
  failedAt: string | null;
  achievedLevel: number | null;
  createdAt: string;
}

export interface SpaceSubmissionReport {
  id: string;
  runId: string;
  runType: string;
  overallStatus: string | null;
  achievedLevel: number | null;
  checkedAt: string;
  pdfReady: boolean;
}

export interface SpaceSubmissionRow {
  targetId: string;
  submissionId: string;
  paperId: string | null;
  paperTitle: string | null;
  createdAt: string;
  latestRun: SpaceSubmissionRun | null;
  latestReport: SpaceSubmissionReport | null;
  /** ISO date `YYYY-MM-DD` when the submission's check ended `check_failed` (web-panel R16.8). */
  checkFailedDate: string | null;
}

export interface JournalSpaceDetail {
  id: string;
  name: string;
  channel: ChannelType;
  destinationLast4: string | null;
  createdAt: string;
  submissions: SpaceSubmissionRow[];
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const CHANNELS: readonly Exclude<ChannelType, "none">[] = ["slack", "telegram", "discord"];

type RawEditorRow = {
  space_id: string;
};

type RawSpaceRow = {
  id: string;
  name: string;
  channel: string | null;
  destination_last4: string | null;
  created_at: string;
};

type RawSpaceTargetRow = {
  id: string;
  journal_space_id: string | null;
  submission_id: string | null;
  identifier: string;
  created_at: string;
};

type RawTargetPaperRow = {
  target_id: string;
  paper_id: string;
};

type RawPaperRow = {
  id: string;
  title: string;
  submission_id: string | null;
};

type RawRunRow = {
  id: string;
  paper_id: string | null;
  target_id: string | null;
  run_type: string;
  stage: string;
  achieved_level: number | null;
  outcome: string | null;
  closed_reason: string | null;
  failed_at: string | null;
  created_at: string;
  closed_at: string | null;
};

type RawJobRow = {
  id: string;
  target_id: string | null;
  paper_id: string | null;
  status: string;
  updated_at: string;
  created_at: string;
};

type RawReportRow = {
  id: string;
  run_id: string;
  paper_id: string;
  run_type: string;
  overall_status: string | null;
  achieved_level: number | null;
  checked_at: string;
  pdf_state: string;
  pdf_key: string | null;
};

function asChannel(value: string | null): ChannelType {
  if (value && (CHANNELS as readonly string[]).includes(value)) {
    return value as Exclude<ChannelType, "none">;
  }
  return "none";
}

/**
 * List journal spaces where `userId` is an editor, using the user's RLS session (web-panel R16).
 * Never selects `channel_destinations` or `destination_id` (only `destination_last4`).
 */
export async function listEditorSpaces(
  client: SupabaseClient,
  userId: string,
): Promise<JournalSpaceSummary[]> {
  const { data: memberships, error: memberError } = await client
    .from("journal_space_editors")
    .select("space_id")
    .eq("user_id", userId);

  if (memberError) {
    throw new Error(`Could not load journal spaces: ${memberError.message}`);
  }

  const spaceIds = ((memberships ?? []) as RawEditorRow[]).map((row) => row.space_id);
  if (spaceIds.length === 0) return [];

  const [spacesRes, targetsRes] = await Promise.all([
    client
      .from("journal_spaces")
      .select("id, name, channel, destination_last4, created_at")
      .in("id", spaceIds)
      .order("name", { ascending: true }),
    client
      .from("targets")
      .select("id, journal_space_id")
      .in("journal_space_id", spaceIds),
  ]);

  if (spacesRes.error) {
    throw new Error(`Could not load journal spaces: ${spacesRes.error.message}`);
  }

  const countBySpace = new Map<string, number>();
  if (!targetsRes.error) {
    for (const row of (targetsRes.data ?? []) as { id: string; journal_space_id: string | null }[]) {
      if (!row.journal_space_id) continue;
      countBySpace.set(row.journal_space_id, (countBySpace.get(row.journal_space_id) ?? 0) + 1);
    }
  }

  return ((spacesRes.data ?? []) as RawSpaceRow[]).map((space) => ({
    id: space.id,
    name: space.name,
    channel: asChannel(space.channel),
    destinationLast4: space.destination_last4,
    submissionCount: countBySpace.get(space.id) ?? 0,
    createdAt: space.created_at,
  }));
}

/**
 * Load one journal space and its confidential submissions for a verified editor (web-panel R16.1,
 * R16.2, R16.8). Returns `null` when `spaceId` is not a UUID, the user is not an editor of the
 * space, or RLS hides the space. Confidential submissions never receive public status labels.
 */
export async function getEditorSpaceDetail(
  client: SupabaseClient,
  spaceId: string,
  userId: string,
): Promise<JournalSpaceDetail | null> {
  if (!UUID_RE.test(spaceId)) return null;

  const [memberRes, spaceRes] = await Promise.all([
    client
      .from("journal_space_editors")
      .select("space_id")
      .eq("space_id", spaceId)
      .eq("user_id", userId)
      .maybeSingle(),
    client
      .from("journal_spaces")
      .select("id, name, channel, destination_last4, created_at")
      .eq("id", spaceId)
      .maybeSingle(),
  ]);

  if (memberRes.error || !memberRes.data || spaceRes.error || !spaceRes.data) {
    return null;
  }

  const space = spaceRes.data as RawSpaceRow;

  const { data: targetData, error: targetError } = await client
    .from("targets")
    .select("id, journal_space_id, submission_id, identifier, created_at")
    .eq("journal_space_id", space.id)
    .order("created_at", { ascending: false });

  if (targetError) {
    throw new Error(`Could not load space submissions: ${targetError.message}`);
  }

  const targets = (targetData ?? []) as RawSpaceTargetRow[];
  if (targets.length === 0) {
    return {
      id: space.id,
      name: space.name,
      channel: asChannel(space.channel),
      destinationLast4: space.destination_last4,
      createdAt: space.created_at,
      submissions: [],
    };
  }

  const targetIds = targets.map((t) => t.id);
  const submissionIds = targets
    .map((t) => t.submission_id)
    .filter((s): s is string => typeof s === "string" && s.trim() !== "");

  const [linksRes, jobsRes, runsByTargetRes, papersBySubRes] = await Promise.all([
    client
      .from("target_papers")
      .select("target_id, paper_id")
      .in("target_id", targetIds),
    client
      .from("jobs")
      .select("id, target_id, paper_id, status, updated_at, created_at")
      .in("target_id", targetIds)
      .order("updated_at", { ascending: false })
      .order("created_at", { ascending: false }),
    client
      .from("runs")
      .select(
        "id, paper_id, target_id, run_type, stage, achieved_level, outcome, closed_reason, failed_at, created_at, closed_at",
      )
      .eq("journal_space_id", space.id)
      .order("created_at", { ascending: false }),
    submissionIds.length > 0
      ? client
          .from("papers")
          .select("id, title, submission_id")
          .in("submission_id", submissionIds)
      : Promise.resolve({ data: [], error: null }),
  ]);

  const paperIdByTarget = new Map<string, string>();
  const allPaperIds = new Set<string>();
  if (!linksRes.error) {
    for (const link of (linksRes.data ?? []) as RawTargetPaperRow[]) {
      if (!paperIdByTarget.has(link.target_id)) {
        paperIdByTarget.set(link.target_id, link.paper_id);
      }
      allPaperIds.add(link.paper_id);
    }
  }

  const paperBySubmissionId = new Map<string, RawPaperRow>();
  if (!papersBySubRes.error) {
    for (const paper of (papersBySubRes.data ?? []) as RawPaperRow[]) {
      if (paper.submission_id) paperBySubmissionId.set(paper.submission_id, paper);
      allPaperIds.add(paper.id);
    }
  }

  for (const target of targets) {
    if (!paperIdByTarget.has(target.id) && target.submission_id) {
      const matched = paperBySubmissionId.get(target.submission_id);
      if (matched) paperIdByTarget.set(target.id, matched.id);
    }
  }

  const paperIds = [...allPaperIds];
  const [papersRes, reportsRes, runsByPaperRes] = await Promise.all([
    paperIds.length > 0
      ? client.from("papers").select("id, title, submission_id").in("id", paperIds)
      : Promise.resolve({ data: [], error: null }),
    paperIds.length > 0
      ? client
          .from("reports")
          .select(
            "id, run_id, paper_id, run_type, overall_status, achieved_level, checked_at, pdf_state, pdf_key",
          )
          .in("paper_id", paperIds)
          .order("checked_at", { ascending: false })
      : Promise.resolve({ data: [], error: null }),
    paperIds.length > 0
      ? client
          .from("runs")
          .select(
            "id, paper_id, target_id, run_type, stage, achieved_level, outcome, closed_reason, failed_at, created_at, closed_at",
          )
          .in("paper_id", paperIds)
          .order("created_at", { ascending: false })
      : Promise.resolve({ data: [], error: null }),
  ]);

  const papersById = new Map<string, RawPaperRow>();
  if (!papersRes.error) {
    for (const paper of (papersRes.data ?? []) as RawPaperRow[]) {
      papersById.set(paper.id, paper);
    }
  }

  const latestJobByTarget = new Map<string, RawJobRow>();
  const latestFailedJobByTarget = new Map<string, RawJobRow>();
  if (!jobsRes.error) {
    for (const job of (jobsRes.data ?? []) as RawJobRow[]) {
      if (!job.target_id) continue;
      if (!latestJobByTarget.has(job.target_id)) {
        latestJobByTarget.set(job.target_id, job);
      }
      if (job.status === "check_failed" && !latestFailedJobByTarget.has(job.target_id)) {
        latestFailedJobByTarget.set(job.target_id, job);
      }
    }
  }

  const latestRunByTarget = new Map<string, RawRunRow>();
  const latestRunByPaper = new Map<string, RawRunRow>();
  const combinedRuns: RawRunRow[] = [
    ...(!runsByTargetRes.error ? ((runsByTargetRes.data ?? []) as RawRunRow[]) : []),
    ...(!runsByPaperRes.error ? ((runsByPaperRes.data ?? []) as RawRunRow[]) : []),
  ];
  combinedRuns.sort((a, b) => b.created_at.localeCompare(a.created_at));
  for (const run of combinedRuns) {
    if (run.target_id && !latestRunByTarget.has(run.target_id)) {
      latestRunByTarget.set(run.target_id, run);
    }
    if (run.paper_id && !latestRunByPaper.has(run.paper_id)) {
      latestRunByPaper.set(run.paper_id, run);
    }
  }

  const latestReportByPaper = new Map<string, SpaceSubmissionReport>();
  if (!reportsRes.error) {
    for (const report of (reportsRes.data ?? []) as RawReportRow[]) {
      if (latestReportByPaper.has(report.paper_id)) continue;
      latestReportByPaper.set(report.paper_id, {
        id: report.id,
        runId: report.run_id,
        runType: report.run_type,
        overallStatus: report.overall_status,
        achievedLevel: report.achieved_level,
        checkedAt: report.checked_at,
        pdfReady: report.pdf_state === "done" && Boolean(report.pdf_key),
      });
    }
  }

  const submissions: SpaceSubmissionRow[] = targets.map((target) => {
    const paperId = paperIdByTarget.get(target.id) ?? null;
    const paper = paperId ? papersById.get(paperId) ?? null : null;
    const run =
      latestRunByTarget.get(target.id) ?? (paperId ? latestRunByPaper.get(paperId) ?? null : null);
    const report = paperId ? latestReportByPaper.get(paperId) ?? null : null;
    const latestJob = latestJobByTarget.get(target.id) ?? null;
    const failedJob = latestFailedJobByTarget.get(target.id) ?? null;

    let checkFailedDate: string | null = null;
    if (latestJob?.status === "check_failed") {
      checkFailedDate = toIsoDate(latestJob.updated_at) ?? toIsoDate(latestJob.created_at);
    } else if (run?.closed_reason === "check_failed") {
      checkFailedDate = toIsoDate(run.failed_at ?? run.closed_at ?? run.created_at);
    } else if (failedJob && (!report || failedJob.updated_at > report.checkedAt)) {
      checkFailedDate = toIsoDate(failedJob.updated_at) ?? toIsoDate(failedJob.created_at);
    }

    return {
      targetId: target.id,
      submissionId: target.submission_id ?? target.identifier,
      paperId,
      paperTitle: paper?.title ?? null,
      createdAt: target.created_at,
      latestRun: run
        ? {
            id: run.id,
            runType: run.run_type,
            stage: run.stage,
            outcome: run.outcome,
            closedReason: run.closed_reason,
            failedAt: run.failed_at,
            achievedLevel: run.achieved_level,
            createdAt: run.created_at,
          }
        : null,
      latestReport: report,
      checkFailedDate,
    };
  });

  return {
    id: space.id,
    name: space.name,
    channel: asChannel(space.channel),
    destinationLast4: space.destination_last4,
    createdAt: space.created_at,
    submissions,
  };
}
