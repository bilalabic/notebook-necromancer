import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { BADGE_ISSUER, DEFAULT_BADGE_TEXT } from "../../lib/badge";
import { LABELS, LABEL_ORDER } from "../../lib/labels";
import { adminClient, anonClient } from "./helpers";

const CHECKED_DATE_ISO = "2026-12-03T12:00:00Z";
const CHECKED_DATE_BADGE = "Dec 3, 2026";
const BADGE_DATE_PATTERN = /[A-Z][a-z]{2}\s+\d{1,2},\s+\d{4}/;

test.describe("Covers web-panel R14.4: badge criteria page", () => {
  test("states the issuer, all five public status labels and the verification levels", async ({
    page,
  }) => {
    const response = await page.goto("/badge/criteria");
    expect(response?.status()).toBe(200);

    const headings = page.locator("h1");
    await expect(headings).toHaveCount(1);
    await expect(headings.first()).toHaveText("Badge criteria");

    const main = page.locator("main");
    await expect(main).toContainText(BADGE_ISSUER);
    await expect(main).toContainText("/badge/criteria");

    for (const key of LABEL_ORDER) {
      await expect(main).toContainText(LABELS[key].text);
    }

    for (const levelLabel of [
      "Ready to run",
      "Code runs",
      "Replicated on critical cells",
      "Fully replicated",
    ]) {
      await expect(main).toContainText(levelLabel);
    }

    await expect(main).toContainText(DEFAULT_BADGE_TEXT);
    const bodyText = (await main.textContent()) ?? "";
    expect(bodyText.toLowerCase()).not.toMatch(/\bdead\b|\bwrong\b|\bbroken\b/);
  });

  test("BadgePreview on /design links to the badge criteria page", async ({ page }) => {
    const response = await page.goto("/design");
    expect(response?.status()).toBe(200);
    const criteriaLink = page.locator('a[href="/badge/criteria"]').first();
    await expect(criteriaLink).toBeVisible();
  });
});

test.describe("Covers web-panel R14, R14.3, R14.5: badge SVG endpoint", () => {
  let publicBadgeReady = false;
  let checkedPaperId = "";
  let uncheckedPaperId = "";
  let confidentialPaperId = "";
  let removedPaperId = "";
  let runId = "";
  let reportId = "";
  let hasRemovalsTable = false;

  test.beforeAll(async () => {
    const probeId = randomUUID();
    const anon = anonClient();
    const probe = await anon.rpc("public_badge", { p: probeId });
    if (probe.error?.code === "PGRST202") {
      const altProbe = await anon.rpc("public_badge", { p_paper_id: probeId });
      if (altProbe.error?.code === "PGRST202") {
        publicBadgeReady = false;
        return;
      }
    }
    publicBadgeReady = true;

    const admin = adminClient();
    checkedPaperId = randomUUID();
    uncheckedPaperId = randomUUID();
    confidentialPaperId = randomUUID();
    removedPaperId = randomUUID();
    runId = randomUUID();
    reportId = randomUUID();

    const papersInsert = await admin.from("papers").insert([
      {
        id: checkedPaperId,
        doi: `10.0000/badge-checked-${checkedPaperId}`,
        title: "Synthetic Checked Paper for Badge E2E",
        confidential: false,
      },
      {
        id: uncheckedPaperId,
        doi: `10.0000/badge-unchecked-${uncheckedPaperId}`,
        title: "Synthetic Unchecked Paper for Badge E2E",
        confidential: false,
      },
      {
        id: confidentialPaperId,
        doi: `10.0000/badge-confidential-${confidentialPaperId}`,
        title: "Synthetic Confidential Paper for Badge E2E",
        confidential: true,
      },
      {
        id: removedPaperId,
        doi: `10.0000/badge-removed-${removedPaperId}`,
        title: "Synthetic Removed Paper for Badge E2E",
        confidential: false,
      },
    ]);
    if (papersInsert.error) {
      throw new Error(`Seeding badge test papers failed: ${papersInsert.error.message}`);
    }

    const runInsert = await admin.from("runs").insert({
      id: runId,
      paper_id: checkedPaperId,
      job_id: randomUUID(),
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 1,
      stage: "reported",
      confidential: false,
      outcome: "working",
      closed_reason: "reported",
    });
    if (runInsert.error) {
      throw new Error(`Seeding badge test run failed: ${runInsert.error.message}`);
    }

    const reportInsert = await admin.from("reports").insert({
      id: reportId,
      run_id: runId,
      paper_id: checkedPaperId,
      run_type: "code_pulse",
      schema_version: 1,
      report: { schema_version: 1 },
      overall_status: "working",
      public_label: "Reproducible",
      achieved_level: 1,
      confidential: false,
      checked_at: CHECKED_DATE_ISO,
    });
    if (reportInsert.error) {
      throw new Error(`Seeding badge test report failed: ${reportInsert.error.message}`);
    }

    const badgeInsert = await admin.from("badges").insert({
      paper_id: checkedPaperId,
      report_id: reportId,
      badge_text: "Necromancer: Reproducible",
      level_label: "Code runs",
      checked_at: CHECKED_DATE_ISO,
      issuer: BADGE_ISSUER,
      criteria_path: "/badge/criteria",
    });
    if (badgeInsert.error) {
      throw new Error(`Seeding badge row failed: ${badgeInsert.error.message}`);
    }

    const removalInsert = await admin.from("removal_requests").insert({
      paper_id: removedPaperId,
      contact_email: "author@badge-e2e.example.test",
      ip_hash: `badge-e2e-${removedPaperId}`,
      status: "accepted_author",
    });
    if (!removalInsert.error) {
      hasRemovalsTable = true;
    }
  });

  test.afterAll(async () => {
    if (!publicBadgeReady) return;
    const admin = adminClient();
    const paperIds = [checkedPaperId, uncheckedPaperId, confidentialPaperId, removedPaperId].filter(
      Boolean,
    );
    if (checkedPaperId) {
      await admin.from("badges").delete().eq("paper_id", checkedPaperId);
    }
    if (reportId) {
      await admin.from("reports").delete().eq("id", reportId);
    }
    if (runId) {
      await admin.from("runs").delete().eq("id", runId);
    }
    if (hasRemovalsTable && removedPaperId) {
      await admin.from("removal_requests").delete().eq("paper_id", removedPaperId);
    }
    if (paperIds.length > 0) {
      await admin.from("papers").delete().in("id", paperIds);
    }
  });

  test("returns HTTP 404 for a malformed paper id (R14.3)", async ({ request }) => {
    const response = await request.get("/badge/not-a-valid-uuid");
    expect(response.status()).toBe(404);
  });

  test("serves an SVG with badge text and producing check date for a checked public paper (R14.1)", async ({
    request,
  }) => {
    test.skip(!publicBadgeReady, "public_badge RPC migration (t08) is not applied yet");
    const response = await request.get(`/badge/${checkedPaperId}`);
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toContain("image/svg+xml");
    expect(response.headers()["cache-control"]).toContain("max-age=3600");

    const svg = await response.text();
    expect(svg).toContain("<svg");
    expect(svg).toContain("</svg>");
    expect(svg).toContain("Necromancer");
    expect(svg).toContain("Reproducible");
    expect(svg).toContain(CHECKED_DATE_BADGE);
    expect(svg).toContain(`Necromancer: Reproducible, ${CHECKED_DATE_BADGE}`);
  });

  test("serves Necromancer: Not checked yet with no date for a public paper without a badge row (R14.5)", async ({
    request,
  }) => {
    test.skip(!publicBadgeReady, "public_badge RPC migration (t08) is not applied yet");
    const response = await request.get(`/badge/${uncheckedPaperId}`);
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toContain("image/svg+xml");
    expect(response.headers()["cache-control"]).toContain("max-age=3600");

    const svg = await response.text();
    expect(svg).toContain("<svg");
    expect(svg).toContain(DEFAULT_BADGE_TEXT);
    expect(svg).toContain("Not checked yet");
    expect(svg).not.toMatch(BADGE_DATE_PATTERN);
  });

  test("returns HTTP 404 for confidential, removed and unknown papers (R14.3)", async ({
    request,
  }) => {
    test.skip(!publicBadgeReady, "public_badge RPC migration (t08) is not applied yet");

    const confidential = await request.get(`/badge/${confidentialPaperId}`);
    expect(confidential.status()).toBe(404);

    const unknown = await request.get(`/badge/${randomUUID()}`);
    expect(unknown.status()).toBe(404);

    if (hasRemovalsTable) {
      const removed = await request.get(`/badge/${removedPaperId}`);
      expect(removed.status()).toBe(404);
    }
  });
});
