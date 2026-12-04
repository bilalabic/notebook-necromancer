import type { SupabaseClient } from "@supabase/supabase-js";

import {
  applyBoardFilters,
  filtersToSearch,
  parseBoardFilters,
  type SearchParamsInput,
} from "@/components/board/board-filter";
import { plural } from "@/lib/format";
import {
  fetchBoardPulseLines,
  fetchPaperStatuses,
  toIsoDate,
  toPaperStatusView,
} from "@/lib/queries/pulse";
import type {
  BoardFilterState,
  BoardRow,
  TargetType,
  VerificationLevel,
} from "@/lib/types";

/**
 * Own pulse board queries and filters (`/board`, web-panel R9.1–R9.7).
 *
 * Reads only through the signed-in user's RLS-checked `SupabaseClient`, excludes confidential
 * papers and journal-space submissions (R16.4), reuses `lib/queries/pulse.ts` for verbatim
 * `paper_status` labels and pulse lines (never computing a label), and counts open findings from
 * each paper's latest report (R9.3).
 */

export type LevelFilter = "all" | "0" | "1" | "2" | "3" | "unchecked";
export type FindingsFilter = "all" | "open" | "none";

export interface OwnBoardTarget {
  id: string;
  type: TargetType;
  identifier: string;
  active: boolean;
}

export interface OwnBoardRow extends BoardRow {
  /** IDs of the user's targets linked to this paper through `target_papers`. */
  targetIds: string[];
  /** Number of findings in the paper's latest report (R9.3). */
  openFindingsCount: number;
  /** Latest report ID of any type for this paper, when a report exists. */
  latestReportId: string | null;
  /** arXiv identifier when present on `papers`. */
  arxivId: string | null;
}

export interface OwnBoardFilterState {
  board: BoardFilterState;
  targetId: string | "all";
  level: LevelFilter;
  findings: FindingsFilter;
}

export interface OwnBoardData {
  targets: OwnBoardTarget[];
  rows: OwnBoardRow[];
}

interface RawTargetRow {
  id: string;
  type: string;
  identifier: string;
  active: boolean;
}

interface RawTargetPaperRow {
  target_id: string;
  paper_id: string;
}

interface RawPaperRow {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  notebook_url: string | null;
  publication_date: string | null;
  confidential: boolean;
}

interface RawArtifactRow {
  paper_id: string;
  kind: string;
  url: string;
  normalized_url: string;
}

interface RawReportSummaryRow {
  id: string;
  run_id: string;
  paper_id: string;
  run_type: string;
  achieved_level: number | null;
  checked_at: string;
  report: unknown;
}

interface RawFindingRunRow {
  run_id: string;
}

const TARGET_TYPES: readonly TargetType[] = ["paper", "person", "institution", "sub_unit"];
const LEVEL_FILTERS: readonly LevelFilter[] = ["all", "0", "1", "2", "3", "unchecked"];
const FINDINGS_FILTERS: readonly FindingsFilter[] = ["all", "open", "none"];

function firstParam(value: string | string[] | undefined): string {
  if (Array.isArray(value)) return (value[0] ?? "").trim();
  return (value ?? "").trim();
}

function asTargetType(value: string): TargetType {
  return (TARGET_TYPES as readonly string[]).includes(value) ? (value as TargetType) : "paper";
}

function isLevelFilter(value: string): value is LevelFilter {
  return (LEVEL_FILTERS as readonly string[]).includes(value);
}

function isFindingsFilter(value: string): value is FindingsFilter {
  return (FINDINGS_FILTERS as readonly string[]).includes(value);
}

function isVerificationLevel(value: number | null | undefined): value is VerificationLevel {
  return value === 0 || value === 1 || value === 2 || value === 3;
}

/** Parse all URL search params of `/board` (`label`, `q`, `sort`, `target`, `level`, `findings`). */
export function parseOwnBoardFilters(params: SearchParamsInput): OwnBoardFilterState {
  const board = parseBoardFilters(params);
  const rawTarget = firstParam(params.target);
  const rawLevel = firstParam(params.level);
  const rawFindings = firstParam(params.findings);
  return {
    board,
    targetId: rawTarget !== "" && rawTarget !== "all" ? rawTarget : "all",
    level: isLevelFilter(rawLevel) ? rawLevel : "all",
    findings: isFindingsFilter(rawFindings) ? rawFindings : "all",
  };
}

/** Build the canonical `/board` path with active search params (omitting defaults). */
export function buildOwnBoardHref(filters: OwnBoardFilterState): string {
  const search = new URLSearchParams(filtersToSearch(filters.board));
  if (filters.targetId !== "all") search.set("target", filters.targetId);
  if (filters.level !== "all") search.set("level", filters.level);
  if (filters.findings !== "all") search.set("findings", filters.findings);
  const query = search.toString();
  return query === "" ? "/board" : `/board?${query}`;
}

/** True when any of the extra own-board filters (`target`, `level`, `findings`) is active. */
export function hasExtraOwnBoardFilters(filters: OwnBoardFilterState): boolean {
  return filters.targetId !== "all" || filters.level !== "all" || filters.findings !== "all";
}

/** Apply status, search, sort, target, verification level and open-findings filters (R9.4). */
export function applyOwnBoardFilters(
  rows: readonly OwnBoardRow[],
  filters: OwnBoardFilterState,
): OwnBoardRow[] {
  const narrowed = rows.filter((row) => {
    if (filters.targetId !== "all" && !row.targetIds.includes(filters.targetId)) {
      return false;
    }
    if (filters.level !== "all") {
      if (filters.level === "unchecked") {
        if (row.levelReached !== null) return false;
      } else if (row.levelReached !== Number(filters.level)) {
        return false;
      }
    }
    if (filters.findings === "open" && row.openFindingsCount === 0) return false;
    if (filters.findings === "none" && row.openFindingsCount > 0) return false;
    return true;
  });

  // `applyBoardFilters` returns the same row objects, filtered by status/query and sorted.
  return applyBoardFilters([...narrowed], filters.board) as OwnBoardRow[];
}

/**
 * Extract the open findings count from a stored report JSON snapshot, falling back to the
 * `public.findings` row count for that report's run when the JSON omits `findings` or has an
 * empty array while rows exist in `public.findings` (R9.3).
 */
export function extractOpenFindingsCount(
  reportJson: unknown,
  fallbackTableCount: number,
): number {
  if (typeof reportJson === "object" && reportJson !== null && !Array.isArray(reportJson)) {
    const findings = (reportJson as Record<string, unknown>).findings;
    if (Array.isArray(findings)) {
      if (findings.length > 0) return findings.length;
      return fallbackTableCount;
    }
  }
  return fallbackTableCount;
}

/**
 * Plain factual sub-line rendered inside each `BoardTable` row carrying the open findings count
 * and verbatim reason code (when present), with no middle-dot separators or banned wording.
 */
export function formatBoardRowSummary(
  openFindingsCount: number,
  reasonCode: string | null,
): string {
  const findingsText = `${plural(openFindingsCount, "open finding")}.`;
  return reasonCode ? `${findingsText} Reason: ${reasonCode}.` : findingsText;
}

function extractRepoName(url: string): string {
  const stripped = url.replace(/^https?:\/\//i, "").replace(/\/+$/, "");
  if (stripped.toLowerCase().startsWith("github.com/")) {
    const parts = stripped.slice("github.com/".length).split("/").filter(Boolean);
    if (parts.length >= 2) return `${parts[0]}/${parts[1]}`;
  }
  return stripped;
}

/**
 * Load every non-confidential paper linked to the signed-in user's targets through RLS, along
 * with verbatim `paper_status`, pulse lines (last `PANEL_BOARD_PULSE_POINTS`), verification level
 * and the latest report's open findings count (web-panel R9.1–R9.7, R16.4).
 */
export async function getOwnBoard(
  client: SupabaseClient,
  userId: string,
): Promise<OwnBoardData> {
  const { data: targetData, error: targetError } = await client
    .from("targets")
    .select("id, type, identifier, active")
    .eq("owner_id", userId)
    .is("journal_space_id", null)
    .order("created_at", { ascending: false });

  if (targetError) {
    throw new Error(`Could not load your targets: ${targetError.message}`);
  }

  const targets: OwnBoardTarget[] = ((targetData ?? []) as RawTargetRow[]).map((row) => ({
    id: row.id,
    type: asTargetType(row.type),
    identifier: row.identifier,
    active: row.active,
  }));

  if (targets.length === 0) return { targets: [], rows: [] };

  const targetIds = targets.map((t) => t.id);
  const { data: linkData, error: linkError } = await client
    .from("target_papers")
    .select("target_id, paper_id")
    .in("target_id", targetIds);

  if (linkError) {
    throw new Error(`Could not load target papers: ${linkError.message}`);
  }

  const targetIdsByPaper = new Map<string, string[]>();
  for (const link of (linkData ?? []) as RawTargetPaperRow[]) {
    const list = targetIdsByPaper.get(link.paper_id) ?? [];
    if (!list.includes(link.target_id)) list.push(link.target_id);
    targetIdsByPaper.set(link.paper_id, list);
  }

  const allLinkedPaperIds = [...targetIdsByPaper.keys()];
  if (allLinkedPaperIds.length === 0) return { targets, rows: [] };

  const { data: paperData, error: paperError } = await client
    .from("papers")
    .select("id, title, doi, arxiv_id, notebook_url, publication_date, confidential")
    .in("id", allLinkedPaperIds)
    .eq("confidential", false);

  if (paperError) {
    throw new Error(`Could not load monitored papers: ${paperError.message}`);
  }

  const papers = ((paperData ?? []) as RawPaperRow[]).filter((paper) => !paper.confidential);
  if (papers.length === 0) return { targets, rows: [] };

  const paperIds = papers.map((paper) => paper.id);

  const [statusMap, pulseMap, artifactsResult, reportsResult] = await Promise.all([
    fetchPaperStatuses(client, paperIds),
    fetchBoardPulseLines(client, paperIds),
    client
      .from("artifacts")
      .select("paper_id, kind, url, normalized_url")
      .in("paper_id", paperIds),
    client
      .from("reports")
      .select("id, run_id, paper_id, run_type, achieved_level, checked_at, report")
      .in("paper_id", paperIds)
      .order("checked_at", { ascending: false }),
  ]);

  if (artifactsResult.error) {
    throw new Error(`Could not load paper artifacts: ${artifactsResult.error.message}`);
  }
  if (reportsResult.error) {
    throw new Error(`Could not load paper reports: ${reportsResult.error.message}`);
  }

  const repoByPaper = new Map<string, string>();
  const notebookCountByPaper = new Map<string, number>();
  for (const artifact of (artifactsResult.data ?? []) as RawArtifactRow[]) {
    if (artifact.kind === "code" && !repoByPaper.has(artifact.paper_id)) {
      repoByPaper.set(artifact.paper_id, extractRepoName(artifact.url || artifact.normalized_url));
    }
    if (artifact.kind === "notebook") {
      notebookCountByPaper.set(
        artifact.paper_id,
        (notebookCountByPaper.get(artifact.paper_id) ?? 0) + 1,
      );
    }
  }

  // Reports arrive newest first (`checked_at DESC`).
  const latestReportByPaper = new Map<string, RawReportSummaryRow>();
  const latestCodeLevelByPaper = new Map<string, VerificationLevel>();
  for (const report of (reportsResult.data ?? []) as RawReportSummaryRow[]) {
    if (!latestReportByPaper.has(report.paper_id)) {
      latestReportByPaper.set(report.paper_id, report);
    }
    if (
      (report.run_type === "code_pulse" || report.run_type === "full_replication") &&
      !latestCodeLevelByPaper.has(report.paper_id) &&
      isVerificationLevel(report.achieved_level)
    ) {
      latestCodeLevelByPaper.set(report.paper_id, report.achieved_level);
    }
  }

  // Batch-read `public.findings` counts only for latest reports whose JSON snapshot has no
  // non-empty `findings` array (handles both report-JSON snapshots and findings-table seeds).
  const fallbackRunIds: string[] = [];
  for (const report of latestReportByPaper.values()) {
    const hasNonEmptyJsonFindings =
      typeof report.report === "object" &&
      report.report !== null &&
      !Array.isArray(report.report) &&
      Array.isArray((report.report as Record<string, unknown>).findings) &&
      ((report.report as Record<string, unknown>).findings as unknown[]).length > 0;
    if (!hasNonEmptyJsonFindings) fallbackRunIds.push(report.run_id);
  }

  const findingCountsByRun = new Map<string, number>();
  if (fallbackRunIds.length > 0) {
    const findingsResult = await client
      .from("findings")
      .select("run_id")
      .in("run_id", fallbackRunIds);
    if (findingsResult.error) {
      throw new Error(`Could not load open findings: ${findingsResult.error.message}`);
    }
    for (const row of (findingsResult.data ?? []) as RawFindingRunRow[]) {
      findingCountsByRun.set(row.run_id, (findingCountsByRun.get(row.run_id) ?? 0) + 1);
    }
  }

  const rows: OwnBoardRow[] = papers.map((paper) => {
    const statusRow = statusMap.get(paper.id);
    const statusView = statusRow ? toPaperStatusView(statusRow) : null;
    const pulseLine = pulseMap.get(paper.id);
    const latestReport = latestReportByPaper.get(paper.id) ?? null;

    // Labels come verbatim from `paper_status.public_label`; unchecked fallback matches R9.7.
    const label = statusView?.publicLabel ?? "Not checked yet";
    const reasonCode = statusView?.reasonCode ?? null;
    const checkedAt = statusView?.checkedAt ?? null;
    const lastCheckFailedAt = statusView?.lastCheckFailedAt ?? null;

    const openFindingsCount = latestReport
      ? extractOpenFindingsCount(
          latestReport.report,
          findingCountsByRun.get(latestReport.run_id) ?? 0,
        )
      : 0;

    const levelReached: VerificationLevel | null =
      latestCodeLevelByPaper.get(paper.id) ??
      (latestReport && isVerificationLevel(latestReport.achieved_level)
        ? latestReport.achieved_level
        : null);

    const publishedOn = toIsoDate(paper.publication_date) ?? "";
    const identifier = paper.doi ?? paper.arxiv_id ?? "";
    const repositoryName =
      repoByPaper.get(paper.id) ??
      (paper.notebook_url ? extractRepoName(paper.notebook_url) : "");
    const notebookCount = notebookCountByPaper.get(paper.id) ?? (paper.notebook_url ? 1 : 0);

    return {
      paperId: paper.id,
      title: paper.title,
      venue: formatBoardRowSummary(openFindingsCount, reasonCode),
      publishedOn,
      doi: identifier,
      label,
      reasonCode,
      checkedAt,
      lastCheckFailedAt,
      badgeText: `Necromancer: ${label}`,
      pulse: pulseLine?.points ?? [],
      levelReached,
      running: pulseLine?.running ?? false,
      repositoryName,
      notebookCount,
      dataKind: "synthetic",
      targetIds: targetIdsByPaper.get(paper.id) ?? [],
      openFindingsCount,
      latestReportId: latestReport?.id ?? null,
      arxivId: paper.arxiv_id,
    };
  });

  return { targets, rows };
}
