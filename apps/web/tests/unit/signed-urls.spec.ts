import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test } from "@playwright/test";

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
