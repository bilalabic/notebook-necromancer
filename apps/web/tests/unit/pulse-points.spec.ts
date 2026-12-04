// Covers web-panel R9, R19: typed mapping from stored `paper_status`, `reports` and `runs` rows
// to the existing status and pulse component props. Labels are passed through verbatim and never
// computed in the panel; pulse strokes follow DESIGN.md section 6 and R9.2.
import { expect, test } from "@playwright/test";
import type { SupabaseClient } from "@supabase/supabase-js";

import { describePulse } from "../../lib/format";
import { LABELS, LABEL_ORDER } from "../../lib/labels";
import {
  DEFAULT_BOARD_PULSE_POINTS,
  buildHistorySummary,
  buildPulseChecks,
  buildPulsePoints,
  fetchBoardPulseLines,
  fetchPaperPulseHistory,
  fetchPaperStatus,
  fetchPaperStatuses,
  parsePulsePoints,
  reportStateToOutcome,
  toFailedCheckNoteProps,
  toIsoDate,
  toPaperStatusView,
  toPulseHistoryProps,
  toPulseLineProps,
  toRunningCheck,
  toStatusBadgeProps,
  type PaperStatusRow,
  type ReportPulseRow,
  type RunPulseRow,
} from "../../lib/queries/pulse";

const PAPER_ID = "00000000-0000-4000-8000-000000000501";

function syntheticReport(overrides: Partial<ReportPulseRow> & { id: string; checked_at: string }): ReportPulseRow {
  return {
    run_id: `run-${overrides.id}`,
    paper_id: PAPER_ID,
    run_type: "code_pulse",
    overall_status: "working",
    public_label: "Reproducible",
    reason_code: null,
    achieved_level: 1,
    ...overrides,
  };
}

function syntheticRun(overrides: Partial<RunPulseRow> & { id: string }): RunPulseRow {
  return {
    paper_id: PAPER_ID,
    run_type: "code_pulse",
    stage: "reported",
    outcome: null,
    reason_code: null,
    closed_reason: "check_failed",
    failed_at: "2026-11-28T14:20:00Z",
    failed_stage: "building_environment",
    failed_service: null,
    created_at: "2026-11-28T14:00:00Z",
    closed_at: "2026-11-28T14:20:00Z",
    ...overrides,
  };
}

test.describe("Covers web-panel R9, R19: report state to pulse stroke mapping", () => {
  test("maps the five public labels and check_failed runs per R9.2 and DESIGN.md section 6", () => {
    expect(reportStateToOutcome({ public_label: "Reproducible" })).toBe("beat");
    expect(reportStateToOutcome({ public_label: "Reproducible with a tested fix" })).toBe("beat");
    expect(reportStateToOutcome({ public_label: "Not automatically repairable" })).toBe("flat");
    expect(reportStateToOutcome({ public_label: "Code or data unavailable" })).toBe("flat");
    expect(reportStateToOutcome({ public_label: "Not checked yet" })).toBeNull();
    expect(reportStateToOutcome({ closed_reason: "check_failed" })).toBe("lift");
    expect(reportStateToOutcome({ job_status: "check_failed" })).toBe("lift");
  });

  test("maps confidential report overall_status and run outcome without computing a public label", () => {
    expect(reportStateToOutcome({ public_label: null, overall_status: "working" })).toBe("beat");
    expect(reportStateToOutcome({ public_label: null, overall_status: "repairable" })).toBe("beat");
    expect(reportStateToOutcome({ public_label: null, overall_status: "unrepairable" })).toBe("flat");
    expect(reportStateToOutcome({ public_label: null, overall_status: "data_missing" })).toBe("flat");

    expect(reportStateToOutcome({ outcome: "working" })).toBe("beat");
    expect(reportStateToOutcome({ outcome: "repaired" })).toBe("beat");
    expect(reportStateToOutcome({ outcome: "unrepairable" })).toBe("flat");
    expect(reportStateToOutcome({ outcome: "data_missing" })).toBe("flat");

    expect(reportStateToOutcome({ public_label: "Unknown synthetic label" })).toBeNull();
    expect(reportStateToOutcome({})).toBeNull();
  });

  test("check_failed takes precedence as a lifted pen", () => {
    expect(
      reportStateToOutcome({
        closed_reason: "check_failed",
        public_label: "Reproducible",
        overall_status: "working",
      }),
    ).toBe("lift");
  });
});

test.describe("Covers web-panel R9, R19: verbatim paper_status mapping and failed-check notes", () => {
  test("passes every public label and reason code verbatim without recomputing", () => {
    const reasons: Record<string, string | null> = {
      reproducible: null,
      reproducible_fixed: "fix_tested",
      unavailable: "data_missing",
      not_repairable: "no_automatic_fix",
      not_checked: null,
    };

    for (const key of LABEL_ORDER) {
      const row: PaperStatusRow = {
        paper_id: PAPER_ID,
        public_label: LABELS[key].text,
        reason_code: reasons[key],
        checked_at: key === "not_checked" ? null : "2026-11-30T10:15:00Z",
        last_check_failed_at: null,
      };
      const view = toPaperStatusView(row, { badgeSize: "sm" });
      expect(view.badge).toEqual({ label: LABELS[key].text, size: "sm" });
      expect(view.publicLabel).toBe(LABELS[key].text);
      expect(view.reasonCode).toBe(reasons[key]);
      expect(view.failedCheckNote).toBeNull();
      expect(view.isUnchecked).toBe(key === "not_checked");
      expect(view.checkedAt).toBe(key === "not_checked" ? null : "2026-11-30");
    }
  });

  test("never invents or alters a label: verbatim string passes through and null stays null", () => {
    expect(toStatusBadgeProps({ public_label: "Verbatim engine wording" })).toEqual({
      label: "Verbatim engine wording",
    });
    expect(toStatusBadgeProps({ public_label: null })).toBeNull();
    expect(toStatusBadgeProps({ public_label: "" })).toBeNull();

    const confidentialRow: PaperStatusRow = {
      paper_id: PAPER_ID,
      public_label: null,
      reason_code: "fix_tested",
      checked_at: "2026-11-30T10:00:00Z",
      last_check_failed_at: null,
    };
    const view = toPaperStatusView(confidentialRow);
    expect(view.badge).toBeNull();
    expect(view.publicLabel).toBeNull();
    expect(view.reasonCode).toBe("fix_tested");
    expect(view.isUnchecked).toBe(false);
  });

  test("last_check_failed_at produces a neutral note and leaves the stored label unchanged (R9.6)", () => {
    const row: PaperStatusRow = {
      paper_id: PAPER_ID,
      public_label: "Reproducible",
      reason_code: null,
      checked_at: "2026-11-23T09:00:00Z",
      last_check_failed_at: "2026-11-28T23:30:00-02:00",
    };
    const view = toPaperStatusView(row, { explainFailedCheck: false });
    expect(view.badge).toEqual({ label: "Reproducible" });
    expect(view.failedCheckNote).toEqual({ date: "2026-11-29", explain: false });
    expect(view.lastCheckFailedAt).toBe("2026-11-29");
    expect(toFailedCheckNoteProps({ last_check_failed_at: null })).toBeNull();
  });

  test("toIsoDate normalizes ISO dates and timezone-aware timestamps to UTC YYYY-MM-DD", () => {
    expect(toIsoDate("2026-11-28")).toBe("2026-11-28");
    expect(toIsoDate("2026-11-28T14:22:00Z")).toBe("2026-11-28");
    expect(toIsoDate("2026-11-28T23:30:00-02:00")).toBe("2026-11-29");
    expect(toIsoDate("2026-11-28T00:30:00+03:00")).toBe("2026-11-27");
    expect(toIsoDate(null)).toBeNull();
    expect(toIsoDate("")).toBeNull();
    expect(toIsoDate("not-a-date")).toBeNull();
  });
});

test.describe("Covers web-panel R9: pulse point ordering, slicing and JSONB parsing", () => {
  test("merges code reports and check_failed runs oldest-first, skips link_pulse, and slices to 12", () => {
    const reports: ReportPulseRow[] = [
      // Out of order + includes a link_pulse report that must be excluded.
      syntheticReport({
        id: "r-link",
        run_type: "link_pulse",
        overall_status: null,
        public_label: "Reproducible",
        checked_at: "2026-11-15T10:00:00Z",
      }),
      syntheticReport({
        id: "r-same-day-2",
        overall_status: "repairable",
        public_label: "Reproducible with a tested fix",
        reason_code: "fix_tested",
        checked_at: "2026-11-20T16:00:00Z",
      }),
      syntheticReport({
        id: "r-same-day-1",
        overall_status: "unrepairable",
        public_label: "Not automatically repairable",
        reason_code: "no_automatic_fix",
        checked_at: "2026-11-20T08:00:00Z",
      }),
      syntheticReport({
        id: "r-data-missing",
        run_type: "full_replication",
        overall_status: "data_missing",
        public_label: "Code or data unavailable",
        reason_code: "data_missing",
        checked_at: "2026-11-01T12:00:00Z",
      }),
    ];

    const failedRuns: RunPulseRow[] = [
      syntheticRun({
        id: "f-mid",
        failed_at: "2026-11-10T12:00:00Z",
        failed_service: "package index",
      }),
    ];

    const points = buildPulsePoints({ reports, failedRuns });
    expect(points).toEqual([
      { date: "2026-11-01", outcome: "flat" },
      { date: "2026-11-10", outcome: "lift" },
      { date: "2026-11-20", outcome: "flat" },
      { date: "2026-11-20", outcome: "beat" },
    ]);

    const lineProps = toPulseLineProps(points, { running: true });
    expect(lineProps).toEqual({ points, running: true });
    expect(describePulse(lineProps.points)).toContain("Last 4 checks");
    expect(describePulse(lineProps.points)).toContain("1 check that did not finish");
    expect(describePulse(lineProps.points)).toContain("Newest: the notebook ran.");
  });

  test("keeps only the last BOARD_PULSE_POINTS (default 12) newest checks", () => {
    const reports: ReportPulseRow[] = Array.from({ length: 15 }, (_, index) => {
      const day = String(index + 1).padStart(2, "0");
      return syntheticReport({
        id: `r-${day}`,
        overall_status: index < 3 ? "unrepairable" : "working",
        public_label: index < 3 ? "Not automatically repairable" : "Reproducible",
        checked_at: `2026-10-${day}T10:00:00Z`,
      });
    });

    const defaultPoints = buildPulsePoints({ reports });
    expect(defaultPoints).toHaveLength(DEFAULT_BOARD_PULSE_POINTS);
    expect(defaultPoints[0]).toEqual({ date: "2026-10-04", outcome: "beat" });
    expect(defaultPoints[defaultPoints.length - 1]).toEqual({ date: "2026-10-15", outcome: "beat" });

    const customPoints = buildPulsePoints({ reports, limit: 5 });
    expect(customPoints).toHaveLength(5);
    expect(customPoints[0].date).toBe("2026-10-11");
  });

  test("parsePulsePoints accepts normalized and raw state objects from public_board().pulse_points", () => {
    const raw = [
      { date: "2026-10-01", outcome: "flat" },
      { checked_at: "2026-10-08T09:00:00Z", public_label: "Code or data unavailable" },
      { failed_at: "2026-10-15T09:00:00Z", closed_reason: "check_failed" },
      { checked_at: "2026-10-22T09:00:00Z", state: "repairable" },
      { checked_at: "2026-10-29T09:00:00Z", public_label: "Not checked yet" },
      { bad: "ignored" },
      null,
    ];

    expect(parsePulsePoints(raw)).toEqual([
      { date: "2026-10-01", outcome: "flat" },
      { date: "2026-10-08", outcome: "flat" },
      { date: "2026-10-15", outcome: "lift" },
      { date: "2026-10-22", outcome: "beat" },
    ]);

    expect(parsePulsePoints("not-an-array")).toEqual([]);
    expect(parsePulsePoints(raw, 2)).toEqual([
      { date: "2026-10-15", outcome: "lift" },
      { date: "2026-10-22", outcome: "beat" },
    ]);
  });
});

test.describe("Covers web-panel R9, R19: PulseHistory checks, running state and neutral wording", () => {
  test("numbers checks sequentially, marks fixed checks and lifted pens, and maps running stage", () => {
    const reports: ReportPulseRow[] = [
      syntheticReport({
        id: "r1",
        overall_status: "unrepairable",
        public_label: "Not automatically repairable",
        reason_code: "no_automatic_fix",
        achieved_level: 0,
        checked_at: "2026-09-14T10:00:00Z",
      }),
      syntheticReport({
        id: "r2",
        overall_status: "repairable",
        public_label: "Reproducible with a tested fix",
        reason_code: "fix_tested",
        achieved_level: 1,
        checked_at: "2026-11-23T10:00:00Z",
      }),
    ];
    const failedRuns: RunPulseRow[] = [
      syntheticRun({
        id: "f1",
        failed_at: "2026-10-19T10:00:00Z",
        failed_stage: "building_environment",
      }),
    ];
    const openRun: RunPulseRow = syntheticRun({
      id: "open-1",
      stage: "building_environment",
      closed_reason: null,
      failed_at: null,
      closed_at: null,
      created_at: "2026-12-03T14:12:00Z",
    });

    const checks = buildPulseChecks({ reports, failedRuns });
    expect(checks.map((c) => ({ n: c.n, date: c.date, outcome: c.outcome, fixed: c.fixed }))).toEqual([
      { n: 1, date: "2026-09-14", outcome: "flat", fixed: undefined },
      { n: 2, date: "2026-10-19", outcome: "lift", fixed: undefined },
      { n: 3, date: "2026-11-23", outcome: "beat", fixed: true },
    ]);
    expect(checks[0].level).toBe(0);
    expect(checks[0].note).toContain("Not automatically repairable");
    expect(checks[0].note).toContain("no_automatic_fix");
    expect(checks[1].note).toContain("building environment");
    expect(checks[2].level).toBe(1);

    const running = toRunningCheck(openRun, checks.length);
    expect(running).toEqual({
      n: 4,
      startedAt: "2026-12-03T14:12:00Z",
      stageId: "building_environment",
      stageLabel: "Building environment",
    });
    expect(toRunningCheck(failedRuns[0], checks.length)).toBeNull();

    const historyProps = toPulseHistoryProps({
      reports,
      failedRuns,
      openRun,
      asOf: "2026-12-03T15:00:00Z",
    });
    expect(historyProps.asOf).toBe("2026-12-03");
    expect(historyProps.checks).toHaveLength(3);
    expect(historyProps.running?.n).toBe(4);
    expect(historyProps.summary).toContain("3 checks since 2026-09-14");
    expect(historyProps.summary).toContain("Check 4 is running now.");

    // Neutral wording check (R9.5, DESIGN.md §11): never call a paper dead, wrong or broken.
    const generatedTexts = [historyProps.summary, ...historyProps.checks.map((c) => c.note)];
    for (const text of generatedTexts) {
      expect(text).not.toMatch(/\b(dead|wrong|broken)\b/i);
    }
  });

  test("empty history returns neutral never-checked summary (R9.7)", () => {
    expect(buildHistorySummary([], null)).toBe("No check has finished for this paper yet.");
    const props = toPulseHistoryProps({ reports: [], asOf: "2026-12-03" });
    expect(props.checks).toEqual([]);
    expect(props.running).toBeNull();
    expect(props.summary).toBe("No check has finished for this paper yet.");
  });
});

test.describe("Covers web-panel R9: Supabase query helpers shape and batching", () => {
  interface MockResponse {
    data: unknown;
    error: { message: string } | null;
  }

  function fakeClient(responses: Record<string, MockResponse>): {
    client: SupabaseClient;
    tablesRead: string[];
  } {
    const tablesRead: string[] = [];
    const client = {
      from(table: string) {
        tablesRead.push(table);
        const result = responses[table] ?? { data: [], error: null };
        const builder = {
          select: () => builder,
          eq: () => builder,
          in: () => builder,
          or: () => builder,
          order: () => builder,
          maybeSingle: () => Promise.resolve(result),
          then: (
            onFulfilled: (value: MockResponse) => unknown,
            onRejected?: (reason: unknown) => unknown,
          ) => Promise.resolve(result).then(onFulfilled, onRejected),
        };
        return builder;
      },
    };
    return { client: client as unknown as SupabaseClient, tablesRead };
  }

  test("fetchPaperStatus and fetchPaperStatuses return verbatim paper_status rows", async () => {
    const row: PaperStatusRow = {
      paper_id: PAPER_ID,
      public_label: "Reproducible",
      reason_code: null,
      checked_at: "2026-11-30T10:00:00Z",
      last_check_failed_at: "2026-12-01T10:00:00Z",
    };
    const single = fakeClient({ paper_status: { data: row, error: null } });
    expect(await fetchPaperStatus(single.client, PAPER_ID)).toEqual(row);

    const batch = fakeClient({ paper_status: { data: [row], error: null } });
    const map = await fetchPaperStatuses(batch.client, [PAPER_ID]);
    expect(map.get(PAPER_ID)).toEqual(row);
    expect(await fetchPaperStatuses(batch.client, [])).toEqual(new Map());
  });

  test("fetchBoardPulseLines and fetchPaperPulseHistory read reports and runs and respect limit", async () => {
    const reportRow = syntheticReport({
      id: "rep-1",
      overall_status: "repairable",
      public_label: "Reproducible with a tested fix",
      reason_code: "fix_tested",
      checked_at: "2026-11-23T10:00:00Z",
    });
    const failedRow = syntheticRun({
      id: "run-fail-1",
      failed_at: "2026-11-28T10:00:00Z",
    });
    const openRow = syntheticRun({
      id: "run-open-1",
      stage: "running",
      closed_reason: null,
      failed_at: null,
      closed_at: null,
      created_at: "2026-12-03T12:00:00Z",
    });
    const statusRow: PaperStatusRow = {
      paper_id: PAPER_ID,
      public_label: "Reproducible with a tested fix",
      reason_code: "fix_tested",
      checked_at: "2026-11-23T10:00:00Z",
      last_check_failed_at: "2026-11-28T10:00:00Z",
    };

    const boardMock = fakeClient({
      reports: { data: [reportRow], error: null },
      runs: { data: [failedRow, openRow], error: null },
    });
    const boardMap = await fetchBoardPulseLines(boardMock.client, [PAPER_ID], { limit: 12 });
    expect(boardMock.tablesRead).toEqual(["reports", "runs"]);
    expect(boardMap.get(PAPER_ID)).toEqual({
      points: [
        { date: "2026-11-23", outcome: "beat" },
        { date: "2026-11-28", outcome: "lift" },
      ],
      running: true,
    });

    const paperMock = fakeClient({
      paper_status: { data: statusRow, error: null },
      reports: { data: [reportRow], error: null },
      runs: { data: [failedRow, openRow], error: null },
    });
    const bundle = await fetchPaperPulseHistory(paperMock.client, PAPER_ID, {
      asOf: "2026-12-03",
      limit: 12,
    });
    expect(bundle.status?.badge).toEqual({ label: "Reproducible with a tested fix" });
    expect(bundle.status?.reasonCode).toBe("fix_tested");
    expect(bundle.status?.failedCheckNote).toEqual({ date: "2026-11-28" });
    expect(bundle.pulseLine.running).toBe(true);
    expect(bundle.pulseHistory.checks).toHaveLength(2);
    expect(bundle.pulseHistory.running?.stageLabel).toBe("Running");
  });
});
