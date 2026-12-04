// Typed reads and pure view builders for the run timeline (web-panel design.md, Run timeline and
// stage logs; R13, R13.8, R19). Safe to import from Server Components, Route Handlers, Client
// Components and Playwright unit tests (no server-only or next/server imports).
import type { SupabaseClient } from "@supabase/supabase-js";

import { STAGES } from "@/lib/labels";
import { checkLogKey, isUuid } from "@/lib/signed-url-keys";
import type { StageId, StageState, TimelineStage } from "@/lib/types";

export type RunRow = {
  id: string;
  paper_id: string | null;
  job_id: string;
  target_id: string | null;
  journal_space_id: string | null;
  run_type: string;
  requested_level: number | null;
  achieved_level: number | null;
  stage: string;
  confidential: boolean;
  outcome: string | null;
  reason_code: string | null;
  closed_reason: string | null;
  failed_at: string | null;
  failed_stage: string | null;
  failed_service: string | null;
  created_at: string;
  closed_at: string | null;
  elapsed_s: number | string | null;
  active_s: number | string | null;
  cost_usd: number | string | null;
};

export type RunStageRow = {
  id: string;
  run_id: string;
  stage: string;
  started_at: string | null;
  ended_at: string | null;
  duration_s: number | string | null;
  outcome: string | null;
  error_class: string | null;
  reason_code: string | null;
  log_store: string | null;
  log_key: string | null;
  cost_usd: number | string | null;
};

export type RunJobRow = {
  id: string;
  kind: string;
  status: string;
  attempt_count: number;
  updated_at: string;
};

export type RunPaperRow = {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  confidential: boolean;
};

export type StageLogStatus = "available" | "deleted" | "unavailable" | "pending" | "none";

export interface RunTimelineStageDetail {
  /** State-machine stage id (`queued`, `resolving`, ...). */
  stageId: StageId;
  /** Human-readable stage title (`Building environment`, ...). */
  label: string;
  /** Database row id of the latest `run_stages` record for this stage, or null if not recorded yet. */
  recordId: string | null;
  state: StageState;
  outcome: string | null;
  reasonCode: string | null;
  errorClass: string | null;
  startedAt: string | null;
  endedAt: string | null;
  durationS: number | null;
  costUsd: number | null;
  logStore: string | null;
  logKey: string | null;
  logStatus: StageLogStatus;
  /** Number of `run_stages` rows recorded for this stage (e.g. > 1 on retries). */
  attemptCount: number;
}

export interface RunTimelineSnapshot {
  run: {
    id: string;
    paperId: string | null;
    runType: string;
    stage: string;
    confidential: boolean;
    closedReason: string | null;
    /** Always null when the run or its job ended `check_failed` (R13.7). */
    outcome: string | null;
    reasonCode: string | null;
    createdAt: string;
    closedAt: string | null;
    failedAt: string | null;
    failedStage: string | null;
    failedService: string | null;
    isCheckFailed: boolean;
    retryCount: number;
    totalDurationS: number | null;
    totalCostUsd: number | null;
  };
  paper: RunPaperRow | null;
  reportId: string | null;
  /** Props passed directly to `components/timeline/Timeline.tsx`. */
  timelineStages: TimelineStage[];
  /** Per-stage details in state-machine order, with `repairing` included only when present. */
  stages: RunTimelineStageDetail[];
  /** Number of recorded `run_stages` rows returned by the database. */
  recordedRowCount: number;
}

export interface LogTailResult {
  text: string;
  totalLines: number;
  truncated: boolean;
}

const STAGE_INDEX = new Map<string, number>(STAGES.map((item, idx) => [item.id, idx]));

const RUN_TYPE_LABELS: Record<string, string> = {
  link_pulse: "Link pulse",
  code_pulse: "Code pulse",
  full_replication: "Full replication",
};

const OUTCOME_LABELS: Record<string, string> = {
  working: "Working",
  repaired: "Repaired",
  unrepairable: "Unrepairable",
  data_missing: "Data missing",
};

export function formatRunType(runType: string): string {
  return RUN_TYPE_LABELS[runType] ?? runType;
}

export function formatRunOutcome(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome;
}

export function stageLabel(stageId: string): string {
  const match = STAGES.find((s) => s.id === stageId);
  return match ? match.label : stageId;
}

export function parseNumber(value: number | string | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const num = typeof value === "number" ? value : Number(value);
  return Number.isFinite(num) ? num : null;
}

/** Format a duration in seconds cleanly for tabular display (e.g. `12.5 s`, `2m 5s`, `1h 2m 5s`). */
export function formatDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "Not recorded";
  if (seconds < 60) {
    const rounded = Math.round(seconds * 10) / 10;
    return `${Number.isInteger(rounded) ? rounded.toFixed(0) : rounded.toFixed(1)} s`;
  }
  const totalWholeSeconds = Math.round(seconds);
  const hours = Math.floor(totalWholeSeconds / 3600);
  const minutes = Math.floor((totalWholeSeconds % 3600) / 60);
  const remSeconds = totalWholeSeconds % 60;
  if (hours > 0) {
    return `${hours}h ${minutes}m ${remSeconds}s`;
  }
  return `${minutes}m ${remSeconds}s`;
}

/**
 * Format a USD cost as recorded (`numeric(12, 4)`), preserving sub-cent precision when non-zero
 * so small stage costs are never rounded down to `$0.00`.
 */
export function formatCostUsd(usd: number | null): string {
  if (usd === null || !Number.isFinite(usd) || usd < 0) return "Not recorded";
  if (usd === 0) return "$0.00";
  const fixed4 = usd.toFixed(4);
  const trimmed = fixed4.replace(/0+$/, "");
  const decimalPart = trimmed.split(".")[1] ?? "";
  if (decimalPart.length <= 2) {
    return `$${usd.toFixed(2)}`;
  }
  return `$${trimmed}`;
}

/** Format an ISO timestamp as `YYYY-MM-DD HH:MM:SS UTC` while preserving ISO date order. */
export function formatTimestampUtc(iso: string | null): string | null {
  if (!iso) return null;
  const parsed = Date.parse(iso);
  if (Number.isNaN(parsed)) return iso;
  const normalized = new Date(parsed).toISOString();
  return `${normalized.slice(0, 10)} ${normalized.slice(11, 19)} UTC`;
}

/** Keep only the last `maxLines` lines of a plain-text log. */
export function tailLogText(raw: string, maxLines: number): LogTailResult {
  const limit = Math.max(1, Math.floor(maxLines));
  const normalized = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const withoutTrailingNewline = normalized.endsWith("\n")
    ? normalized.slice(0, -1)
    : normalized;
  if (withoutTrailingNewline === "") {
    return { text: "", totalLines: 0, truncated: false };
  }
  const lines = withoutTrailingNewline.split("\n");
  if (lines.length <= limit) {
    return { text: lines.join("\n"), totalLines: lines.length, truncated: false };
  }
  return {
    text: lines.slice(-limit).join("\n"),
    totalLines: lines.length,
    truncated: true,
  };
}

/** Stable cache key for a stage's stored log pointer so stale tails are never reused after updates. */
export function stageLogCacheKey(stage: {
  recordId: string | null;
  logStore: string | null;
  logKey: string | null;
}): string | null {
  if (!stage.recordId) return null;
  return `${stage.recordId}:${stage.logStore ?? ""}:${stage.logKey ?? ""}`;
}

function sortStageRows(rows: readonly RunStageRow[]): RunStageRow[] {
  return [...rows].sort((a, b) => {
    const aStart = a.started_at ?? a.ended_at ?? "\uffff";
    const bStart = b.started_at ?? b.ended_at ?? "\uffff";
    if (aStart !== bStart) return aStart < bStart ? -1 : 1;
    const aEnd = a.ended_at ?? "\uffff";
    const bEnd = b.ended_at ?? "\uffff";
    if (aEnd !== bEnd) return aEnd < bEnd ? -1 : 1;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  });
}

function sumNullable(values: readonly (number | null)[]): number | null {
  let hasAny = false;
  let total = 0;
  for (const value of values) {
    if (value !== null) {
      hasAny = true;
      total += value;
    }
  }
  return hasAny ? total : null;
}

/** Build the ordered timeline and per-stage detail model from stored database rows (R13.1-R13.8). */
export function buildRunTimeline(input: {
  run: RunRow;
  stages: readonly RunStageRow[];
  job: RunJobRow | null;
  paper: RunPaperRow | null;
  reportId: string | null;
}): RunTimelineSnapshot {
  const { run, job, paper, reportId } = input;
  const sortedRows = sortStageRows(input.stages);

  const isCheckFailed = run.closed_reason === "check_failed" || job?.status === "check_failed";
  const failedAt = isCheckFailed ? (run.failed_at ?? run.closed_at ?? job?.updated_at ?? null) : null;
  const retryCount = job?.attempt_count ?? 0;

  const rowsByStage = new Map<string, RunStageRow[]>();
  for (const row of sortedRows) {
    const list = rowsByStage.get(row.stage);
    if (list) {
      list.push(row);
    } else {
      rowsByStage.set(row.stage, [row]);
    }
  }

  // R13.1: list stages in state-machine order, including `repairing` only when present.
  const hasRepairing =
    run.stage === "repairing" ||
    run.failed_stage === "repairing" ||
    rowsByStage.has("repairing");
  const visibleStageDefs = STAGES.filter((def) => def.id !== "repairing" || hasRepairing);

  const runStageIndex = STAGE_INDEX.get(run.stage) ?? -1;
  const failedStageIndex = run.failed_stage ? (STAGE_INDEX.get(run.failed_stage) ?? -1) : -1;

  const stageDetails: RunTimelineStageDetail[] = [];
  const timelineStages: TimelineStage[] = [];

  for (const def of visibleStageDefs) {
    const matching = rowsByStage.get(def.id) ?? [];
    const thisIndex = STAGE_INDEX.get(def.id) ?? 0;

    if (matching.length > 0) {
      const latest = matching[matching.length - 1];
      const durationS = sumNullable(matching.map((r) => parseNumber(r.duration_s)));
      const costUsd = sumNullable(matching.map((r) => parseNumber(r.cost_usd)));

      let state: StageState;
      if (latest.outcome === "skipped") {
        state = "skipped";
      } else if (
        latest.ended_at !== null ||
        (latest.outcome !== null && latest.outcome !== "running")
      ) {
        state = "done";
      } else if (isCheckFailed || run.closed_reason !== null) {
        state = "skipped";
      } else {
        state = "running";
      }

      let logStatus: StageLogStatus;
      if (latest.log_key === null) {
        if (
          state === "running" &&
          durationS === null &&
          costUsd === null &&
          latest.ended_at === null &&
          latest.outcome === null
        ) {
          logStatus = "pending";
        } else {
          // R13.6: cleared log location (confidential cleanup) shows "log deleted" with duration & cost kept.
          logStatus = "deleted";
        }
      } else {
        // R13.8: validate store (`main` or `reports`) and strict `logs/<run_id>/` prefix without traversal.
        const check = checkLogKey(run.id, latest.log_store, latest.log_key);
        logStatus = check.ok ? "available" : "unavailable";
      }

      let note: string | undefined;
      if (state === "running") {
        note = undefined;
      } else if (state === "skipped") {
        note = latest.reason_code ?? latest.outcome ?? "skipped";
      } else {
        const parts: string[] = [];
        if (durationS !== null) parts.push(formatDuration(durationS));
        if (costUsd !== null) parts.push(formatCostUsd(costUsd));
        if (parts.length > 0) {
          note = parts.join(", ");
        } else if (!isCheckFailed && latest.outcome) {
          note = latest.outcome;
        }
      }

      stageDetails.push({
        stageId: def.id,
        label: def.label,
        recordId: latest.id,
        state,
        outcome: isCheckFailed ? null : latest.outcome,
        reasonCode: latest.reason_code,
        errorClass: latest.error_class,
        startedAt: matching[0].started_at,
        endedAt: latest.ended_at,
        durationS,
        costUsd,
        logStore: latest.log_store,
        logKey: latest.log_key,
        logStatus,
        attemptCount: matching.length,
      });

      timelineStages.push({
        id: def.id,
        label: def.label,
        state,
        note,
      });
      continue;
    }

    // No `run_stages` row yet for this stage: derive state from run progress.
    let state: StageState;
    let note: string | undefined;

    if (isCheckFailed) {
      if (def.id === "queued" && runStageIndex > 0) {
        state = "done";
      } else if (run.failed_stage && def.id === run.failed_stage) {
        state = "skipped";
        note = "stopped";
      } else if (
        (failedStageIndex >= 0 && thisIndex < failedStageIndex) ||
        (failedStageIndex < 0 && runStageIndex >= 0 && thisIndex < runStageIndex)
      ) {
        state = "skipped";
        note = "skipped";
      } else {
        state = "skipped";
        note = "not reached";
      }
    } else if (run.closed_reason === "reported") {
      if (def.id === "queued") {
        state = "done";
      } else {
        state = "skipped";
        note = "not needed";
      }
    } else if (def.id === run.stage) {
      state = "running";
    } else if (runStageIndex >= 0 && thisIndex < runStageIndex) {
      if (def.id === "queued") {
        state = "done";
      } else {
        state = "skipped";
        note = "skipped";
      }
    } else {
      state = "waiting";
    }

    stageDetails.push({
      stageId: def.id,
      label: def.label,
      recordId: null,
      state,
      outcome: null,
      reasonCode: null,
      errorClass: null,
      startedAt: null,
      endedAt: null,
      durationS: null,
      costUsd: null,
      logStore: null,
      logKey: null,
      logStatus: "none",
      attemptCount: 0,
    });

    timelineStages.push({
      id: def.id,
      label: def.label,
      state,
      note,
    });
  }

  const stageDurationSum = sumNullable(sortedRows.map((r) => parseNumber(r.duration_s)));
  const stageCostSum = sumNullable(sortedRows.map((r) => parseNumber(r.cost_usd)));
  const totalDurationS = parseNumber(run.elapsed_s) ?? stageDurationSum;
  const totalCostUsd = parseNumber(run.cost_usd) ?? stageCostSum;

  return {
    run: {
      id: run.id,
      paperId: run.paper_id,
      runType: run.run_type,
      stage: run.stage,
      confidential: run.confidential,
      closedReason: run.closed_reason,
      outcome: isCheckFailed ? null : run.outcome,
      reasonCode: isCheckFailed ? null : run.reason_code,
      createdAt: run.created_at,
      closedAt: run.closed_at,
      failedAt,
      failedStage: run.failed_stage,
      failedService: run.failed_service,
      isCheckFailed,
      retryCount,
      totalDurationS,
      totalCostUsd,
    },
    paper,
    reportId,
    timelineStages,
    stages: stageDetails,
    recordedRowCount: sortedRows.length,
  };
}

/**
 * Read a run, its stages, its job and optional paper/report link through the caller's RLS client.
 * Returns `null` when the run id is invalid or not visible to the current user.
 */
export async function fetchRunDataWithClient(
  client: SupabaseClient,
  runId: string,
): Promise<RunTimelineSnapshot | null> {
  if (!isUuid(runId)) return null;

  const { data: runData, error: runError } = await client
    .from("runs")
    .select(
      "id, paper_id, job_id, target_id, journal_space_id, run_type, requested_level, achieved_level, stage, confidential, outcome, reason_code, closed_reason, failed_at, failed_stage, failed_service, created_at, closed_at, elapsed_s, active_s, cost_usd",
    )
    .eq("id", runId)
    .maybeSingle();

  if (runError || !runData) return null;
  const run = runData as RunRow;

  const [stagesRes, jobByIdRes, paperRes, reportRes] = await Promise.all([
    client
      .from("run_stages")
      .select(
        "id, run_id, stage, started_at, ended_at, duration_s, outcome, error_class, reason_code, log_store, log_key, cost_usd",
      )
      .eq("run_id", run.id)
      .order("started_at", { ascending: true, nullsFirst: false })
      .order("ended_at", { ascending: true, nullsFirst: false })
      .order("id", { ascending: true }),
    client
      .from("jobs")
      .select("id, kind, status, attempt_count, updated_at")
      .eq("id", run.job_id)
      .maybeSingle(),
    run.paper_id
      ? client
          .from("papers")
          .select("id, title, doi, arxiv_id, confidential")
          .eq("id", run.paper_id)
          .maybeSingle()
      : Promise.resolve({ data: null, error: null }),
    // Fail-soft so timeline works cleanly even before reports table or report row exists.
    client
      .from("reports")
      .select("id")
      .eq("run_id", run.id)
      .order("checked_at", { ascending: false })
      .limit(1)
      .maybeSingle(),
  ]);

  let job: RunJobRow | null =
    !jobByIdRes.error && jobByIdRes.data ? (jobByIdRes.data as RunJobRow) : null;
  if (!job) {
    const fallbackJobRes = await client
      .from("jobs")
      .select("id, kind, status, attempt_count, updated_at")
      .eq("run_id", run.id)
      .order("updated_at", { ascending: false })
      .limit(1)
      .maybeSingle();
    if (!fallbackJobRes.error && fallbackJobRes.data) {
      job = fallbackJobRes.data as RunJobRow;
    }
  }

  const stages = (!stagesRes.error && stagesRes.data ? stagesRes.data : []) as RunStageRow[];
  const paper = !paperRes.error && paperRes.data ? (paperRes.data as RunPaperRow) : null;
  const reportId =
    !reportRes.error && reportRes.data && typeof (reportRes.data as { id?: unknown }).id === "string"
      ? (reportRes.data as { id: string }).id
      : null;

  return buildRunTimeline({ run, stages, job, paper, reportId });
}
