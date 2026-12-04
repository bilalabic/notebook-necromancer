import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient } from "./helpers";

test.describe("Covers web-panel R10, R10.11: public board and counters", () => {
  test("lists public papers only, excludes confidential and removed papers, and renders neutral wording", async ({
    page,
  }) => {
    const admin = adminClient();
    const publicPaperId = randomUUID();
    const confidentialPaperId = randomUUID();
    const removedPaperId = randomUUID();
    const removalId = randomUUID();

    const publicTitle = `Synthetic Public Explore ${publicPaperId.slice(0, 8)}`;
    const confidentialTitle = `Synthetic Secret Explore ${confidentialPaperId.slice(0, 8)}`;
    const removedTitle = `Synthetic Removed Explore ${removedPaperId.slice(0, 8)}`;

    try {
      const insertPapers = await admin.from("papers").insert([
        {
          id: publicPaperId,
          doi: `10.0000/explore-pub-${publicPaperId.slice(0, 8)}`,
          title: publicTitle,
          confidential: false,
        },
        {
          id: confidentialPaperId,
          doi: `10.0000/explore-conf-${confidentialPaperId.slice(0, 8)}`,
          title: confidentialTitle,
          confidential: true,
        },
        {
          id: removedPaperId,
          doi: `10.0000/explore-rem-${removedPaperId.slice(0, 8)}`,
          title: removedTitle,
          confidential: false,
        },
      ]);
      expect(insertPapers.error).toBeNull();

      const insertRemoval = await admin.from("removal_requests").insert({
        id: removalId,
        paper_id: removedPaperId,
        contact_email: "author@seed.example.test",
        ip_hash: `synthetic-hash-${removalId}`,
        status: "accepted_operator",
      });
      expect(insertRemoval.error).toBeNull();

      await page.goto("/explore");
      await expect(page.getByRole("heading", { level: 1, name: "Public board" })).toBeVisible();

      // Public paper appears; confidential and removed papers never appear (R10.1, R10.2, R10.4).
      await expect(page.getByRole("link", { name: publicTitle })).toBeVisible();
      await expect(page.getByText(confidentialTitle)).toHaveCount(0);
      await expect(page.getByText(removedTitle)).toHaveCount(0);

      // Three counters match public.public_counters() (R10.11).
      const rpc = await admin.rpc("public_counters");
      expect(rpc.error).toBeNull();
      const expected = rpc.data as {
        public_papers: number;
        notebooks_rerun_week: number;
        tested_fixes: number;
      };
      const counters = page.locator('[data-slot="public-counters"]');
      await expect(
        counters.locator("> div").filter({ hasText: "Public papers" }).locator("dd"),
      ).toHaveText(new Intl.NumberFormat("en-GB").format(expected.public_papers));
      await expect(
        counters.locator("> div").filter({ hasText: "Notebooks re-run this week" }).locator("dd"),
      ).toHaveText(new Intl.NumberFormat("en-GB").format(expected.notebooks_rerun_week));
      await expect(
        counters.locator("> div").filter({ hasText: "Tested fixes" }).locator("dd"),
      ).toHaveText(new Intl.NumberFormat("en-GB").format(expected.tested_fixes));

      // Search filter narrows to the seeded public paper.
      await page.getByLabel("Search the papers").fill(publicPaperId.slice(0, 8));
      await expect(page.locator("tbody tr")).toHaveCount(1);
      await expect(page.getByRole("link", { name: publicTitle })).toBeVisible();

      // Neutral wording: never "dead", "wrong" or "broken" as a paper status (R10.8).
      const tableText = (await page.locator("table").textContent()) ?? "";
      expect(tableText).not.toMatch(/\b(dead|wrong|broken)\b/i);
    } finally {
      await admin.from("removal_requests").delete().eq("id", removalId);
      await admin
        .from("papers")
        .delete()
        .in("id", [publicPaperId, confidentialPaperId, removedPaperId]);
    }
  });
});
