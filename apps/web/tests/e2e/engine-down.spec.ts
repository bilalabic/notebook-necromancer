// Covers web-panel R17: when no fresh running worker heartbeat exists, the panel shows the
// engine-paused banner above SiteHeader, stored boards/reports/PDFs/timelines still render, and
// new requests create queued jobs.
import { randomUUID } from "node:crypto";

import { expect, test, type Locator, type Page } from "@playwright/test";

import { adminClient, anonClient, signInAs, signInBrowser } from "./helpers";
import { seedUserOf } from "./seed";

const ENGINE_PAUSED_TEXT = "The engine is paused; new requests are queued.";

/** Ten minutes old: safely past scheduler-events' default 90 s worker_stale_after threshold. */
const STALE_OFFSET_MS = 10 * 60 * 1000;

type HeartbeatRow = {
  worker_id: string;
  pool: "general" | "verifier" | "repairer";
  host: string | null;
  version: string | null;
  started_at: string;
  last_seen_at: string;
  current_job_id: string | null;
  state: "running" | "stopped";
  private_key_configured: boolean;
};

type EngineStatusPayload = {
  paused: boolean;
};

function makeHeartbeat(
  workerId: string,
  state: "running" | "stopped",
  lastSeenAt: Date,
  pool: "general" | "verifier" | "repairer" = "general",
): HeartbeatRow {
  const iso = lastSeenAt.toISOString();
  return {
    worker_id: workerId,
    pool,
    host: "e2e-synthetic-host",
    version: "0.0.0-e2e",
    started_at: iso,
    last_seen_at: iso,
    current_job_id: null,
    state,
    private_key_configured: false,
  };
}

async function replaceHeartbeats(rows: readonly HeartbeatRow[]): Promise<void> {
  const admin = adminClient();
  const cleared = await admin.from("worker_heartbeats").delete().not("worker_id", "is", null);
  if (cleared.error) {
    throw new Error(`Clearing worker_heartbeats failed: ${cleared.error.message}`);
  }
  if (rows.length > 0) {
    const inserted = await admin.from("worker_heartbeats").insert([...rows]);
    if (inserted.error) {
      throw new Error(`Inserting worker_heartbeats failed: ${inserted.error.message}`);
    }
  }
}

async function readEngineStatus(): Promise<EngineStatusPayload> {
  const { data, error } = await anonClient().rpc("engine_status");
  expect(error).toBeNull();
  const row = (Array.isArray(data) ? data[0] : data) as EngineStatusPayload | null;
  expect(row).not.toBeNull();
  return row!;
}

function engineBannerLocator(page: Page): Locator {
  return page.getByRole("alert").filter({ hasText: ENGINE_PAUSED_TEXT });
}

async function expectPageWithPausedBanner(page: Page, path: string): Promise<void> {
  const response = await page.goto(path, { waitUntil: "networkidle" });
  expect(response, `GET ${path} returned no response`).not.toBeNull();
  expect(response!.status(), `GET ${path} status`).toBe(200);
  await expect(engineBannerLocator(page)).toBeVisible();
  await expect(page.locator("h1").first()).toBeVisible();
}

test.describe("Covers web-panel R17: engine status banner and engine-down behaviour", () => {
  test.describe.configure({ mode: "serial" });

  let savedHeartbeats: HeartbeatRow[] = [];

  test.beforeAll(async () => {
    const { data, error } = await adminClient().from("worker_heartbeats").select("*");
    if (error) {
      throw new Error(`Reading existing worker_heartbeats failed: ${error.message}`);
    }
    savedHeartbeats = (data ?? []) as HeartbeatRow[];
  });

  test.afterAll(async () => {
    await replaceHeartbeats(savedHeartbeats);
  });

  test("fresh running heartbeat hides the engine-paused banner (R17.3)", async ({ page }) => {
    await replaceHeartbeats([makeHeartbeat("e2e-engine-fresh", "running", new Date())]);

    const status = await readEngineStatus();
    expect(status.paused).toBe(false);

    const response = await page.goto("/explore", { waitUntil: "networkidle" });
    expect(response?.status()).toBe(200);
    await expect(page.locator("header").first()).toBeVisible();
    await expect(engineBannerLocator(page)).toHaveCount(0);
  });

  test("stale heartbeat shows the paused banner above SiteHeader with no overflow (R17.3)", async ({
    page,
  }) => {
    const staleAt = new Date(Date.now() - STALE_OFFSET_MS);
    await replaceHeartbeats([makeHeartbeat("e2e-engine-stale", "running", staleAt)]);

    const status = await readEngineStatus();
    expect(status.paused).toBe(true);

    const response = await page.goto("/explore", { waitUntil: "networkidle" });
    expect(response?.status()).toBe(200);

    const banner = engineBannerLocator(page);
    const header = page.locator("header").first();
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(ENGINE_PAUSED_TEXT);
    await expect(header).toBeVisible();

    const bannerBox = await banner.boundingBox();
    const headerBox = await header.boundingBox();
    expect(bannerBox).not.toBeNull();
    expect(headerBox).not.toBeNull();
    expect(bannerBox!.y + bannerBox!.height).toBeLessThanOrEqual(headerBox!.y + 1);

    for (const width of [1440, 320]) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(overflow, `horizontal overflow at ${width}px`).toBe(false);
    }
  });

  test("stopped heartbeat and empty heartbeats both show the paused banner (R17.3)", async ({
    page,
  }) => {
    await replaceHeartbeats([makeHeartbeat("e2e-engine-stopped", "stopped", new Date())]);
    expect((await readEngineStatus()).paused).toBe(true);
    await expectPageWithPausedBanner(page, "/explore");

    await replaceHeartbeats([]);
    expect((await readEngineStatus()).paused).toBe(true);
    await expectPageWithPausedBanner(page, "/explore");
  });

  test("one fresh running worker alongside stale and stopped workers hides the banner (R17.3)", async ({
    page,
  }) => {
    const now = new Date();
    const staleAt = new Date(now.getTime() - STALE_OFFSET_MS);
    await replaceHeartbeats([
      makeHeartbeat("e2e-engine-stale-1", "running", staleAt, "general"),
      makeHeartbeat("e2e-engine-stopped-1", "stopped", now, "verifier"),
      makeHeartbeat("e2e-engine-fresh-1", "running", now, "repairer"),
    ]);

    expect((await readEngineStatus()).paused).toBe(false);

    const response = await page.goto("/explore", { waitUntil: "networkidle" });
    expect(response?.status()).toBe(200);
    await expect(engineBannerLocator(page)).toHaveCount(0);
  });

  test("stored boards, public paper page, reports, PDFs and timelines render while engine is down (R17.4)", async ({
    context,
    page,
  }) => {
    const staleAt = new Date(Date.now() - STALE_OFFSET_MS);
    await replaceHeartbeats([makeHeartbeat("e2e-engine-down-views", "running", staleAt)]);
    expect((await readEngineStatus()).paused).toBe(true);

    const owner = seedUserOf("owner");
    await signInBrowser(context, owner);
    const { client: ownerClient } = await signInAs(owner);

    await expectPageWithPausedBanner(page, "/explore");
    await expectPageWithPausedBanner(page, "/board");

    const publicBoard = await anonClient().rpc("public_board");
    expect(publicBoard.error).toBeNull();
    const publicPapers = (publicBoard.data ?? []) as { paper_id: string }[];
    expect(publicPapers.length).toBeGreaterThan(0);
    await expectPageWithPausedBanner(page, `/p/${publicPapers[0].paper_id}`);

    const reportsQuery = await ownerClient
      .from("reports")
      .select("id, pdf_state, pdf_key")
      .limit(10);
    expect(reportsQuery.error).toBeNull();
    const reports = (reportsQuery.data ?? []) as {
      id: string;
      pdf_state: string;
      pdf_key: string | null;
    }[];
    expect(reports.length).toBeGreaterThan(0);
    await expectPageWithPausedBanner(page, `/reports/${reports[0].id}`);

    const reportWithPdf = reports.find((row) => row.pdf_state === "done" && row.pdf_key !== null);
    if (reportWithPdf) {
      const pdfResponse = await context.request.get(`/reports/${reportWithPdf.id}/pdf`, {
        maxRedirects: 0,
      });
      expect([200, 302, 303, 307]).toContain(pdfResponse.status());
    }

    const runsQuery = await ownerClient.from("runs").select("id").limit(1);
    expect(runsQuery.error).toBeNull();
    const runs = (runsQuery.data ?? []) as { id: string }[];
    expect(runs.length).toBeGreaterThan(0);
    await expectPageWithPausedBanner(page, `/runs/${runs[0].id}`);
  });

  test("new request creates a queued job and shows as queued while engine is down (R17.5)", async ({
    context,
    page,
  }) => {
    const staleAt = new Date(Date.now() - STALE_OFFSET_MS);
    await replaceHeartbeats([makeHeartbeat("e2e-engine-down-queue", "running", staleAt)]);
    expect((await readEngineStatus()).paused).toBe(true);

    const owner = seedUserOf("owner");
    await signInBrowser(context, owner);
    const { client: ownerClient } = await signInAs(owner);
    const admin = adminClient();

    const syntheticDoi = `10.0000/engine-down-${randomUUID()}`;
    let createdTargetId: string | null = null;
    const createdJobIds: string[] = [];

    try {
      await expectPageWithPausedBanner(page, "/targets/new");

      await page.getByLabel("DOI, arXiv ID or notebook link").fill(syntheticDoi);
      await page.getByRole("button", { name: "Add target" }).click();

      await expect(page.locator("main").getByText(/queued/i).first()).toBeVisible();

      const targetLookup = await admin
        .from("targets")
        .select("id")
        .eq("owner_id", owner.id)
        .eq("type", "paper")
        .eq("identifier", syntheticDoi)
        .single();
      expect(targetLookup.error).toBeNull();
      createdTargetId = targetLookup.data!.id as string;

      const jobsLookup = await admin
        .from("jobs")
        .select("id, kind, status, request_source, confidential")
        .eq("target_id", createdTargetId);
      expect(jobsLookup.error).toBeNull();
      const resolveJob = (jobsLookup.data ?? []).find((job) => job.kind === "resolve_target");
      expect(resolveJob).toBeDefined();
      expect(resolveJob!.status).toBe("queued");
      expect(resolveJob!.request_source).toBe("panel");
      expect(resolveJob!.confidential).toBe(false);
      createdJobIds.push(resolveJob!.id as string);

      const enqueued = await ownerClient.rpc("enqueue_job", {
        p_kind: "code_pulse",
        p_target_id: createdTargetId,
        p_level: 1,
        p_source: "panel",
        p_confidential: false,
      });
      expect(enqueued.error).toBeNull();
      const enqueueData = enqueued.data as { job_id: string | null; status: string };
      expect(enqueueData.status).toBe("queued");
      expect(enqueueData.job_id).toBeTruthy();
      createdJobIds.push(enqueueData.job_id!);

      const queuedRow = await admin
        .from("jobs")
        .select("status")
        .eq("id", enqueueData.job_id!)
        .single();
      expect(queuedRow.error).toBeNull();
      expect(queuedRow.data?.status).toBe("queued");
    } finally {
      if (createdJobIds.length > 0) {
        await admin.from("jobs").delete().in("id", createdJobIds);
      }
      if (createdTargetId) {
        await admin.from("jobs").delete().eq("target_id", createdTargetId);
        await admin.from("targets").delete().eq("id", createdTargetId);
      }
    }
  });
});
