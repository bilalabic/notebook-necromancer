// Typed server-side reads and pure mappers for the report page (web-panel R11, R12, R16).
// Reads go through the signed-in user's Supabase client so RLS enforces paper and journal-space
// visibility; claims and claim_results are never queried here (R4.5).
import { cache } from "react";

import { serverEnv, publicEnv } from "@/lib/env";
import { levelText } from "@/lib/labels";
import { createClient } from "@/lib/supabase/server";
import type {
  CheckOutcome,
  DiffLine,
  Evidence,
  EvidenceRow,
  Finding,
  FixInfo,
  FixStatus,
  PulsePoint,
  VerificationLevel,
} from "@/lib/types";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type ReportRunType = "link_pulse" | "code_pulse" | "full_replication";
export type OverallStatus = "working" | "repairable" | "unrepairable" | "data_missing";
export type ReportFixStatus =
  | "works_in_sandbox"
  | "failed_in_sandbox"
  | "rejected_scientific_cell"
  | "rejected_target_constant";
export type ReportFindingPriority = "high" | "medium" | "low";
export type ReportFindingStage = "link_check" | "repairing" | "verifying" | "reported";

export interface ReportPageData {
  id: string;
  runId: string;
  paperId: string;
  runType: ReportRunType;
  confidential: boolean;
  paperTitle: string;
  doi: string | null;
  arxivId: string | null;
  checkedAt: string;
  checkedDate: string;
  overallStatus: OverallStatus | null;
  /** Verbatim public label from stored data; null for confidential reports (reports R17.2). */
  publicLabel: string | null;
  reasonCode: string | null;
  requestedLevel: VerificationLevel | null;
  achievedLevel: VerificationLevel | null;
  /** Verbatim achieved-level label from the report JSON summary (reports R2.2). */
  levelLabel: string | null;
  changesSincePrevious: string | null;
  repairableNote: string | null;
  lastCheckFailedDate: string | null;
  pulsePoints: PulsePoint[];
  findings: Finding[];
  pdfAvailable: boolean;
  /** Validated raw report JSON object preserved for section mappers. */
  rawReport: Record<string, unknown>;
}

export type ReportQueryResult =
  | { status: "ok"; data: ReportPageData }
  | { status: "not_found" }
  | { status: "invalid"; reportId: string };

type RawReportRow = {
  id: string;
  run_id: string;
  paper_id: string;
  run_type: string;
  schema_version: number;
  report: unknown;
  overall_status: string | null;
  reason_code: string | null;
  public_label: string | null;
  achieved_level: number | null;
  confidential: boolean;
  checked_at: string;
  pdf_state: string;
  pdf_key: string | null;
};

type RawPaperRow = {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
};

type RawPaperStatusRow = {
  paper_id: string;
  public_label: string | null;
  reason_code: string | null;
  last_check_failed_at: string | null;
};

type RawPulseReportRow = {
  overall_status: string | null;
  public_label: string | null;
  checked_at: string;
};

type RawFailedRunRow = {
  failed_at: string | null;
};

const PRIORITY_RANK: Record<ReportFindingPriority, number> = {
  high: 0,
  medium: 1,
  low: 2,
};

const STAGE_LABEL: Record<ReportFindingStage, string> = {
  link_check: "link check",
  repairing: "repair",
  verifying: "verification",
  reported: "report",
};

const DATA_MISSING_FORBIDDEN_LABELS = new Set<string>([
  "Replicated on critical cells",
  "Fully replicated",
  "Reproducible",
  "Reproducible with a tested fix",
]);

const FIX_FOOTNOTE =
  "Not applied to the authors' repository. The decision stays with the authors.";

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

function asString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function asVerificationLevel(value: unknown): VerificationLevel | null {
  if (value === 0 || value === 1 || value === 2 || value === 3) return value;
  return null;
}

function asOverallStatus(value: unknown): OverallStatus | null {
  if (
    value === "working" ||
    value === "repairable" ||
    value === "unrepairable" ||
    value === "data_missing"
  ) {
    return value;
  }
  return null;
}

function asRunType(value: unknown): ReportRunType {
  if (value === "link_pulse" || value === "full_replication") return value;
  return "code_pulse";
}

function asPriority(value: unknown): ReportFindingPriority {
  if (value === "high" || value === "medium" || value === "low") return value;
  return "low";
}

function asStage(value: unknown): ReportFindingStage {
  if (
    value === "link_check" ||
    value === "repairing" ||
    value === "verifying" ||
    value === "reported"
  ) {
    return value;
  }
  return "reported";
}

function asReportFixStatus(value: unknown): ReportFixStatus | null {
  if (
    value === "works_in_sandbox" ||
    value === "failed_in_sandbox" ||
    value === "rejected_scientific_cell" ||
    value === "rejected_target_constant"
  ) {
    return value;
  }
  return null;
}

function isoDate(iso: string): string {
  return iso.slice(0, 10);
}

function mapFixStatus(status: ReportFixStatus): { uiStatus: FixStatus; text: string } {
  switch (status) {
    case "works_in_sandbox":
      return { uiStatus: "tried_works", text: "tried in sandbox, works" };
    case "failed_in_sandbox":
      return { uiStatus: "tried_no_effect", text: "tried in sandbox, failed" };
    case "rejected_scientific_cell":
      return {
        uiStatus: "not_tried",
        text: "not tried, the fix would change a scientific cell",
      };
    case "rejected_target_constant":
      return {
        uiStatus: "not_tried",
        text: "not tried, the fix would hard-code a target value",
      };
  }
}

/** Build line-level diff entries from before/after snippets using LCS when bounded. */
export function buildDiffLines(before: string | null, after: string | null): DiffLine[] {
  const beforeLines =
    before !== null && before !== "" ? before.replace(/\r\n/g, "\n").split("\n") : [];
  const afterLines =
    after !== null && after !== "" ? after.replace(/\r\n/g, "\n").split("\n") : [];

  if (beforeLines.length === 0 && afterLines.length === 0) return [];
  if (beforeLines.length === 0) {
    return afterLines.map((text) => ({ kind: "add", text }));
  }
  if (afterLines.length === 0) {
    return beforeLines.map((text) => ({ kind: "del", text }));
  }

  const m = beforeLines.length;
  const n = afterLines.length;
  if (m * n > 250_000) {
    return [
      ...beforeLines.map((text): DiffLine => ({ kind: "del", text })),
      ...afterLines.map((text): DiffLine => ({ kind: "add", text })),
    ];
  }

  const dp: Int32Array[] = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
  for (let i = m - 1; i >= 0; i -= 1) {
    for (let j = n - 1; j >= 0; j -= 1) {
      dp[i][j] =
        beforeLines[i] === afterLines[j]
          ? dp[i + 1][j + 1] + 1
          : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }

  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (beforeLines[i] === afterLines[j]) {
      out.push({ kind: "ctx", text: beforeLines[i] });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      out.push({ kind: "del", text: beforeLines[i] });
      i += 1;
    } else {
      out.push({ kind: "add", text: afterLines[j] });
      j += 1;
    }
  }
  while (i < m) {
    out.push({ kind: "del", text: beforeLines[i] });
    i += 1;
  }
  while (j < n) {
    out.push({ kind: "add", text: afterLines[j] });
    j += 1;
  }
  return out;
}

function splitParagraphs(text: string | null, fallback: string): string[] {
  if (!text) return [fallback];
  const seen = new Set<string>();
  const paragraphs: string[] = [];
  for (const part of text.replace(/\r\n/g, "\n").split(/\n{2,}/)) {
    const cleaned = part.trim();
    if (cleaned !== "" && !seen.has(cleaned)) {
      seen.add(cleaned);
      paragraphs.push(cleaned);
    }
  }
  return paragraphs.length > 0 ? paragraphs : [fallback];
}

function mapFindingCard(raw: Record<string, unknown>, index: number): Finding | null {
  const whatBroke = asNonEmptyString(raw.what_broke);
  if (!whatBroke) return null;

  const why = asNonEmptyString(raw.why);
  const kind: "plumbing" | "scientific" = raw.class === "scientific" ? "scientific" : "plumbing";
  const priority = asPriority(raw.priority);
  const stage = asStage(raw.stage);
  const fixStatus = asReportFixStatus(raw.fix_status);
  const beforeSnippet = asString(raw.before_snippet);
  // Scientific cards never carry an after snippet (reports R5.2).
  const afterSnippet = kind === "scientific" ? null : asString(raw.after_snippet);

  const notebookPath = asNonEmptyString(raw.notebook_path);
  const cellId = asNonEmptyString(raw.cell_id);
  const file = asNonEmptyString(raw.file);
  const line = typeof raw.line === "number" && Number.isInteger(raw.line) ? raw.line : null;
  const url = asNonEmptyString(raw.url);

  const rawEvidence = isRecord(raw.evidence) ? raw.evidence : null;
  const excerpt = rawEvidence ? asNonEmptyString(rawEvidence.excerpt) : null;
  const logLocation = rawEvidence ? asNonEmptyString(rawEvidence.log_location) : null;

  const diffLines = buildDiffLines(beforeSnippet, afterSnippet);
  const mappedFixStatus = fixStatus ? mapFixStatus(fixStatus) : null;
  // Render a fix block when a sandbox fix worked, or when a plumbing card carries a diff or fix
  // status with snippets; scientific cards with no after snippet keep their status in classNote.
  const hasFixBlock =
    fixStatus === "works_in_sandbox" ||
    (kind !== "scientific" && mappedFixStatus !== null && diffLines.length > 0) ||
    (kind !== "scientific" && diffLines.length > 0);

  const evidenceRows: EvidenceRow[] = [];
  if (notebookPath) evidenceRows.push({ key: "notebook", value: notebookPath });
  if (cellId) evidenceRows.push({ key: "cell", value: cellId });
  if (file) evidenceRows.push({ key: "file", value: line !== null ? `${file}:${line}` : file });
  if (url) evidenceRows.push({ key: "url", value: url });
  if (logLocation) evidenceRows.push({ key: "log_location", value: logLocation });
  if (excerpt) evidenceRows.push({ key: "excerpt", value: excerpt });
  if (!hasFixBlock && beforeSnippet && beforeSnippet.trim() !== "") {
    evidenceRows.push({ key: "before_snippet", value: beforeSnippet });
  }

  const evidence: Evidence | null =
    evidenceRows.length > 0
      ? {
          caption: `Recorded by the ${STAGE_LABEL[stage]} stage.`,
          head: ["Field", "Value"],
          rows: evidenceRows,
        }
      : null;

  const classParts: string[] = [`Class: ${kind}.`, `Priority: ${priority}.`];
  if (kind === "scientific") {
    classParts.push("needs the author's attention.");
  }
  if (!hasFixBlock && mappedFixStatus) {
    classParts.push(`Fix status: ${mappedFixStatus.text}.`);
  }

  let fix: FixInfo | null = null;
  if (hasFixBlock) {
    const status = mappedFixStatus ?? { uiStatus: "not_tried" as const, text: "no fix recorded" };
    fix = {
      description:
        fixStatus === "works_in_sandbox"
          ? "Plumbing fix verified in the sandbox."
          : "Recorded change from the repair stage.",
      target: notebookPath ?? file ?? url ?? STAGE_LABEL[stage],
      diff: diffLines.length > 0 ? diffLines : [{ kind: "ctx", text: "(no diff lines recorded)" }],
      status: status.uiStatus,
      statusText: status.text,
      footnote: FIX_FOOTNOTE,
    };
  }

  const findingKey = asNonEmptyString(raw.finding_key);
  return {
    id: findingKey ? `${findingKey}-${index}` : `finding-${index + 1}`,
    title: whatBroke,
    kind,
    whatBroke: splitParagraphs(why, whatBroke),
    classNote: classParts.join(" "),
    evidence,
    fix,
    needsAuthorAttention: kind === "scientific",
  };
}

/** Map stored report JSON findings into FindingCard props, stably ordered high -> medium -> low. */
export function mapReportFindings(rawFindings: unknown): Finding[] {
  if (!Array.isArray(rawFindings)) return [];
  const indexed: { priority: ReportFindingPriority; index: number; finding: Finding }[] = [];
  rawFindings.forEach((item, index) => {
    if (!isRecord(item)) return;
    const finding = mapFindingCard(item, index);
    if (!finding) return;
    indexed.push({ priority: asPriority(item.priority), index, finding });
  });
  indexed.sort((a, b) => PRIORITY_RANK[a.priority] - PRIORITY_RANK[b.priority] || a.index - b.index);
  return indexed.map((entry) => entry.finding);
}

function outcomeFromReport(row: RawPulseReportRow): CheckOutcome {
  if (
    row.overall_status === "working" ||
    row.overall_status === "repairable" ||
    row.public_label === "Reproducible" ||
    row.public_label === "Reproducible with a tested fix"
  ) {
    return "beat";
  }
  return "flat";
}

/** Combine completed code-pulse/full-replication reports and check_failed runs into PulsePoints. */
export function buildReportPulsePoints(
  reports: readonly RawPulseReportRow[],
  failedRuns: readonly RawFailedRunRow[],
  maxPoints: number,
): PulsePoint[] {
  const events: { ts: string; outcome: CheckOutcome }[] = [];
  for (const row of reports) {
    if (row.checked_at) {
      events.push({ ts: row.checked_at, outcome: outcomeFromReport(row) });
    }
  }
  for (const run of failedRuns) {
    if (run.failed_at) {
      events.push({ ts: run.failed_at, outcome: "lift" });
    }
  }
  events.sort((a, b) => a.ts.localeCompare(b.ts));
  return events.slice(-maxPoints).map((event) => ({
    date: isoDate(event.ts),
    outcome: event.outcome,
  }));
}

function readBoardPulsePointsLimit(): number {
  try {
    return serverEnv().boardPulsePoints;
  } catch {
    return 12;
  }
}

/** Parse a readable `public.reports` row plus paper context into ReportPageData. */
export function mapReportRowToPageData(
  row: RawReportRow,
  paper: RawPaperRow | null,
  paperStatus: RawPaperStatusRow | null,
  pulsePoints: PulsePoint[],
): ReportPageData | null {
  if (!isRecord(row.report)) return null;
  const rawReport = row.report;
  const summary = isRecord(rawReport.summary) ? rawReport.summary : null;
  if (!summary) return null;

  const reportPaper = isRecord(rawReport.paper) ? rawReport.paper : null;
  const reportRun = isRecord(rawReport.run) ? rawReport.run : null;
  const codePulseSummary = isRecord(summary.code_pulse) ? summary.code_pulse : null;

  const overallStatus =
    asOverallStatus(summary.overall_status) ?? asOverallStatus(row.overall_status);
  const runType = asRunType(row.run_type);

  const requestedLevel =
    asVerificationLevel(summary.requested_level) ?? asVerificationLevel(reportRun?.requested_level);
  const achievedLevel =
    asVerificationLevel(summary.achieved_level) ??
    asVerificationLevel(row.achieved_level) ??
    asVerificationLevel(reportRun?.achieved_level);

  let publicLabel: string | null = row.confidential
    ? null
    : (asNonEmptyString(row.public_label) ??
      asNonEmptyString(summary.public_label) ??
      asNonEmptyString(codePulseSummary?.public_label) ??
      asNonEmptyString(paperStatus?.public_label));

  const reasonCode =
    asNonEmptyString(summary.reason_code) ??
    asNonEmptyString(row.reason_code) ??
    asNonEmptyString(codePulseSummary?.reason_code);

  let levelLabel = asNonEmptyString(summary.level_label);
  if (!levelLabel && achievedLevel !== null) {
    if (!(overallStatus === "data_missing" && achievedLevel >= 2)) {
      levelLabel = levelText(achievedLevel);
    }
  }

  // Enforce R11.8: a data_missing report never displays a forbidden label.
  if (overallStatus === "data_missing") {
    if (publicLabel && DATA_MISSING_FORBIDDEN_LABELS.has(publicLabel)) {
      publicLabel = null;
    }
    if (levelLabel && DATA_MISSING_FORBIDDEN_LABELS.has(levelLabel)) {
      levelLabel = null;
    }
  }

  const paperTitle =
    asNonEmptyString(paper?.title) ??
    asNonEmptyString(reportPaper?.title) ??
    "Untitled paper";

  const doi = asNonEmptyString(paper?.doi) ?? asNonEmptyString(reportPaper?.doi);
  const arxivId = asNonEmptyString(paper?.arxiv_id) ?? asNonEmptyString(reportPaper?.arxiv_id);

  const lastCheckFailedDate = paperStatus?.last_check_failed_at
    ? isoDate(paperStatus.last_check_failed_at)
    : null;

  return {
    id: row.id,
    runId: row.run_id,
    paperId: row.paper_id,
    runType,
    confidential: row.confidential,
    paperTitle,
    doi,
    arxivId,
    checkedAt: row.checked_at,
    checkedDate: isoDate(row.checked_at),
    overallStatus,
    publicLabel,
    reasonCode,
    requestedLevel,
    achievedLevel,
    levelLabel,
    changesSincePrevious: asNonEmptyString(summary.changes_since_previous),
    repairableNote: asNonEmptyString(summary.repairable_note),
    lastCheckFailedDate,
    pulsePoints,
    findings: mapReportFindings(rawReport.findings),
    pdfAvailable: row.pdf_state === "done" && Boolean(asNonEmptyString(row.pdf_key)),
    rawReport,
  };
}

function isSupabaseConfigured(): boolean {
  try {
    void publicEnv.supabaseUrl;
    void publicEnv.supabaseAnonKey;
    return true;
  } catch {
    return false;
  }
}

/**
 * Load one report visible to the current signed-in user through RLS.
 * Returns `not_found` for invalid UUIDs, unauthenticated callers, missing rows or rows hidden by
 * RLS (such as another space's confidential submission, R16.2).
 */
export const getReportById = cache(async (reportId: string): Promise<ReportQueryResult> => {
  if (!UUID_RE.test(reportId)) return { status: "not_found" };
  if (!isSupabaseConfigured()) return { status: "not_found" };

  const supabase = await createClient();

  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) return { status: "not_found" };

  const { data: reportData, error: reportError } = await supabase
    .from("reports")
    .select(
      "id, run_id, paper_id, run_type, schema_version, report, overall_status, reason_code, public_label, achieved_level, confidential, checked_at, pdf_state, pdf_key",
    )
    .eq("id", reportId)
    .maybeSingle();

  if (reportError || !reportData) return { status: "not_found" };
  const reportRow = reportData as RawReportRow;

  const maxPoints = readBoardPulsePointsLimit();

  const [paperResult, statusResult, historyResult, failedRunsResult] = await Promise.all([
    supabase
      .from("papers")
      .select("id, title, doi, arxiv_id")
      .eq("id", reportRow.paper_id)
      .maybeSingle(),
    supabase
      .from("paper_status")
      .select("paper_id, public_label, reason_code, last_check_failed_at")
      .eq("paper_id", reportRow.paper_id)
      .maybeSingle(),
    supabase
      .from("reports")
      .select("overall_status, public_label, checked_at")
      .eq("paper_id", reportRow.paper_id)
      .in("run_type", ["code_pulse", "full_replication"])
      .order("checked_at", { ascending: false })
      .limit(maxPoints),
    supabase
      .from("runs")
      .select("failed_at")
      .eq("paper_id", reportRow.paper_id)
      .eq("closed_reason", "check_failed")
      .not("failed_at", "is", null)
      .order("failed_at", { ascending: false })
      .limit(maxPoints),
  ]);

  const pulsePoints = buildReportPulsePoints(
    (historyResult.data ?? []) as RawPulseReportRow[],
    (failedRunsResult.data ?? []) as RawFailedRunRow[],
    maxPoints,
  );

  const mapped = mapReportRowToPageData(
    reportRow,
    (paperResult.data as RawPaperRow | null) ?? null,
    (statusResult.data as RawPaperStatusRow | null) ?? null,
    pulsePoints,
  );

  if (!mapped) return { status: "invalid", reportId: reportRow.id };
  return { status: "ok", data: mapped };
});
