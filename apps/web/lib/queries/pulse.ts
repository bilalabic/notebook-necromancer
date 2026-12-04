import type { SupabaseClient } from "@supabase/supabase-js";
import type { ComponentProps } from "react";

import type { FailedCheckNote } from "@/components/status/FailedCheckNote";
import type { PulseHistoryProps } from "@/components/status/PulseHistory";
import type { PulseLineProps } from "@/components/status/PulseLine";
import type { StatusBadgeProps, StatusSize } from "@/components/status/StatusBadge";
import { serverEnv } from "@/lib/env";
import { plural } from "@/lib/format";
import { STAGES, labelKeyFor } from "@/lib/labels";
import type {
  CheckOutcome,
  FinalState,
  PulseCheck,
  PulsePoint,
  RunningCheck,
  StageId,
  VerificationLevel,
} from "@/lib/types";

/**
 * Typed mapping from stored `paper_status`, `reports` and `runs` rows to the props of the
 * existing status and pulse components (`StatusBadge`, `FailedCheckNote`, `PulseLine`,
 * `PulseHistory`).
 *
 * Labels are never computed in the panel (web-panel R9.5, R19.2; DESIGN.md §3): `public_label`
 * and `reason_code` are passed through verbatim from stored data. Only the pulse-history stroke
 * vocabulary (`beat`, `flat`, `lift`, DESIGN.md §6) is derived from stored report/run states.
 */

export const DEFAULT_BOARD_PULSE_POINTS = 12;

export const PAPER_STATUS_COLUMNS =
  "paper_id, public_label, reason_code, checked_at, last_check_failed_at" as const;

export const REPORT_PULSE_COLUMNS =
  "id, run_id, paper_id, run_type, overall_status, public_label, reason_code, achieved_level, checked_at" as const;

export const RUN_PULSE_COLUMNS =
  "id, paper_id, run_type, stage, outcome, reason_code, closed_reason, failed_at, failed_stage, failed_service, created_at, closed_at" as const;

export type FailedCheckNoteProps = ComponentProps<typeof FailedCheckNote>;

export type ReportOverallStatus = "working" | "repairable" | "unrepairable" | "data_missing";
export type RunType = "link_pulse" | "code_pulse" | "full_replication";

/** Row shape of `public.paper_status` (reports R21). */
export interface PaperStatusRow {
  paper_id: string;
  /** Verbatim public status label from `paper_status`; null only for confidential papers. */
  public_label: string | null;
  reason_code: string | null;
  checked_at: string | null;
  last_check_failed_at: string | null;
  latest_report_id?: string | null;
}

/** Row shape of `public.reports` columns needed to build pulse points and check history. */
export interface ReportPulseRow {
  id: string;
  run_id: string;
  paper_id: string;
  run_type: RunType;
  overall_status: ReportOverallStatus | null;
  public_label: string | null;
  reason_code: string | null;
  achieved_level: number | null;
  checked_at: string;
  /** Optional plain-language note extracted from report JSON when available. */
  summary_note?: string | null;
}

/** Row shape of `public.runs` columns needed for `check_failed` gaps and running checks. */
export interface RunPulseRow {
  id: string;
  paper_id: string;
  run_type: RunType;
  stage: string;
  outcome: FinalState | null;
  reason_code: string | null;
  closed_reason: "reported" | "check_failed" | null;
  failed_at: string | null;
  failed_stage: string | null;
  failed_service: string | null;
  created_at: string;
  closed_at: string | null;
}

/** Stored state fields accepted when resolving a pulse-history stroke (`beat`, `flat`, `lift`). */
export interface PulseStateInput {
  public_label?: string | null;
  overall_status?: ReportOverallStatus | null;
  outcome?: FinalState | CheckOutcome | null;
  closed_reason?: "reported" | "check_failed" | null;
  job_status?: string | null;
}

/** Mapped view props for a single paper's status badge, reason code and failed-check note. */
export interface PaperStatusView {
  paperId: string;
  /** Props for `StatusBadge`, or null when the row carries no public label (confidential). */
  badge: StatusBadgeProps | null;
  /** Verbatim `paper_status.public_label` (never computed). */
  publicLabel: string | null;
  /** Verbatim `paper_status.reason_code`, shown alongside the label when present. */
  reasonCode: string | null;
  /** ISO calendar date (`YYYY-MM-DD`) of the producing check, or null when unchecked. */
  checkedAt: string | null;
  /** Raw timestamp of `paper_status.checked_at`. */
  checkedAtTimestamp: string | null;
  /** Props for `FailedCheckNote`, or null when no check failed after the latest report. */
  failedCheckNote: FailedCheckNoteProps | null;
  /** ISO calendar date (`YYYY-MM-DD`) of `last_check_failed_at`, or null. */
  lastCheckFailedAt: string | null;
  /** True when the paper has no completed check (`checked_at` is null). */
  isUnchecked: boolean;
}

/** Combined pulse and status props for a single paper page or report header. */
export interface PaperPulseBundle {
  status: PaperStatusView | null;
  pulseLine: PulseLineProps;
  pulseHistory: PulseHistoryProps;
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/** Format an ISO calendar date or `timestamptz` string as UTC `YYYY-MM-DD`, or null if invalid. */
export function toIsoDate(timestamp: string | null | undefined): string | null {
  if (!timestamp) return null;
  const trimmed = timestamp.trim();
  if (trimmed === "") return null;
  if (ISO_DATE_RE.test(trimmed)) return trimmed;
  const ms = Date.parse(trimmed);
  if (Number.isNaN(ms)) return null;
  return new Date(ms).toISOString().slice(0, 10);
}

function parseTimestampMs(timestamp: string | null | undefined): number | null {
  if (!timestamp) return null;
  const trimmed = timestamp.trim();
  if (trimmed === "") return null;
  const ms = ISO_DATE_RE.test(trimmed) ? Date.parse(`${trimmed}T00:00:00Z`) : Date.parse(trimmed);
  return Number.isNaN(ms) ? null : ms;
}

function isVerificationLevel(value: number | null | undefined): value is VerificationLevel {
  return value === 0 || value === 1 || value === 2 || value === 3;
}

function isReportOverallStatus(value: string): value is ReportOverallStatus {
  return (
    value === "working" ||
    value === "repairable" ||
    value === "unrepairable" ||
    value === "data_missing"
  );
}

function isFinalOrCheckOutcome(value: string): value is FinalState | CheckOutcome {
  return (
    value === "beat" ||
    value === "flat" ||
    value === "lift" ||
    value === "working" ||
    value === "repaired" ||
    value === "unrepairable" ||
    value === "data_missing"
  );
}

function stageLabelFor(stage: string): string {
  const found = STAGES.find((entry) => entry.id === stage);
  return found ? found.label : stage.replaceAll("_", " ");
}

function stageIdFor(stage: string): StageId {
  const found = STAGES.find((entry) => entry.id === stage);
  return found ? found.id : "queued";
}

/**
 * Map a stored report or run state to a pulse-history stroke (`beat`, `flat`, `lift`), or null
 * when the state does not represent a finished or failed check (e.g. "Not checked yet").
 *
 * Mapping follows web-panel R9.2 and DESIGN.md section 6:
 * - "Reproducible" / "Reproducible with a tested fix" (or `working` / `repairable` / `repaired`) -> `beat`
 * - "Not automatically repairable" / "Code or data unavailable" (or `unrepairable` / `data_missing`) -> `flat`
 * - `check_failed` run or job -> `lift`
 * - "Not checked yet" or unknown -> `null`
 */
export function reportStateToOutcome(state: PulseStateInput): CheckOutcome | null {
  if (
    state.closed_reason === "check_failed" ||
    state.job_status === "check_failed" ||
    state.outcome === "lift"
  ) {
    return "lift";
  }

  if (state.public_label !== undefined && state.public_label !== null) {
    const key = labelKeyFor(state.public_label);
    if (key === "reproducible" || key === "reproducible_fixed") return "beat";
    if (key === "not_repairable" || key === "unavailable") return "flat";
    if (key === "not_checked") return null;
  }

  if (state.overall_status !== undefined && state.overall_status !== null) {
    if (state.overall_status === "working" || state.overall_status === "repairable") return "beat";
    if (state.overall_status === "unrepairable" || state.overall_status === "data_missing") {
      return "flat";
    }
  }

  if (state.outcome !== undefined && state.outcome !== null) {
    if (state.outcome === "beat" || state.outcome === "flat") {
      return state.outcome;
    }
    if (state.outcome === "working" || state.outcome === "repaired") return "beat";
    if (state.outcome === "unrepairable" || state.outcome === "data_missing") return "flat";
  }

  return null;
}

/**
 * Map `paper_status.public_label` verbatim to `StatusBadge` props.
 * Returns `null` when `public_label` is null or empty (e.g. confidential reports), never computing
 * or substituting a label.
 */
export function toStatusBadgeProps(
  status: Pick<PaperStatusRow, "public_label">,
  options?: { size?: StatusSize; showGlyph?: boolean; className?: string },
): StatusBadgeProps | null {
  if (status.public_label === null || status.public_label.length === 0) return null;
  const props: StatusBadgeProps = { label: status.public_label };
  if (options?.size !== undefined) props.size = options.size;
  if (options?.showGlyph !== undefined) props.showGlyph = options.showGlyph;
  if (options?.className !== undefined) props.className = options.className;
  return props;
}

/**
 * Map `paper_status.last_check_failed_at` to neutral `FailedCheckNote` props (`YYYY-MM-DD`).
 * Returns `null` when no check failed after the latest report.
 */
export function toFailedCheckNoteProps(
  status: Pick<PaperStatusRow, "last_check_failed_at">,
  options?: { showStroke?: boolean; explain?: boolean; className?: string },
): FailedCheckNoteProps | null {
  const date = toIsoDate(status.last_check_failed_at);
  if (date === null) return null;
  const props: FailedCheckNoteProps = { date };
  if (options?.showStroke !== undefined) props.showStroke = options.showStroke;
  if (options?.explain !== undefined) props.explain = options.explain;
  if (options?.className !== undefined) props.className = options.className;
  return props;
}

/** Map a `paper_status` row to verbatim badge props, reason code and optional failed-check note. */
export function toPaperStatusView(
  row: PaperStatusRow,
  options?: {
    badgeSize?: StatusSize;
    explainFailedCheck?: boolean;
    showFailedCheckStroke?: boolean;
  },
): PaperStatusView {
  const checkedAt = toIsoDate(row.checked_at);
  const lastCheckFailedAt = toIsoDate(row.last_check_failed_at);
  return {
    paperId: row.paper_id,
    badge: toStatusBadgeProps(row, { size: options?.badgeSize }),
    publicLabel: row.public_label,
    reasonCode: row.reason_code,
    checkedAt,
    checkedAtTimestamp: row.checked_at,
    failedCheckNote: toFailedCheckNoteProps(row, {
      explain: options?.explainFailedCheck,
      showStroke: options?.showFailedCheckStroke,
    }),
    lastCheckFailedAt,
    isUnchecked: checkedAt === null,
  };
}

interface TimelineEntry {
  id: string;
  timestampMs: number;
  date: string;
  outcome: CheckOutcome;
  note: string;
  level?: VerificationLevel;
  fixed?: boolean;
}

function isFixedReport(report: ReportPulseRow): boolean {
  if (report.overall_status === "repairable") return true;
  if (report.public_label !== null && labelKeyFor(report.public_label) === "reproducible_fixed") {
    return true;
  }
  return false;
}

function reportCheckNote(report: ReportPulseRow, outcome: CheckOutcome, fixed: boolean): string {
  const explicit = report.summary_note?.trim();
  if (explicit) return explicit;
  if (report.public_label !== null && report.public_label.length > 0) {
    return report.reason_code
      ? `${report.public_label} (${report.reason_code}).`
      : `${report.public_label}.`;
  }
  if (outcome === "beat") {
    return fixed ? "The notebook ran after a tested fix." : "The notebook ran.";
  }
  return "The notebook did not run.";
}

function failedRunCheckNote(run: RunPulseRow): string {
  if (run.failed_service) {
    return `Did not finish (${run.failed_service}). The label stays unchanged.`;
  }
  if (run.failed_stage) {
    return `Did not finish during ${stageLabelFor(run.failed_stage).toLowerCase()}. The label stays unchanged.`;
  }
  return "Did not finish. The label stays unchanged.";
}

function collectTimelineEntries(
  reports: readonly ReportPulseRow[],
  failedRuns: readonly RunPulseRow[],
): TimelineEntry[] {
  const entries: TimelineEntry[] = [];

  for (const report of reports) {
    // `link_pulse` reports repeat the latest code-pulse status (reports R1.5) and do not add
    // a new code-check point to the pulse history.
    if (report.run_type === "link_pulse") continue;
    const outcome = reportStateToOutcome({
      public_label: report.public_label,
      overall_status: report.overall_status,
    });
    const timestampMs = parseTimestampMs(report.checked_at);
    const date = toIsoDate(report.checked_at);
    if (outcome === null || timestampMs === null || date === null) continue;
    const fixed = isFixedReport(report);
    const entry: TimelineEntry = {
      id: report.id,
      timestampMs,
      date,
      outcome,
      note: reportCheckNote(report, outcome, fixed),
    };
    if (isVerificationLevel(report.achieved_level)) entry.level = report.achieved_level;
    if (fixed) entry.fixed = true;
    entries.push(entry);
  }

  for (const run of failedRuns) {
    if (run.closed_reason !== "check_failed") continue;
    const rawTime = run.failed_at ?? run.closed_at ?? run.created_at;
    const timestampMs = parseTimestampMs(rawTime);
    const date = toIsoDate(rawTime);
    if (timestampMs === null || date === null) continue;
    entries.push({
      id: run.id,
      timestampMs,
      date,
      outcome: "lift",
      note: failedRunCheckNote(run),
    });
  }

  entries.sort((a, b) => a.timestampMs - b.timestampMs || a.id.localeCompare(b.id));
  return entries;
}

/**
 * Build oldest-first `PulsePoint[]` from stored `reports` and `check_failed` `runs`, keeping at
 * most the newest `limit` points (`PANEL_BOARD_PULSE_POINTS`, default 12; web-panel R9.2).
 */
export function buildPulsePoints(input: {
  reports: readonly ReportPulseRow[];
  failedRuns?: readonly RunPulseRow[];
  limit?: number;
}): PulsePoint[] {
  const limit = input.limit ?? DEFAULT_BOARD_PULSE_POINTS;
  if (limit <= 0) return [];
  const entries = collectTimelineEntries(input.reports, input.failedRuns ?? []);
  return entries.slice(-limit).map(({ date, outcome }) => ({ date, outcome }));
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value : null;
}

/**
 * Parse the `pulse_points` JSONB array returned by `public.public_board()` into typed
 * `PulsePoint[]` (oldest first, at most `limit` newest points). Accepts both normalized
 * `{ date, outcome }` objects and stored state records (`checked_at`, `public_label`,
 * `overall_status`, `closed_reason`, `state`).
 */
export function parsePulsePoints(
  raw: unknown,
  limit: number = DEFAULT_BOARD_PULSE_POINTS,
): PulsePoint[] {
  if (!Array.isArray(raw) || limit <= 0) return [];
  const points: PulsePoint[] = [];

  for (const item of raw) {
    const rec = asRecord(item);
    if (!rec) continue;
    const rawDate = asString(rec.date) ?? asString(rec.checked_at) ?? asString(rec.failed_at);
    const date = toIsoDate(rawDate);
    if (!date) continue;

    const rawPublicLabel = asString(rec.public_label);
    const rawOverall = asString(rec.overall_status);
    const rawOutcome = asString(rec.outcome);
    const rawClosedReason = asString(rec.closed_reason);
    const rawJobStatus = asString(rec.job_status);
    const rawState = asString(rec.state);

    let outcome = reportStateToOutcome({
      public_label: rawPublicLabel,
      overall_status: rawOverall && isReportOverallStatus(rawOverall) ? rawOverall : null,
      outcome: rawOutcome && isFinalOrCheckOutcome(rawOutcome) ? rawOutcome : null,
      closed_reason:
        rawClosedReason === "check_failed" || rawClosedReason === "reported"
          ? rawClosedReason
          : null,
      job_status: rawJobStatus,
    });

    if (outcome === null && rawState !== null) {
      outcome = reportStateToOutcome({
        public_label: rawState,
        overall_status: isReportOverallStatus(rawState) ? rawState : null,
        outcome: isFinalOrCheckOutcome(rawState) ? rawState : null,
        closed_reason: rawState === "check_failed" ? "check_failed" : null,
      });
    }

    if (outcome !== null) points.push({ date, outcome });
  }

  return points.slice(-limit);
}

/** Build `PulseLine` props from pulse points and an optional running flag. */
export function toPulseLineProps(
  points: readonly PulsePoint[],
  options?: { running?: boolean; limit?: number; className?: string },
): PulseLineProps {
  const limit = options?.limit ?? DEFAULT_BOARD_PULSE_POINTS;
  const sliced = limit <= 0 ? [] : points.slice(-limit);
  const props: PulseLineProps = { points: sliced };
  if (options?.running !== undefined) props.running = options.running;
  if (options?.className !== undefined) props.className = options.className;
  return props;
}

/** Build numbered, oldest-first `PulseCheck[]` for `PulseHistory`. */
export function buildPulseChecks(input: {
  reports: readonly ReportPulseRow[];
  failedRuns?: readonly RunPulseRow[];
}): PulseCheck[] {
  const entries = collectTimelineEntries(input.reports, input.failedRuns ?? []);
  return entries.map((entry, index) => {
    const check: PulseCheck = {
      id: entry.id,
      n: index + 1,
      date: entry.date,
      outcome: entry.outcome,
      note: entry.note,
    };
    if (entry.level !== undefined) check.level = entry.level;
    if (entry.fixed) check.fixed = true;
    return check;
  });
}

/** Map an open run (`closed_reason === null`) to `RunningCheck`, or null when no check runs. */
export function toRunningCheck(
  openRun: RunPulseRow | null | undefined,
  completedCount: number,
): RunningCheck | null {
  if (!openRun || openRun.closed_reason !== null) return null;
  return {
    n: completedCount + 1,
    startedAt: openRun.created_at,
    stageId: stageIdFor(openRun.stage),
    stageLabel: stageLabelFor(openRun.stage),
  };
}

/** Build a neutral, data-counted summary sentence for `PulseHistory` (DESIGN.md §11). */
export function buildHistorySummary(
  checks: readonly PulseCheck[],
  running: RunningCheck | null,
): string {
  if (checks.length === 0) {
    return running
      ? `No check has finished yet. Check ${running.n} is running now.`
      : "No check has finished for this paper yet.";
  }

  let beats = 0;
  let flats = 0;
  let lifts = 0;
  for (const check of checks) {
    if (check.outcome === "beat") beats += 1;
    else if (check.outcome === "flat") flats += 1;
    else lifts += 1;
  }

  const parts: string[] = [];
  if (beats > 0) parts.push(`${plural(beats, "check")} where the notebook ran`);
  if (flats > 0) parts.push(`${plural(flats, "check")} where it did not run`);
  if (lifts > 0) parts.push(`${plural(lifts, "check")} that did not finish`);

  const base = `${plural(checks.length, "check")} since ${checks[0].date}: ${parts.join(", ")}.`;
  return running ? `${base} Check ${running.n} is running now.` : base;
}

/** Build complete `PulseHistory` props from stored reports, failed runs and optional open run. */
export function toPulseHistoryProps(input: {
  reports: readonly ReportPulseRow[];
  failedRuns?: readonly RunPulseRow[];
  openRun?: RunPulseRow | null;
  asOf?: string;
  summary?: string;
  headingId?: string;
  className?: string;
}): PulseHistoryProps {
  const checks = buildPulseChecks({
    reports: input.reports,
    failedRuns: input.failedRuns,
  });
  const running = toRunningCheck(input.openRun, checks.length);
  const asOf = toIsoDate(input.asOf) ?? new Date().toISOString().slice(0, 10);
  const summary = input.summary ?? buildHistorySummary(checks, running);

  const props: PulseHistoryProps = { checks, running, asOf, summary };
  if (input.headingId !== undefined) props.headingId = input.headingId;
  if (input.className !== undefined) props.className = input.className;
  return props;
}

/* ------------------------------------------------------------------ Supabase RLS queries */

function resolveBoardPulseLimit(override?: number): number {
  if (override !== undefined) return override;
  return serverEnv().boardPulsePoints;
}

/** Read one row of `public.paper_status` through the caller's RLS-checked client. */
export async function fetchPaperStatus(
  client: SupabaseClient,
  paperId: string,
): Promise<PaperStatusRow | null> {
  const { data, error } = await client
    .from("paper_status")
    .select(PAPER_STATUS_COLUMNS)
    .eq("paper_id", paperId)
    .maybeSingle();
  if (error) throw new Error(`Reading paper_status failed: ${error.message}`);
  return (data as PaperStatusRow | null) ?? null;
}

/** Batch-read `public.paper_status` rows for a list of paper IDs through RLS. */
export async function fetchPaperStatuses(
  client: SupabaseClient,
  paperIds: readonly string[],
): Promise<Map<string, PaperStatusRow>> {
  const out = new Map<string, PaperStatusRow>();
  if (paperIds.length === 0) return out;

  const { data, error } = await client
    .from("paper_status")
    .select(PAPER_STATUS_COLUMNS)
    .in("paper_id", [...paperIds]);
  if (error) throw new Error(`Reading paper_status failed: ${error.message}`);

  for (const row of (data ?? []) as PaperStatusRow[]) {
    out.set(row.paper_id, row);
  }
  return out;
}

/**
 * Batch-read `reports` and `runs` for a board of papers through RLS and build `PulseLine` props
 * per paper (last `PANEL_BOARD_PULSE_POINTS` points, oldest first, plus live running flag).
 */
export async function fetchBoardPulseLines(
  client: SupabaseClient,
  paperIds: readonly string[],
  options?: { limit?: number },
): Promise<Map<string, PulseLineProps>> {
  const out = new Map<string, PulseLineProps>();
  if (paperIds.length === 0) return out;

  const limit = resolveBoardPulseLimit(options?.limit);
  const ids = [...paperIds];

  const [reportsRes, runsRes] = await Promise.all([
    client
      .from("reports")
      .select(REPORT_PULSE_COLUMNS)
      .in("paper_id", ids)
      .in("run_type", ["code_pulse", "full_replication"])
      .order("checked_at", { ascending: true }),
    client
      .from("runs")
      .select(RUN_PULSE_COLUMNS)
      .in("paper_id", ids)
      .or("closed_reason.eq.check_failed,closed_reason.is.null")
      .order("created_at", { ascending: true }),
  ]);

  if (reportsRes.error) throw new Error(`Reading reports failed: ${reportsRes.error.message}`);
  if (runsRes.error) throw new Error(`Reading runs failed: ${runsRes.error.message}`);

  const reportsByPaper = new Map<string, ReportPulseRow[]>();
  for (const report of (reportsRes.data ?? []) as ReportPulseRow[]) {
    const list = reportsByPaper.get(report.paper_id) ?? [];
    list.push(report);
    reportsByPaper.set(report.paper_id, list);
  }

  const failedByPaper = new Map<string, RunPulseRow[]>();
  const runningPapers = new Set<string>();
  for (const run of (runsRes.data ?? []) as RunPulseRow[]) {
    if (run.closed_reason === "check_failed") {
      const list = failedByPaper.get(run.paper_id) ?? [];
      list.push(run);
      failedByPaper.set(run.paper_id, list);
    } else if (run.closed_reason === null) {
      runningPapers.add(run.paper_id);
    }
  }

  for (const paperId of ids) {
    const points = buildPulsePoints({
      reports: reportsByPaper.get(paperId) ?? [],
      failedRuns: failedByPaper.get(paperId) ?? [],
      limit,
    });
    out.set(
      paperId,
      toPulseLineProps(points, { running: runningPapers.has(paperId), limit }),
    );
  }
  return out;
}

/**
 * Fetch `paper_status`, code-check `reports`, failed `runs` and any open run for one paper
 * through RLS, returning ready-to-render props for `StatusBadge`, `FailedCheckNote`, `PulseLine`
 * and `PulseHistory`.
 */
export async function fetchPaperPulseHistory(
  client: SupabaseClient,
  paperId: string,
  options?: { asOf?: string; limit?: number },
): Promise<PaperPulseBundle> {
  const limit = resolveBoardPulseLimit(options?.limit);

  const [statusRow, reportsRes, runsRes] = await Promise.all([
    fetchPaperStatus(client, paperId),
    client
      .from("reports")
      .select(REPORT_PULSE_COLUMNS)
      .eq("paper_id", paperId)
      .in("run_type", ["code_pulse", "full_replication"])
      .order("checked_at", { ascending: true }),
    client
      .from("runs")
      .select(RUN_PULSE_COLUMNS)
      .eq("paper_id", paperId)
      .or("closed_reason.eq.check_failed,closed_reason.is.null")
      .order("created_at", { ascending: true }),
  ]);

  if (reportsRes.error) throw new Error(`Reading reports failed: ${reportsRes.error.message}`);
  if (runsRes.error) throw new Error(`Reading runs failed: ${runsRes.error.message}`);

  const reports = (reportsRes.data ?? []) as ReportPulseRow[];
  const runs = (runsRes.data ?? []) as RunPulseRow[];
  const failedRuns = runs.filter((run) => run.closed_reason === "check_failed");
  const openRuns = runs.filter((run) => run.closed_reason === null);
  const openRun = openRuns.length > 0 ? openRuns[openRuns.length - 1] : null;

  const points = buildPulsePoints({ reports, failedRuns, limit });
  return {
    status: statusRow ? toPaperStatusView(statusRow) : null,
    pulseLine: toPulseLineProps(points, { running: openRun !== null, limit }),
    pulseHistory: toPulseHistoryProps({
      reports,
      failedRuns,
      openRun,
      asOf: options?.asOf,
    }),
  };
}
