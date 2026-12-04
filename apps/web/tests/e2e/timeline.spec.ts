import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, signInBrowser } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

function makeNumberedLog(lineCount: number, prefix: string): string {
  return Array.from(
    { length: lineCount },
    (_, index) => `${prefix}-line-${String(index + 1).padStart(3, "0")}`,
  ).join("\n");
}

test.describe("Covers web-panel R13, R13.8, R19: run timeline, live polling fallback and signed stage logs", () => {
  test("renders stage order, live updates with Realtime blocked, log tails, deleted/bad keys, check_failed and 404 isolation", async ({
    browser,
    page,
  }) => {
    const admin = adminClient();
    const editor = seedUserOf("editor");
    const other = seedUserOf("other");

    const paperId = randomUUID();
    const activeRunId = randomUUID();
    const failedRunId = randomUUID();
    const foreignRunId = randomUUID();
    const activeJobId = randomUUID();
    const failedJobId = randomUUID();

    const queuedStageId = randomUUID();
    const resolvingStageId = randomUUID();
    const linkCheckStageId = randomUUID();
    const envStageId = randomUUID();
    const runningStageId = randomUUID();
    const repairingStageId = randomUUID();
    const verifyingStageId = randomUUID();
    const failedStageId = randomUUID();

    const mainLogKey = `logs/${activeRunId}/running.log`;
    const repairingLogKey = `logs/${activeRunId}/repairing.log`;
    const reportsLogKey = `logs/${activeRunId}/verifying.log`;
    // Passes Postgres `LIKE 'logs/' || run_id || '/%'` check, but escapes `logs/<run_id>/` via `..`.
    const traversalLogKey = `logs/${activeRunId}/../${foreignRunId}/secret.log`;

    const uploadedMainKeys: string[] = [];
    const uploadedReportsKeys: string[] = [];

    try {
      // Confidential paper linked only to editor's journal space submission target so `other`
      // cannot read its runs or stages through RLS while `editor` can.
      const paperInsert = await admin.from("papers").insert({
        id: paperId,
        doi: `10.0000/timeline-e2e-${paperId.slice(0, 8)}`,
        title: "Synthetic Timeline Specimen Paper",
        confidential: true,
      });
      expect(paperInsert.error).toBeNull();

      const linkInsert = await admin.from("target_papers").insert({
        target_id: SEED_PANEL.submissionTargetId,
        paper_id: paperId,
      });
      expect(linkInsert.error).toBeNull();

      const jobsInsert = await admin.from("jobs").insert(
        [
          {
            id: activeJobId,
            kind: "code_pulse",
            phase: "running",
            status: "claimed",
            target_id: SEED_PANEL.submissionTargetId,
            paper_id: paperId,
            run_id: activeRunId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            request_source: "submission",
            requested_level: 2,
            confidential: true,
            requesting_account: editor.id,
            priority: 10,
            attempt_count: 1,
            payload: {},
            updated_at: "2026-12-04T10:01:08Z",
          },
          {
            id: failedJobId,
            kind: "code_pulse",
            phase: "building_environment",
            status: "check_failed",
            target_id: SEED_PANEL.submissionTargetId,
            paper_id: paperId,
            run_id: failedRunId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            request_source: "submission",
            requested_level: 2,
            confidential: true,
            requesting_account: editor.id,
            priority: 10,
            attempt_count: 3,
            payload: {},
            updated_at: "2026-12-04T12:34:56Z",
          },
        ],
        { defaultToNull: false },
      );
      expect(jobsInsert.error).toBeNull();

      // Seed both an open run and a closed `check_failed` run (unique partial index allows one open run per paper).
      const runsInsert = await admin.from("runs").insert(
        [
          {
            id: activeRunId,
            paper_id: paperId,
            job_id: activeJobId,
            target_id: SEED_PANEL.submissionTargetId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            run_type: "code_pulse",
            requested_level: 2,
            stage: "running",
            confidential: true,
            outcome: null,
            closed_reason: null,
            failed_at: null,
            failed_stage: null,
            closed_at: null,
            elapsed_s: 67.5,
            cost_usd: 0.1425,
          },
          {
            id: failedRunId,
            paper_id: paperId,
            job_id: failedJobId,
            target_id: SEED_PANEL.submissionTargetId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            run_type: "code_pulse",
            requested_level: 2,
            stage: "building_environment",
            confidential: true,
            outcome: null,
            closed_reason: "check_failed",
            failed_at: "2026-12-04T12:34:56Z",
            failed_stage: "building_environment",
            closed_at: "2026-12-04T12:34:56Z",
            elapsed_s: 19,
            cost_usd: 0.01,
          },
        ],
        { defaultToNull: false },
      );
      expect(runsInsert.error).toBeNull();

      // Upload > 500-line log to `main` and a verifier log to `reports` bucket.
      const mainLogBody = Buffer.from(makeNumberedLog(520, "main-run"), "utf8");
      const upMain = await admin.storage
        .from("main")
        .upload(mainLogKey, mainLogBody, { contentType: "text/plain", upsert: true });
      expect(upMain.error, "upload main log").toBeNull();
      uploadedMainKeys.push(mainLogKey);

      const reportsLogBody = Buffer.from(makeNumberedLog(12, "verifier-stage"), "utf8");
      const upReports = await admin.storage
        .from("reports")
        .upload(reportsLogKey, reportsLogBody, { contentType: "text/plain", upsert: true });
      expect(upReports.error, "upload reports log").toBeNull();
      uploadedReportsKeys.push(reportsLogKey);

      // Seed initial stages:
      // - queued: normal
      // - resolving: cleared log location (`log_key: null`) -> "log deleted" keeping duration & cost (R13.6)
      // - link_check: traversal `log_key` escaping `logs/<run_id>/` -> "log unavailable", no link (R13.8)
      // - building_environment: normal duration/cost
      // - running: 520-line log in `main` bucket
      // - verifying: log in `reports` bucket
      // Note: `repairing` is omitted initially (R13.1), then inserted live while the page is open.
      const stagesInsert = await admin.from("run_stages").insert(
        [
          {
            id: queuedStageId,
            run_id: activeRunId,
            stage: "queued",
            started_at: "2026-12-04T10:00:00Z",
            ended_at: "2026-12-04T10:00:02Z",
            duration_s: 2,
            outcome: "ok",
            log_store: null,
            log_key: null,
            cost_usd: 0,
          },
          {
            id: resolvingStageId,
            run_id: activeRunId,
            stage: "resolving",
            started_at: "2026-12-04T10:00:02Z",
            ended_at: "2026-12-04T10:00:16.5Z",
            duration_s: 14.5,
            outcome: "ok",
            log_store: null,
            log_key: null,
            cost_usd: 0.0325,
          },
          {
            id: linkCheckStageId,
            run_id: activeRunId,
            stage: "link_check",
            started_at: "2026-12-04T10:00:17Z",
            ended_at: "2026-12-04T10:00:25Z",
            duration_s: 8,
            outcome: "ok",
            log_store: "main",
            log_key: traversalLogKey,
            cost_usd: 0.01,
          },
          {
            id: envStageId,
            run_id: activeRunId,
            stage: "building_environment",
            started_at: "2026-12-04T10:00:25Z",
            ended_at: "2026-12-04T10:00:45Z",
            duration_s: 20,
            outcome: "ok",
            log_store: "main",
            log_key: mainLogKey,
            cost_usd: 0.02,
          },
          {
            id: runningStageId,
            run_id: activeRunId,
            stage: "running",
            started_at: "2026-12-04T10:00:45Z",
            ended_at: "2026-12-04T10:01:08Z",
            duration_s: 23,
            outcome: "ok",
            log_store: "main",
            log_key: mainLogKey,
            cost_usd: 0.08,
          },
          {
            id: verifyingStageId,
            run_id: activeRunId,
            stage: "verifying",
            started_at: "2026-12-04T10:01:08Z",
            ended_at: "2026-12-04T10:01:12Z",
            duration_s: 4,
            outcome: "ok",
            log_store: "reports",
            log_key: reportsLogKey,
            cost_usd: 0.015,
          },
          {
            id: failedStageId,
            run_id: failedRunId,
            stage: "building_environment",
            started_at: "2026-12-04T12:34:37Z",
            ended_at: "2026-12-04T12:34:56Z",
            duration_s: 19,
            outcome: "failed",
            log_store: null,
            log_key: null,
            cost_usd: 0.01,
          },
        ],
        { defaultToNull: false },
      );
      expect(stagesInsert.error).toBeNull();

      await signInBrowser(page.context(), editor);

      // Block Realtime so the timeline must update through polling fallback (R13.2, R19.7).
      await page.route("**/realtime/v1/**", (route) => route.abort());
      await page.routeWebSocket("**/realtime/v1/**", (ws) => ws.close());

      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(`/runs/${activeRunId}`);

      await expect(page.getByRole("heading", { level: 1, name: "Run timeline" })).toBeVisible();
      await expect(page.getByText("Synthetic Timeline Specimen Paper")).toBeVisible();

      // Total duration and cost render as recorded (R13.5).
      const summary = page.getByLabel("Run summary");
      await expect(summary).toContainText("1m 8s");
      await expect(summary).toContainText("$0.1425");

      // Stage list in `Timeline` starts in state-machine order and omits `Repairing` when absent (R13.1).
      const overviewList = page.locator("section[aria-labelledby='run-timeline-stages'] ol li");
      await expect(overviewList).toHaveCount(7);
      await expect(overviewList.nth(0)).toContainText("Queued");
      await expect(overviewList.nth(1)).toContainText("Resolving");
      await expect(overviewList.nth(2)).toContainText("Link check");
      await expect(overviewList.nth(3)).toContainText("Building environment");
      await expect(overviewList.nth(4)).toContainText("Running");
      await expect(overviewList.nth(5)).toContainText("Verifying");
      await expect(overviewList.nth(6)).toContainText("Reported");

      // Viewport check at 1440x900 and 768x1024: stage list visible inside viewport, no horizontal scroll (R19.4, R19.8).
      const timelineBox = await page
        .locator("section[aria-labelledby='run-timeline-stages']")
        .boundingBox();
      expect(timelineBox).not.toBeNull();
      expect(timelineBox!.y).toBeLessThan(900);
      const hasOverflowDesktop = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(hasOverflowDesktop).toBe(false);

      // Cleared log location shows "log deleted" while keeping duration and cost, with no full-log link (R13.6).
      const resolvingItem = page.locator("li[data-stage='resolving']");
      await expect(resolvingItem).toContainText("14.5 s");
      await expect(resolvingItem).toContainText("$0.0325");
      await expect(resolvingItem).toContainText("log deleted");
      await resolvingItem.getByRole("button").click();
      await expect(resolvingItem.getByRole("link", { name: "Full log" })).toHaveCount(0);

      // Traversal log_key outside logs/<run_id>/ shows "log unavailable" and no signed link (R13.8).
      const linkCheckItem = page.locator("li[data-stage='link_check']");
      await expect(linkCheckItem).toContainText("log unavailable");
      await linkCheckItem.getByRole("button").click();
      await expect(linkCheckItem.getByRole("link", { name: "Full log" })).toHaveCount(0);

      const badKeyResp = await page.request.get(`/runs/${activeRunId}/logs/${linkCheckStageId}`, {
        maxRedirects: 0,
      });
      expect(badKeyResp.status()).toBe(404);

      const deletedResp = await page.request.get(`/runs/${activeRunId}/logs/${resolvingStageId}`, {
        maxRedirects: 0,
      });
      expect(deletedResp.status()).toBe(404);

      // Expanding `Running` shows last 500 lines of the 520-line log and a working signed full-log link (R13.4).
      const runningItem = page.locator("li[data-stage='running']");
      await runningItem.getByRole("button").click();
      const runningPre = runningItem.locator("pre");
      await expect(runningPre).toContainText("main-run-line-520");
      await expect(runningPre).toContainText("main-run-line-021");
      await expect(runningPre).not.toContainText("main-run-line-001");
      await expect(runningItem.getByRole("link", { name: "Full log" })).toHaveAttribute(
        "href",
        `/runs/${activeRunId}/logs/${runningStageId}`,
      );

      // Signed log route redirects to private `main` bucket and serves full log (including line 1).
      const mainLogResp = await page.request.get(`/runs/${activeRunId}/logs/${runningStageId}`, {
        maxRedirects: 0,
      });
      expect(mainLogResp.status()).toBe(302);
      const mainSignedUrl = mainLogResp.headers()["location"];
      expect(mainSignedUrl).toContain("/storage/v1/object/sign/main/");
      const fetchedMainLog = await page.request.get(mainSignedUrl!);
      expect(fetchedMainLog.status()).toBe(200);
      expect(await fetchedMainLog.text()).toContain("main-run-line-001");

      // Signed log route redirects to private `reports` bucket for verifier stages too.
      const reportsLogResp = await page.request.get(
        `/runs/${activeRunId}/logs/${verifyingStageId}`,
        { maxRedirects: 0 },
      );
      expect(reportsLogResp.status()).toBe(302);
      const reportsSignedUrl = reportsLogResp.headers()["location"];
      expect(reportsSignedUrl).toContain("/storage/v1/object/sign/reports/");
      const fetchedReportsLog = await page.request.get(reportsSignedUrl!);
      expect(fetchedReportsLog.status()).toBe(200);
      expect(await fetchedReportsLog.text()).toContain("verifier-stage-line-012");

      // Insert a `repairing` stage row while the page is open with Realtime blocked; polling fallback
      // must pick it up without reload within TIMELINE_REFRESH (R13.1, R13.2, R19.7).
      const repairingLogBody = Buffer.from("repair-line-1\nrepair-line-2\n", "utf8");
      const upRepair = await admin.storage
        .from("main")
        .upload(repairingLogKey, repairingLogBody, { contentType: "text/plain", upsert: true });
      expect(upRepair.error, "upload repairing log").toBeNull();
      uploadedMainKeys.push(repairingLogKey);

      const liveInsert = await admin.from("run_stages").insert({
        id: repairingStageId,
        run_id: activeRunId,
        stage: "repairing",
        started_at: "2026-12-04T10:01:08Z",
        ended_at: "2026-12-04T10:01:20Z",
        duration_s: 12,
        outcome: "repaired",
        log_store: "main",
        log_key: repairingLogKey,
        cost_usd: 0.045,
      });
      expect(liveInsert.error).toBeNull();

      // Wait for polling update (no page reload!).
      const repairingItem = page.locator("li[data-stage='repairing']");
      await expect(repairingItem).toBeVisible({ timeout: 10_000 });
      await expect(overviewList).toHaveCount(8);
      await expect(overviewList.nth(5)).toContainText("Repairing");
      await expect(repairingItem).toContainText("12 s");
      await expect(repairingItem).toContainText("$0.045");

      // Expand the live-inserted stage and verify its tail loads via `?tail=1`.
      await repairingItem.getByRole("button").click();
      await expect(repairingItem.locator("pre")).toContainText("repair-line-2");

      // Check tablet viewport (768x1024) has stage list inside viewport and no horizontal overflow.
      await page.setViewportSize({ width: 768, height: 1024 });
      const tabletOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(tabletOverflow).toBe(false);

      // `check_failed` run displays "Check failed", end time, retry count and no outcome (R13.7).
      await page.goto(`/runs/${failedRunId}`);
      await expect(page.getByRole("heading", { level: 1, name: "Run timeline" })).toBeVisible();
      const failedBanner = page.locator("header [role='status']");
      await expect(failedBanner).toContainText("Check failed");
      await expect(failedBanner).toContainText("2026-12-04 12:34:56 UTC");
      await expect(failedBanner.getByText("Retries", { exact: true })).toBeVisible();
      await expect(failedBanner.getByText("3", { exact: true })).toBeVisible();
      await expect(page.getByText("Reproducible", { exact: true })).toHaveCount(0);
      await expect(page.getByText("Working", { exact: true })).toHaveCount(0);

      // Another user (not an editor of the space) gets 404 on stage log, tail, and run page (R13.8, R16.2).
      const otherContext = await browser.newContext();
      try {
        await signInBrowser(otherContext, other);
        const foreignLog = await otherContext.request.get(
          `/runs/${activeRunId}/logs/${runningStageId}`,
          { maxRedirects: 0 },
        );
        expect(foreignLog.status()).toBe(404);

        const foreignTail = await otherContext.request.get(
          `/runs/${activeRunId}/logs/${runningStageId}?tail=1`,
        );
        expect(foreignTail.status()).toBe(404);

        const foreignRun = await otherContext.request.get(`/runs/${activeRunId}`);
        expect(foreignRun.status()).toBe(404);
      } finally {
        await otherContext.close();
      }

      // Signed-out caller also receives 404 on stage log route.
      const anonContext = await browser.newContext();
      try {
        const anonLog = await anonContext.request.get(
          `/runs/${activeRunId}/logs/${runningStageId}`,
          { maxRedirects: 0 },
        );
        expect(anonLog.status()).toBe(404);
      } finally {
        await anonContext.close();
      }
    } finally {
      if (uploadedMainKeys.length > 0) {
        await admin.storage.from("main").remove(uploadedMainKeys);
      }
      if (uploadedReportsKeys.length > 0) {
        await admin.storage.from("reports").remove(uploadedReportsKeys);
      }
      await admin.from("run_stages").delete().in("run_id", [activeRunId, failedRunId]);
      await admin.from("runs").delete().in("id", [activeRunId, failedRunId]);
      await admin.from("jobs").delete().in("id", [activeJobId, failedJobId]);
      await admin.from("target_papers").delete().eq("paper_id", paperId);
      await admin.from("papers").delete().eq("id", paperId);
    }
  });
});
