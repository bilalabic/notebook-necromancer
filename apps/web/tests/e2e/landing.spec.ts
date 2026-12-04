import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient } from "./helpers";

test.describe("Covers web-panel R1, R1.8, R19.7: landing page, link box and live counters", () => {
  test("root renders the landing page without redirecting, with primary actions in viewport", async ({
    page,
  }) => {
    for (const viewport of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(viewport);
      const response = await page.goto("/");
      expect(response?.status()).toBe(200);
      expect(new URL(page.url()).pathname).toBe("/");

      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      // Wait for <LandingLiveSection> to finish streaming so <LinkBox> is not measured during
      // the Suspense fallback-to-content swap (which briefly detaches the fallback controls).
      await expect(page.getByRole("heading", { name: "Public pulse board" })).toBeVisible();

      const input = page.getByLabel("Paste a paper, notebook or ORCID");
      const submit = page.getByRole("button", { name: /Check paper/i });
      await expect(input).toBeVisible();
      await expect(submit).toBeVisible();

      for (const control of [input, submit]) {
        const box = await control.boundingBox();
        expect(box).not.toBeNull();
        expect(box!.y + box!.height).toBeLessThanOrEqual(viewport.height);
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x + box!.width).toBeLessThanOrEqual(viewport.width);
      }

      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(0);
    }

    // Three counters (R1.6, R1.8) and three "How it works" steps (R1.7).
    const counters = page.locator('[data-slot="public-counters"]');
    await expect(counters.getByText("Public papers")).toBeVisible();
    await expect(counters.getByText("Notebooks re-run this week")).toBeVisible();
    await expect(counters.getByText("Tested fixes")).toBeVisible();

    await expect(page.getByRole("heading", { name: "How it works" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Link pulse" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Code pulse" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Result verification" })).toBeVisible();
  });

  test("link box rejects invalid input, opens a public paper directly, and routes unknown inputs to sign-in", async ({
    page,
  }) => {
    const admin = adminClient();
    const paperId = randomUUID();
    const paperDoi = `10.0000/landing-public-${paperId.slice(0, 8)}`;

    try {
      const inserted = await admin.from("papers").insert({
        id: paperId,
        doi: paperDoi,
        title: "Synthetic Landing Lookup Paper",
        confidential: false,
      });
      expect(inserted.error).toBeNull();

      await page.goto("/");
      await expect(page.getByRole("heading", { name: "Public pulse board" })).toBeVisible();

      // Invalid input shows inline error naming accepted formats and stays on /.
      const input = page.getByLabel("Paste a paper, notebook or ORCID");
      const submit = page.getByRole("button", { name: /Check paper/i });
      await input.fill("not-a-valid-identifier");
      await submit.click();
      await expect(page.locator("main").getByRole("alert")).toContainText(
        /DOI.*arXiv.*ORCID.*notebook/i,
      );
      expect(new URL(page.url()).pathname).toBe("/");

      // Bad ORCID checksum is also rejected inline.
      await input.fill("0000-0002-1825-0098");
      await submit.click();
      await expect(page.locator("main").getByRole("alert")).toContainText(/check digit/i);
      expect(new URL(page.url()).pathname).toBe("/");

      // Known public paper DOI routes directly to /p/<paperId> (R1.4).
      await input.fill(paperDoi);
      await submit.click();
      await page.waitForURL(new RegExp(`/p/${paperId}$`));

      // Unknown valid ORCID routes signed-out visitor to /sign-in with prefilled /targets/new next (R1.5).
      await page.goto("/");
      await expect(page.getByRole("heading", { name: "Public pulse board" })).toBeVisible();
      await page.getByLabel("Paste a paper, notebook or ORCID").fill("0000-0002-1825-0097");
      await page.getByRole("button", { name: /Check paper/i }).click();
      await page.waitForURL((url) => {
        if (url.pathname !== "/sign-in") return false;
        const next = url.searchParams.get("next") ?? "";
        return next.startsWith("/targets/new?q=") && next.includes("0000-0002-1825-0097");
      });
    } finally {
      await admin.from("papers").delete().eq("id", paperId);
    }
  });

  test("public-papers counter refreshes without a page reload even when Realtime is blocked (R1.6, R19.7)", async ({
    page,
  }) => {
    // PANEL_LANDING_COUNTER_REFRESH_S defaults to 30 s, so the default 30 s test timeout
    // would expire before the first polling tick fires.
    test.setTimeout(60_000);

    const admin = adminClient();
    const addedPaperIds: string[] = [];

    // Block all Supabase Realtime HTTP and WebSocket traffic so lib/live.ts uses polling fallback.
    await page.route("**/realtime/v1/**", (route) => route.abort());
    await page.routeWebSocket("**/realtime/v1/**", (ws) => ws.close());

    let livePollCount = 0;
    const onResponse = (res: { url(): string; status(): number }) => {
      if (res.url().includes("/rest/v1/rpc/public_counters") && res.status() === 200) {
        livePollCount += 1;
      }
    };
    page.on("response", onResponse);

    try {
      await page.goto("/");
      // Wait for <LandingLiveSection> to finish streaming so we read real counts (not fallback zeros).
      await expect(page.getByRole("heading", { name: "Public pulse board" })).toBeVisible();

      const counterCard = page
        .locator('[data-slot="public-counters"] > div')
        .filter({ hasText: "Public papers" });
      await expect(counterCard).toBeVisible();
      const beforeText = (await counterCard.locator("dd").textContent())?.replace(/,/g, "") ?? "0";
      const beforeCount = Number(beforeText.trim());

      // Insert enough synthetic public papers that even if concurrent e2e workers delete their
      // own temporary rows during the 30 s poll window, the net public-paper count strictly rises
      // above beforeCount (four permanent seeded public papers stay throughout the run).
      const insertCount = Math.min(8, Math.max(1, beforeCount - 3));
      const rows = Array.from({ length: insertCount }, (_, index) => {
        const id = randomUUID();
        addedPaperIds.push(id);
        return {
          id,
          doi: `10.0000/landing-live-${id.slice(0, 8)}-${index}`,
          title: `Synthetic Live Counter Paper ${index + 1}`,
          confidential: false,
        };
      });

      const inserted = await admin.from("papers").insert(rows);
      expect(inserted.error).toBeNull();

      await expect
        .poll(
          async () => {
            const raw = (await counterCard.locator("dd").textContent())?.replace(/,/g, "") ?? "0";
            return Number(raw.trim());
          },
          { timeout: 45_000, intervals: [500] },
        )
        .toBeGreaterThanOrEqual(beforeCount + 1);

      expect(livePollCount).toBeGreaterThanOrEqual(1);
    } finally {
      page.off("response", onResponse);
      await page.unrouteAll({ behavior: "ignoreErrors" });
      if (addedPaperIds.length > 0) {
        await admin.from("papers").delete().in("id", addedPaperIds);
      }
    }
  });
});
