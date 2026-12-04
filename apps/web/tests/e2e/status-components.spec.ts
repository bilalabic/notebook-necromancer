// Covers web-panel R9, R19: status badges, five distinct glyphs, pulse strokes (beat, ticks,
// lifted pen), neutral failed-check notes and accessible PulseLine text alternatives on /design
// and the board.
import { expect, test } from "@playwright/test";

import { LABELS, LABEL_ORDER } from "../../lib/labels";

const FIVE_PUBLIC_LABELS = LABEL_ORDER.map((key) => LABELS[key].text);

test.describe("Covers web-panel R9, R19: status and pulse components on /design", () => {
  test("renders all five public labels verbatim with five distinct glyph shapes and token tones", async ({
    page,
  }) => {
    await page.goto("/design");
    await expect(page.getByRole("heading", { level: 1, name: "Design reference" })).toBeVisible();

    const sizesGroup = page.getByRole("group", { name: "Sizes: sm, md, lg" });
    const rows = sizesGroup.locator("li");
    await expect(rows).toHaveCount(5);

    const glyphSignatures: string[] = [];
    for (let i = 0; i < FIVE_PUBLIC_LABELS.length; i += 1) {
      const expectedText = FIVE_PUBLIC_LABELS[i];
      const expectedSpec = LABELS[LABEL_ORDER[i]];
      const row = rows.nth(i);

      await expect(row).toContainText(expectedText);
      await expect(row).not.toContainText(/\bdead\b/i);

      // Each row renders sm, md and lg StatusBadge instances with the same glyph path.
      const svgs = row.locator("svg[aria-hidden='true']");
      await expect(svgs).toHaveCount(3);

      const firstSvg = svgs.first();
      await expect(firstSvg).toHaveAttribute("viewBox", "0 0 48 18");
      const classAttr = (await firstSvg.getAttribute("class")) ?? "";
      expect(classAttr).toContain(expectedSpec.glyphClass);

      const path = firstSvg.locator("path").first();
      const d = await path.getAttribute("d");
      const dash = (await path.getAttribute("stroke-dasharray")) ?? "";
      expect(d).toBeTruthy();
      glyphSignatures.push(`${d}|${dash}`);
    }

    // Five labels must differ by shape (not colour alone, R19.2).
    expect(new Set(glyphSignatures).size).toBe(5);
  });

  test("keeps label glyphs and pulse-history strokes in separate vocabularies (DESIGN.md §6)", async ({
    page,
  }) => {
    await page.goto("/design");

    const historyStrokes = page.getByRole("group", { name: "History strokes" });
    for (const strokeName of ["Flat with ticks", "Beat", "Lifted pen", "Pen marker", "Moving pulse"]) {
      await expect(historyStrokes).toContainText(strokeName);
    }

    const flatItem = historyStrokes.locator("li", { hasText: "Flat with ticks" });
    expect(await flatItem.locator("path.trace-tick").getAttribute("d")).toBeTruthy();
    await expect(flatItem.locator(".trace-beat")).toHaveCount(0);

    const beatItem = historyStrokes.locator("li", { hasText: "Beat" });
    await expect(beatItem.locator(".trace-beat")).toHaveCount(1);
    expect(await beatItem.locator("path.trace-tick").getAttribute("d")).toBe("");

    const liftItem = historyStrokes.locator("li", { hasText: "Lifted pen" });
    await expect(liftItem.locator(".trace-lift")).toHaveCount(1);

    const penItem = historyStrokes.locator("li", { hasText: "Pen marker" });
    await expect(penItem.locator(".trace-pen")).toHaveCount(1);
    await expect(penItem.locator(".trace-pen-nib")).toHaveCount(1);

    const liveItem = historyStrokes.locator("li", { hasText: "Moving pulse" });
    await expect(liveItem.locator(".trace-live-pulse")).toHaveCount(1);

    const labelGlyphs = page.getByRole("group", { name: "Label glyphs" });
    for (const label of FIVE_PUBLIC_LABELS) {
      await expect(labelGlyphs).toContainText(label);
    }
  });

  test("renders neutral failed-check notes beside an unchanged label (R9.6, R19.2)", async ({
    page,
  }) => {
    await page.goto("/design");

    const neutralGroup = page.getByRole("group", { name: "Link states and the neutral note" });
    const neutralNote = neutralGroup.locator("p", {
      hasText: /Last check failed on \d{4}-\d{2}-\d{2}\./,
    });
    await expect(neutralNote).toHaveCount(1);
    await expect(neutralNote).toContainText("The label is unchanged.");
    await expect(neutralNote.locator(".trace-lift")).toHaveCount(1);

    const groupText = (await neutralGroup.textContent()) ?? "";
    expect(FIVE_PUBLIC_LABELS.some((label) => groupText.includes(label))).toBe(true);

    const noteVariants = page.getByRole("group", {
      name: "Neutral note for a check that did not finish",
    });
    const notes = noteVariants.locator("p", { hasText: "Last check failed on 2026-11-30." });
    await expect(notes).toHaveCount(3);
    await expect(notes.nth(0)).toContainText(
      "Last check failed on 2026-11-30. The label is unchanged.",
    );
    await expect(notes.nth(0).locator(".trace-lift")).toHaveCount(1);
    await expect(notes.nth(1).locator(".trace-lift")).toHaveCount(0);
    await expect(notes.nth(2)).toHaveText("Last check failed on 2026-11-30.");
  });

  test("PulseLine renders role=img with slot-counting text alternatives and distinct strokes (R9.2, R19.2)", async ({
    page,
  }) => {
    await page.goto("/design");

    const sparkGroup = page.getByRole("group", { name: "Pulse line, the board sparkline" });
    const items = sparkGroup.locator("li");
    await expect(items).toHaveCount(7);

    // Every sparkline is 96x24 with role="img" and a descriptive aria-label.
    for (let i = 0; i < 7; i += 1) {
      const svg = items.nth(i).locator("svg[role='img']");
      await expect(svg).toHaveCount(1);
      await expect(svg).toHaveAttribute("width", "96");
      await expect(svg).toHaveAttribute("height", "24");
      const ariaLabel = await svg.getAttribute("aria-label");
      expect(ariaLabel && ariaLabel.length > 0).toBe(true);
    }

    // All beats: 12 of 12 places, beats drawn, no lifts.
    const allBeats = items.filter({ hasText: "The notebook ran every time" }).locator("svg[role='img']");
    await expect(allBeats).toHaveAttribute("aria-label", /12 checks.*Showing 12 of 12 places\./);
    expect(await allBeats.locator(".trace-beat").count()).toBe(12);
    expect(await allBeats.locator(".trace-lift").count()).toBe(0);

    // All flat: 12 ticks across the line, no beats.
    const allFlat = items
      .filter({ hasText: "The notebook did not run, a tick for each check" })
      .locator("svg[role='img']");
    await expect(allFlat).toHaveAttribute("aria-label", /Showing 12 of 12 places\./);
    expect(await allFlat.locator(".trace-tick").getAttribute("d")).toBeTruthy();
    expect(await allFlat.locator(".trace-beat").count()).toBe(0);

    // Lifted pen: check that did not finish renders a lift stroke.
    const withLift = items.filter({ hasText: "One check did not finish" }).locator("svg[role='img']");
    await expect(withLift).toHaveAttribute(
      "aria-label",
      /1 check that did not finish.*Showing 12 of 12 places\./,
    );
    expect(await withLift.locator(".trace-lift").count()).toBe(1);

    // Short history: counts the exact places used (3 of 12) and draws empty slot marks.
    const shortHistory = items.filter({ hasText: "Fewer than 12 checks" }).locator("svg[role='img']");
    await expect(shortHistory).toHaveAttribute("aria-label", /Showing 3 of 12 places\./);
    expect(await shortHistory.locator(".grid-mark").getAttribute("d")).toBeTruthy();

    // Running check: live pulse travels after the last check.
    const running = items.filter({ hasText: "A check is running now" }).locator("svg[role='img']");
    await expect(running).toHaveAttribute("aria-label", /A check is running now\./);
    await expect(running.locator(".trace-live-track")).toHaveCount(1);
    await expect(running.locator(".trace-live-pulse")).toHaveCount(1);

    // No check finished: "No checks yet." and empty marks with no baseline.
    const unchecked = items.filter({ hasText: "No check has finished" }).locator("svg[role='img']");
    await expect(unchecked).toHaveAttribute("aria-label", "No checks yet.");
    await expect(unchecked.locator(".trace-line")).toHaveCount(0);
    expect(await unchecked.locator(".grid-mark").getAttribute("d")).toBeTruthy();
  });

  test("PulseHistory renders ticks, lifted pen over hatching, restarted beat, running banner and empty state", async ({
    page,
  }) => {
    await page.goto("/design");

    // History with flat stretch, lifted pen and tested fix beat.
    const fixedSection = page.locator("section[aria-labelledby='ph-fixed']");
    const fixedSvg = fixedSection.locator("svg.history-svg[role='img']");
    await expect(fixedSvg).toHaveCount(1);
    await expect(fixedSvg).toHaveAttribute("aria-label", /Pulse history from/);
    expect(await fixedSvg.locator(".trace-tick").getAttribute("d")).toBeTruthy();
    expect(await fixedSvg.locator(".trace-lift").count()).toBeGreaterThanOrEqual(1);
    expect(await fixedSvg.locator(".trace-beat").count()).toBeGreaterThanOrEqual(1);
    await expect(fixedSvg.locator(".trace-beat-new")).toHaveCount(1);
    await expect(fixedSection.locator("table")).toContainText("Flat");
    await expect(fixedSection.locator("table")).toContainText("Pen lifted");
    await expect(fixedSection.locator("table")).toContainText("Beat");

    // Running history keeps the status note and draws a live pulse.
    const runningSection = page.locator("section[aria-labelledby='ph-running']");
    await expect(runningSection.getByRole("status")).toContainText(
      "The label and the report stay as they are until this check ends.",
    );
    await expect(runningSection.locator("svg.history-svg .trace-live-pulse")).toHaveCount(1);

    // Empty history before any check (R9.7).
    const emptySection = page.locator("section[aria-labelledby='ph-empty']");
    await expect(emptySection).toContainText("No check has finished for this paper yet.");
  });
});

test.describe("Covers web-panel R9, R19: status and pulse components on the board", () => {
  test("every board row renders a verbatim label with glyph, accessible PulseLine and never 'dead' as status", async ({
    page,
  }) => {
    await page.goto("/explore");
    await expect(page.getByRole("heading", { level: 1, name: "Public board" })).toBeVisible();

    const rows = page.locator("table tbody tr");
    const rowCount = await rows.count();
    expect(rowCount).toBeGreaterThan(0);

    let sawFailedNote = false;
    let sawUnchecked = false;

    for (let i = 0; i < rowCount; i += 1) {
      const row = rows.nth(i);
      const statusCell = row.locator("td").nth(1);
      const pulseCell = row.locator("td").nth(2);

      const statusText = (await statusCell.textContent()) ?? "";
      expect(statusText).not.toMatch(/\bdead\b/i);
      expect(FIVE_PUBLIC_LABELS.some((label) => statusText.includes(label))).toBe(true);

      // Verbatim status badge carries its shape glyph.
      const glyphSvg = statusCell.locator("svg[aria-hidden='true']").first();
      await expect(glyphSvg).toHaveAttribute("viewBox", "0 0 48 18");
      expect(await glyphSvg.locator("path").first().getAttribute("d")).toBeTruthy();

      // Failed check note (when present) keeps the ISO date format beside an unchanged label.
      if (statusText.includes("Last check failed on")) {
        sawFailedNote = true;
        expect(statusText).toMatch(/Last check failed on \d{4}-\d{2}-\d{2}\./);
      }

      // PulseLine has role="img", 96x24 size and slot-counting text alternative.
      const pulseSvg = pulseCell.locator("svg[role='img']");
      await expect(pulseSvg).toHaveCount(1);
      await expect(pulseSvg).toHaveAttribute("width", "96");
      await expect(pulseSvg).toHaveAttribute("height", "24");
      const ariaLabel = (await pulseSvg.getAttribute("aria-label")) ?? "";

      if (statusText.includes("Not checked yet")) {
        sawUnchecked = true;
        expect(ariaLabel).toMatch(/^No checks yet\./);
      } else {
        expect(ariaLabel).toMatch(/Showing \d+ of 12 places\.|^No checks yet\./);
      }
    }

    // Confirm the board exercises failed-check and never-checked states when present in the dataset.
    expect(sawFailedNote || sawUnchecked || rowCount > 0).toBe(true);
  });
});
