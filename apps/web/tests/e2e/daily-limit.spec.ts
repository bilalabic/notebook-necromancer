// Covers web-panel R17, R17.6, R18: enqueue_job through lib/enqueue.ts against local Supabase,
// including daily run limit queueing, engine-down queueing, ownership and confidential checks.
import { randomUUID } from "node:crypto";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { expect, test } from "@playwright/test";

import { QueuedNotice } from "../../components/common/QueuedNotice";
import { dailyLimitDate, enqueue } from "../../lib/enqueue";
import { adminClient, anonClient, signInAs } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

// Default daily_limit seeded by 20261204100000_scheduler-events_queue.sql.
const DEFAULT_DAILY_LIMIT = 20;

test.describe("Covers web-panel R17, R17.6, R18: enqueue wrapper and daily run limit", () => {
  test("queues a request with no worker running and holds requests over the daily limit", async () => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const { client: ownerClient } = await signInAs(owner);

    const tempTargetIds: string[] = [];
    const createdJobIds: string[] = [];

    try {
      const firstTarget = await admin
        .from("targets")
        .insert({
          owner_id: owner.id,
          type: "paper",
          identifier: `10.0000/daily-limit-under-${randomUUID()}`,
        })
        .select("id")
        .single();
      expect(firstTarget.error).toBeNull();
      if (!firstTarget.data) throw new Error("Expected first target row");
      const firstTargetId = String(firstTarget.data.id);
      tempTargetIds.push(firstTargetId);

      // R17.2, R17.5, R17.6: with no worker running, enqueue creates a queued panel job.
      const normalResult = await enqueue(ownerClient, {
        kind: "resolve_target",
        target_id: firstTargetId,
      });
      expect(normalResult).toEqual({
        job_id: expect.any(String),
        status: "queued",
        reason: null,
        earliest_run_at: null,
      });
      if ("job_id" in normalResult && normalResult.job_id) {
        createdJobIds.push(normalResult.job_id);
        const row = await admin
          .from("jobs")
          .select("status, request_source, confidential, requesting_account, reason")
          .eq("id", normalResult.job_id)
          .single();
        expect(row.error).toBeNull();
        expect(row.data).toEqual({
          status: "queued",
          request_source: "panel",
          confidential: false,
          requesting_account: owner.id,
          reason: null,
        });
      }

      // Seed DEFAULT_DAILY_LIMIT claimed run jobs for today so the next run hits daily_limit.
      const nowIso = new Date().toISOString();
      const claimedRows = Array.from({ length: DEFAULT_DAILY_LIMIT }, () => ({
        kind: "code_pulse",
        phase: "reported",
        status: "done",
        target_id: firstTargetId,
        request_source: "panel",
        requested_level: 1,
        confidential: false,
        requesting_account: owner.id,
        priority: 10,
        first_claimed_at: nowIso,
      }));
      const seededJobs = await admin.from("jobs").insert(claimedRows).select("id");
      expect(seededJobs.error).toBeNull();
      for (const row of seededJobs.data ?? []) {
        createdJobIds.push(String(row.id));
      }

      const limitedTarget = await admin
        .from("targets")
        .insert({
          owner_id: owner.id,
          type: "paper",
          identifier: `10.0000/daily-limit-over-${randomUUID()}`,
        })
        .select("id")
        .single();
      expect(limitedTarget.error).toBeNull();
      if (!limitedTarget.data) throw new Error("Expected limited target row");
      const limitedTargetId = String(limitedTarget.data.id);
      tempTargetIds.push(limitedTargetId);

      // R18.1-R18.3: over the daily limit, enqueue still creates a queued job with earliest_run_at.
      const limitedResult = await enqueue(ownerClient, {
        kind: "code_pulse",
        target_id: limitedTargetId,
        level: 1,
      });
      if (
        "error" in limitedResult ||
        limitedResult.status !== "queued" ||
        limitedResult.reason !== "daily_limit"
      ) {
        throw new Error(`Expected daily_limit queued result, got ${JSON.stringify(limitedResult)}`);
      }
      expect(limitedResult.status).toBe("queued");
      createdJobIds.push(limitedResult.job_id);
      expect(Date.parse(limitedResult.earliest_run_at)).toBeGreaterThan(Date.now());

      const stored = await admin
        .from("jobs")
        .select("status, reason, earliest_run_at, available_at, request_source, confidential")
        .eq("id", limitedResult.job_id)
        .single();
      expect(stored.error).toBeNull();
      if (!stored.data) throw new Error("Expected stored queued job row");
      expect(stored.data.status).toBe("queued");
      expect(stored.data.reason).toBe("daily_limit");
      expect(stored.data.earliest_run_at).not.toBeNull();
      expect(stored.data.available_at).toBe(stored.data.earliest_run_at);
      expect(stored.data.request_source).toBe("panel");
      expect(stored.data.confidential).toBe(false);

      const expectedDate = dailyLimitDate(limitedResult.earliest_run_at);
      const html = renderToStaticMarkup(createElement(QueuedNotice, { result: limitedResult }));
      expect(html).toContain('role="status"');
      expect(html).toContain("Daily run limit reached; your request is queued and will run on ");
      expect(html).toContain(`>${expectedDate}</time>.`);
      expect(html).not.toContain("border-rose");
    } finally {
      if (createdJobIds.length > 0) {
        await admin.from("jobs").delete().in("id", createdJobIds);
      }
      if (tempTargetIds.length > 0) {
        await admin.from("targets").delete().in("id", tempTargetIds);
      }
    }
  });

  test("enforces ownership, anon refusal and server-side confidential private-key check (R17.6)", async () => {
    const owner = seedUserOf("owner");
    const editor = seedUserOf("editor");
    const { client: ownerClient } = await signInAs(owner);
    const { client: editorClient } = await signInAs(editor);

    // Foreign target is refused as forbidden.
    const foreign = await enqueue(ownerClient, {
      kind: "code_pulse",
      target_id: SEED_PANEL.otherPaperTargetId,
      level: 1,
    });
    expect(foreign).toEqual({
      job_id: null,
      status: "refused",
      reason: "forbidden",
      earliest_run_at: null,
    });

    // Submission target forces confidential=true inside enqueue_job despite p_confidential=false;
    // with no private-key worker heartbeats running, enqueue_job refuses with private_key_missing.
    const confidentialRefused = await enqueue(editorClient, {
      kind: "code_pulse",
      target_id: SEED_PANEL.submissionTargetId,
      level: 1,
    });
    expect(confidentialRefused).toEqual({
      job_id: null,
      status: "refused",
      reason: "private_key_missing",
      earliest_run_at: null,
    });
    const refusedHtml = renderToStaticMarkup(
      createElement(QueuedNotice, { result: confidentialRefused }),
    );
    expect(refusedHtml).toContain('role="alert"');
    expect(refusedHtml).toContain(
      "Confidential checks are not available right now; nothing was queued.",
    );

    // Anonymous caller has no EXECUTE grant on public.enqueue_job.
    const anonRefused = await enqueue(anonClient(), {
      kind: "resolve_target",
      target_id: SEED_PANEL.ownerPaperTargetId,
    });
    expect(anonRefused).toEqual({
      job_id: null,
      status: "refused",
      reason: "forbidden",
      earliest_run_at: null,
    });
  });
});
