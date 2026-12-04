import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test } from "@playwright/test";

import {
  buildRunTimeline,
  formatCostUsd,
  formatDuration,
  tailLogText,
  type RunRow,
  type RunStageRow,
} from "../../lib/queries/run";
import {
  checkLogKey,
  checkPdfKey,
  checkResurrectionKey,
  checkStorageKey,
  isUuid,
} from "../../lib/signed-url-keys";

const RUN_ID = "11111111-2222-4333-8444-555555555555";
const OTHER_RUN_ID = "99999999-8888-4777-8666-555555555555";

test.describe("Covers web-panel R11, R12, R13: signed-URL prefix and store checks", () => {
  test("lib/signed-urls.ts enforces server-only and delegates to checkStorageKey", () => {
    const source = readFileSync(resolve(__dirname, "../../lib/signed-urls.ts"), "utf8");
    const firstNonEmpty = source.split("\n").find((line) => line.trim() !== "");
    expect(firstNonEmpty?.trim()).toBe('import "server-only";');
    expect(source).toContain("checkStorageKey");
    expect(source).toContain("createAdminClient");
  });

  test("accepts valid PDF keys only under reports/<run_id>/ in bucket reports", () => {
    expect(checkPdfKey(RUN_ID, `reports/${RUN_ID}/report.pdf`)).toEqual({
      ok: true,
      bucket: "reports",
      key: `reports/${RUN_ID}/report.pdf`,
    });

    // Reject foreign run id, sibling prefix, traversal, other prefix, wrong bucket, empty filename.
    const rejected: { runId: string; key: string | null | undefined; bucket?: string }[] = [
      { runId: RUN_ID, key: `reports/${OTHER_RUN_ID}/report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}-extra/report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}/../${OTHER_RUN_ID}/report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}/./report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}//report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}/` },
      { runId: RUN_ID, key: `/reports/${RUN_ID}/report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}\\report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}/%2e%2e/report.pdf` },
      { runId: RUN_ID, key: `reports/${RUN_ID}/report.pdf?download=1` },
      { runId: RUN_ID, key: `resurrection/${RUN_ID}/requirements.md` },
      { runId: RUN_ID, key: `logs/${RUN_ID}/reported.log` },
      { runId: RUN_ID, key: null },
      { runId: RUN_ID, key: "" },
      { runId: "not-a-uuid", key: "reports/not-a-uuid/report.pdf" },
      { runId: RUN_ID, key: `reports/${RUN_ID}/report.pdf`, bucket: "main" },
    ];

    for (const item of rejected) {
      const result = item.bucket
        ? checkStorageKey({ kind: "pdf", runId: item.runId, bucket: item.bucket, key: item.key })
        : checkPdfKey(item.runId, item.key);
      expect(result.ok, `expected refusal for ${JSON.stringify(item)}`).toBe(false);
    }
  });

  test("accepts valid resurrection spec keys only under resurrection/<run_id>/ in bucket reports", () => {
    for (const doc of ["requirements.md", "design.md", "tasks.md"]) {
      expect(checkResurrectionKey(RUN_ID, `resurrection/${RUN_ID}/${doc}`)).toEqual({
        ok: true,
        bucket: "reports",
        key: `resurrection/${RUN_ID}/${doc}`,
      });
    }

    const rejected = [
      `resurrection/${OTHER_RUN_ID}/requirements.md`,
      `resurrection/${RUN_ID}/../${OTHER_RUN_ID}/design.md`,
      `reports/${RUN_ID}/report.pdf`,
      `logs/${RUN_ID}/verifying.log`,
      `resurrection/${RUN_ID}/`,
      null,
      undefined,
    ];
    for (const key of rejected) {
      expect(checkResurrectionKey(RUN_ID, key).ok, `expected refusal for ${String(key)}`).toBe(
        false,
      );
    }
    expect(
      checkStorageKey({
        kind: "resurrection",
        runId: RUN_ID,
        bucket: "main",
        key: `resurrection/${RUN_ID}/requirements.md`,
      }).ok,
    ).toBe(false);
  });

  test("accepts valid stage log keys only under logs/<run_id>/ in main or reports buckets", () => {
    expect(checkLogKey(RUN_ID, "main", `logs/${RUN_ID}/running.log`)).toEqual({
      ok: true,
      bucket: "main",
      key: `logs/${RUN_ID}/running.log`,
    });
    expect(checkLogKey(RUN_ID, "reports", `logs/${RUN_ID}/verifying.log`)).toEqual({
      ok: true,
      bucket: "reports",
      key: `logs/${RUN_ID}/verifying.log`,
    });

    // Fix bundles, intake code, snapshots, other buckets, foreign run ids and traversal are refused.
    const rejected: [string | null | undefined, string | null | undefined][] = [
      ["main", `logs/${OTHER_RUN_ID}/running.log`],
      ["main", `logs/${RUN_ID}/../${OTHER_RUN_ID}/running.log`],
      ["main", `fixes/${RUN_ID}/bundle.tar.gz`],
      ["main", `intake/${RUN_ID}/submission.zip`],
      ["main", `snapshots/${RUN_ID}/repo.tar.gz`],
      ["main", `reports/${RUN_ID}/report.pdf`],
      ["paper_texts", `logs/${RUN_ID}/running.log`],
      ["public", `logs/${RUN_ID}/running.log`],
      [null, `logs/${RUN_ID}/running.log`],
      ["main", `logs/${RUN_ID}/`],
      ["main", null],
    ];
    for (const [store, key] of rejected) {
      expect(checkLogKey(RUN_ID, store, key).ok, `expected refusal for ${store}:${key}`).toBe(
        false,
      );
    }
  });

  test("isUuid accepts canonical UUIDs and rejects path-like or malformed strings", () => {
    expect(isUuid(RUN_ID)).toBe(true);
    expect(isUuid("")).toBe(false);
    expect(isUuid("../etc/passwd")).toBe(false);
    expect(isUuid(`${RUN_ID}/extra`)).toBe(false);
  });
});

function sampleRun(overrides: Partial<RunRow> = {}): RunRow {
  return {
    id: RUN_ID,
    paper_id: "33333333-4444-4555-8666-777777777777",
    job_id: "44444444-5555-4666-8777-888888888888",
    target_id: null,
    journal_space_id: null,
    run_type: "code_pulse",
    requested_level: 2,
    achieved_level: null,
    stage: "running",
    confidential: false,
    outcome: null,
    reason_code: null,
    closed_reason: null,
    failed_at: null,
    failed_stage: null,
    failed_service: null,
    created_at: "2026-12-04T10:00:00Z",
    closed_at: null,
    elapsed_s: null,
    active_s: null,
    cost_usd: null,
    ...overrides,
  };
}

function sampleStage(overrides: Partial<RunStageRow>): RunStageRow {
  return {
    id: "55555555-6666-4777-8888-999999999999",
    run_id: RUN_ID,
    stage: "running",
    started_at: "2026-12-04T10:00:10Z",
    ended_at: "2026-12-04T10:00:22Z",
    duration_s: 12,
    outcome: "ok",
    error_class: null,
    reason_code: null,
    log_store: "main",
    log_key: `logs/${RUN_ID}/running.log`,
    cost_usd: "0.0250",
    ...overrides,
  };
}

test.describe("Covers web-panel R13, R13.8, R19: stage log signing and timeline helpers", () => {
  test("signLogUrl enforces RLS read, run_id match, deleted check and prefix validation", () => {
    const source = readFileSync(resolve(__dirname, "../../lib/signed-urls.ts"), "utf8");
    expect(source).toContain("export async function signLogUrl(");
    expect(source).toContain('.from("run_stages")');
    expect(source).toContain("row.run_id !== runId");
    expect(source).toContain("row.log_key === null");
    expect(source).toContain('status: "deleted"');
    expect(source).toContain('status: "unavailable"');
    expect(source).toContain("signCheckedLogUrl(runId, row.log_store, row.log_key)");
  });

  test("rejects nested traversal, encoded dots, mixed-case stores and sibling prefixes for stage logs", () => {
    const rejected: [string | null | undefined, string | null | undefined][] = [
      ["main", `logs/${RUN_ID}/sub/../../${OTHER_RUN_ID}/running.log`],
      ["reports", `logs/${RUN_ID}/%2e%2e/${OTHER_RUN_ID}/verifying.log`],
      ["main", `logs/${RUN_ID}/running.log?token=abc`],
      ["main", `logs/${RUN_ID}/running.log#frag`],
      ["main", `logs/${RUN_ID}\\running.log`],
      ["main", `logs/${RUN_ID}-suffix/running.log`],
      ["MAIN", `logs/${RUN_ID}/running.log`],
      ["REPORTS", `logs/${RUN_ID}/verifying.log`],
      ["", `logs/${RUN_ID}/running.log`],
      ["main", ""],
    ];
    for (const [store, key] of rejected) {
      expect(checkLogKey(RUN_ID, store, key).ok, `expected refusal for ${store}:${key}`).toBe(
        false,
      );
    }
  });

  test("orders stages per R13.1, omits repairing unless present, and computes totals and log states", () => {
    const withoutRepairing = buildRunTimeline({
      run: sampleRun({ stage: "running" }),
      stages: [
        sampleStage({
          id: "00000000-0000-4000-8000-000000000001",
          stage: "resolving",
          duration_s: 5.5,
          cost_usd: 0.0042,
          log_store: null,
          log_key: null,
        }),
        sampleStage({
          id: "00000000-0000-4000-8000-000000000002",
          stage: "link_check",
          duration_s: 3,
          cost_usd: 0,
          log_store: "main",
          log_key: `logs/${RUN_ID}/../${OTHER_RUN_ID}/bad.log`,
        }),
        sampleStage({
          id: "00000000-0000-4000-8000-000000000003",
          stage: "running",
          ended_at: null,
          outcome: null,
          duration_s: null,
          cost_usd: null,
          log_store: null,
          log_key: null,
        }),
      ],
      job: null,
      paper: null,
      reportId: null,
    });

    expect(withoutRepairing.timelineStages.map((s) => s.id)).toEqual([
      "queued",
      "resolving",
      "link_check",
      "building_environment",
      "running",
      "verifying",
      "reported",
    ]);
    expect(withoutRepairing.stages.find((s) => s.stageId === "resolving")?.logStatus).toBe(
      "deleted",
    );
    expect(withoutRepairing.stages.find((s) => s.stageId === "link_check")?.logStatus).toBe(
      "unavailable",
    );
    expect(withoutRepairing.stages.find((s) => s.stageId === "running")?.logStatus).toBe("pending");
    expect(withoutRepairing.run.totalDurationS).toBeCloseTo(8.5, 4);
    expect(withoutRepairing.run.totalCostUsd).toBeCloseTo(0.0042, 6);

    const withRepairing = buildRunTimeline({
      run: sampleRun({ stage: "verifying" }),
      stages: [
        sampleStage({
          id: "00000000-0000-4000-8000-000000000004",
          stage: "repairing",
          log_store: "main",
          log_key: `logs/${RUN_ID}/repairing.log`,
        }),
      ],
      job: null,
      paper: null,
      reportId: null,
    });
    expect(withRepairing.timelineStages.map((s) => s.id)).toEqual([
      "queued",
      "resolving",
      "link_check",
      "building_environment",
      "running",
      "repairing",
      "verifying",
      "reported",
    ]);
    expect(withRepairing.stages.find((s) => s.stageId === "repairing")?.logStatus).toBe(
      "available",
    );
  });

  test("suppresses run outcome and surfaces end time and retries when check_failed (R13.7)", () => {
    const failed = buildRunTimeline({
      run: sampleRun({
        closed_reason: "check_failed",
        outcome: "working",
        failed_at: "2026-12-04T15:00:00Z",
        failed_stage: "building_environment",
      }),
      stages: [],
      job: {
        id: "44444444-5555-4666-8777-888888888888",
        kind: "code_pulse",
        status: "check_failed",
        attempt_count: 3,
        updated_at: "2026-12-04T15:00:01Z",
      },
      paper: null,
      reportId: null,
    });

    expect(failed.run.isCheckFailed).toBe(true);
    expect(failed.run.outcome).toBeNull();
    expect(failed.run.failedAt).toBe("2026-12-04T15:00:00Z");
    expect(failed.run.retryCount).toBe(3);
  });

  test("tails logs to the last N lines and formats durations and USD costs accurately", () => {
    const lines = Array.from({ length: 520 }, (_, i) => `L${i + 1}`).join("\n") + "\n";
    const tailed = tailLogText(lines, 500);
    expect(tailed.totalLines).toBe(520);
    expect(tailed.truncated).toBe(true);
    expect(tailed.text.split("\n")).toHaveLength(500);
    expect(tailed.text.startsWith("L21\n")).toBe(true);
    expect(tailed.text.endsWith("\nL520")).toBe(true);

    expect(tailLogText("one\ntwo\n", 500)).toEqual({
      text: "one\ntwo",
      totalLines: 2,
      truncated: false,
    });
    expect(tailLogText("", 500)).toEqual({ text: "", totalLines: 0, truncated: false });

    expect(formatDuration(12.5)).toBe("12.5 s");
    expect(formatDuration(125)).toBe("2m 5s");
    expect(formatDuration(3665)).toBe("1h 1m 5s");
    expect(formatCostUsd(0)).toBe("$0.00");
    expect(formatCostUsd(0.0042)).toBe("$0.0042");
    expect(formatCostUsd(0.15)).toBe("$0.15");
    expect(formatCostUsd(1.2345)).toBe("$1.2345");
  });
});
