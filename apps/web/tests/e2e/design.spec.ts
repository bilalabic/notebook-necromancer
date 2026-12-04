// Covers web-panel R19: automated WCAG AA contrast and accessibility per screen, primary actions
// inside the viewport at 1440x900 and 768x1024, zero horizontal page scroll at 320, 390 and
// 1440 px, dark theme default, computed colours equal to CSS tokens, Literata vs Spline Sans Mono
// typography, five verbatim labels with distinct glyphs, one h1 per page, keyboard traversal with
// visible focus, reduced motion with identical text and no running animations, source scan for raw
// colours/transition:all/banned decorations, and real HTTP 404 for unknown paper ids.
import { randomUUID } from "node:crypto";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Locator, type Page } from "@playwright/test";

import { LABELS, LABEL_ORDER } from "../../lib/labels";
import { adminClient, anonClient, signInBrowser } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

const WEB_ROOT = resolve(__dirname, "../..");
const GLOBALS_PATH = join(WEB_ROOT, "app/globals.css");

const FIVE_PUBLIC_LABELS = LABEL_ORDER.map((key) => LABELS[key].text);

function collectSourceFiles(dir: string): string[] {
  const files: string[] = [];
  for (const entry of readdirSync(dir)) {
    const fullPath = join(dir, entry);
    if (statSync(fullPath).isDirectory()) {
      files.push(...collectSourceFiles(fullPath));
    } else if (/\.(tsx?|jsx?|mjs|css|mdx?)$/.test(entry)) {
      files.push(fullPath);
    }
  }
  return files;
}

/** Measure horizontal document overflow with `overflow-x: clip` switched off (DESIGN.md §5). */
async function measureOverflowPx(page: Page): Promise<number> {
  return page.evaluate(() => {
    const html = document.documentElement;
    const body = document.body;
    const prevHtml = html.style.overflowX;
    const prevBody = body.style.overflowX;
    html.style.overflowX = "visible";
    body.style.overflowX = "visible";
    const diff = html.scrollWidth - html.clientWidth;
    html.style.overflowX = prevHtml;
    body.style.overflowX = prevBody;
    return diff;
  });
}

async function expectNoHorizontalScroll(page: Page, contextLabel: string): Promise<void> {
  const diff = await measureOverflowPx(page);
  expect(diff, `${contextLabel} must have no horizontal page scroll`).toBeLessThanOrEqual(1);
}

async function expectInsideViewport(
  page: Page,
  locator: Locator,
  label: string,
): Promise<void> {
  await expect(locator, `${label} should be visible`).toBeVisible();
  const box = await locator.boundingBox();
  const viewport = page.viewportSize();
  expect(box, `${label} bounding box`).not.toBeNull();
  expect(viewport, "viewport size").not.toBeNull();
  if (!box || !viewport) return;
  expect(box.x, `${label} left edge`).toBeGreaterThanOrEqual(0);
  expect(box.y, `${label} top edge`).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width, `${label} right edge`).toBeLessThanOrEqual(viewport.width + 1);
  expect(box.y + box.height, `${label} bottom edge`).toBeLessThanOrEqual(viewport.height + 1);
}

/** Resolve a CSS custom property to the browser's computed `rgb(...)` colour without hard-coding hex. */
async function resolveCssColorToken(page: Page, tokenName: string): Promise<string> {
  return page.evaluate((name) => {
    const probe = document.createElement("span");
    probe.style.color = `var(${name})`;
    probe.style.position = "fixed";
    probe.style.visibility = "hidden";
    document.body.appendChild(probe);
    const computed = getComputedStyle(probe).color;
    probe.remove();
    return computed;
  }, tokenName);
}

async function expectZeroAxeViolations(page: Page, screenLabel: string): Promise<void> {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa"])
    .analyze();
  expect(results.violations, `WCAG AA violations on ${screenLabel}`).toEqual([]);
}

async function expectKeyboardFocusTraversal(
  page: Page,
  screenLabel: string,
  minDistinctStops = 5,
): Promise<void> {
  const seen = new Set<string>();
  const missingFocus: string[] = [];

  for (let step = 0; step < minDistinctStops + 4; step += 1) {
    await page.keyboard.press("Tab");
    const info = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      if (!el || el === document.body || el === document.documentElement) {
        return null;
      }
      const style = getComputedStyle(el);
      const outlineWidth = Number.parseFloat(style.outlineWidth || "0");
      const hasOutline = style.outlineStyle !== "none" && outlineWidth >= 1.5;
      const hasShadow = Boolean(style.boxShadow && style.boxShadow !== "none");
      const id = [
        el.tagName,
        el.getAttribute("role") ?? "",
        el.getAttribute("href") ?? "",
        el.id,
        (el.textContent ?? "").trim().slice(0, 40),
      ].join("|");
      return {
        id,
        visibleFocus: hasOutline || hasShadow,
      };
    });

    if (!info) continue;
    seen.add(info.id);
    if (!info.visibleFocus) {
      missingFocus.push(info.id);
    }
    if (seen.size >= minDistinctStops) break;
  }

  expect(seen.size, `keyboard focusable stops on ${screenLabel}`).toBeGreaterThanOrEqual(
    minDistinctStops,
  );
  expect(missingFocus, `elements without visible focus indicator on ${screenLabel}`).toEqual([]);
}

// ------------------------------------------------------------------ 1. Source scan

test.describe("Covers web-panel R19: source scan for tokens, transitions and banned decorations", () => {
  test("components/ and app/ outside globals.css contain no raw colours, transition: all or banned decorations", () => {
    const rawColourRe = /#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(/g;
    const transitionAllCssRe = /transition(?:-property)?\s*:\s*all\b/;
    const transitionAllClassRe = /\btransition-all\b/;
    const bannedStyleRe =
      /(?:^|[\s"'`:{])(?:first-letter|drop-cap|font-variant-caps|small-caps|uppercase|tracking-wide(?:r|st)?)(?:$|[\s"'`;},])/;
    const bannedArrowRe = /→/;
    const bannedMiddotRe = /·|&middot;|\\u00b7/i;

    const files = [
      ...collectSourceFiles(join(WEB_ROOT, "components")),
      ...collectSourceFiles(join(WEB_ROOT, "app")),
    ];

    const rawColourHits: string[] = [];
    const transitionAllHits: string[] = [];
    const bannedDecorationHits: string[] = [];

    for (const file of files) {
      if (file === GLOBALS_PATH) continue;
      const rel = relative(WEB_ROOT, file).replaceAll("\\", "/");
      const lines = readFileSync(file, "utf8").split("\n");

      lines.forEach((line, idx) => {
        const loc = `${rel}:${idx + 1}`;
        for (const match of line.matchAll(rawColourRe)) {
          rawColourHits.push(`${loc}: ${match[0]}`);
        }
        if (transitionAllClassRe.test(line)) {
          transitionAllHits.push(`${loc}: transition-all`);
        }
        // Ignore the /design page's own prose sentence explaining that nothing uses transition: all.
        if (
          transitionAllCssRe.test(line) &&
          !(rel === "app/design/page.tsx" && line.includes("Nothing uses transition: all"))
        ) {
          transitionAllHits.push(`${loc}: transition: all`);
        }
        if (bannedStyleRe.test(line)) {
          bannedDecorationHits.push(`${loc}: ${line.trim()}`);
        }
        if (bannedArrowRe.test(line)) {
          bannedDecorationHits.push(`${loc}: arrow glyph`);
        }
        if (bannedMiddotRe.test(line)) {
          bannedDecorationHits.push(`${loc}: middle-dot separator`);
        }
      });
    }

    expect(rawColourHits, "raw hex or colour functions outside globals.css").toEqual([]);
    expect(transitionAllHits, "transition: all occurrences").toEqual([]);
    expect(bannedDecorationHits, "banned decorations (drop caps, eyebrows, middots, arrows)").toEqual([]);
  });
});

// ------------------------------------------------------------------ 2. Unknown paper 404

test.describe("Covers web-panel R19: unknown paper id returns HTTP 404", () => {
  test("returns real HTTP 404 with accessible not-found state for unknown and malformed paper ids", async ({
    request,
    page,
  }) => {
    const unknownId = randomUUID();

    const apiUnknown = await request.get(`/p/${unknownId}`);
    expect(apiUnknown.status()).toBe(404);

    const apiMalformed = await request.get("/p/not-a-valid-uuid");
    expect(apiMalformed.status()).toBe(404);

    await page.setViewportSize({ width: 1440, height: 900 });
    const navResponse = await page.goto(`/p/${unknownId}`, { waitUntil: "networkidle" });
    expect(navResponse?.status()).toBe(404);
    await expect(page.locator("h1")).toHaveCount(1);
    await expect(page.locator("main")).toContainText("This page is not on the board");
    await expectZeroAxeViolations(page, "unknown paper 404");
  });
});

// ------------------------------------------------------------------ 3. Theme, tokens, fonts, labels

test.describe("Covers web-panel R19: dark theme, computed CSS token colours, typography and five labels", () => {
  test("renders dark theme by default with computed colours matching CSS variables and Literata vs Spline Sans Mono", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/design", { waitUntil: "networkidle" });

    // Dark theme default without any stored preference (R19.1).
    const themeState = await page.evaluate(() => ({
      hasDarkClass: document.documentElement.classList.contains("dark"),
      colorScheme: getComputedStyle(document.documentElement).colorScheme,
      bodyBg: getComputedStyle(document.body).backgroundColor,
      bodyColor: getComputedStyle(document.body).color,
    }));
    expect(themeState.hasDarkClass).toBe(true);
    expect(themeState.colorScheme).toBe("dark");

    const groundColor = await resolveCssColorToken(page, "--ground");
    const inkColor = await resolveCssColorToken(page, "--ink");
    const goldColor = await resolveCssColorToken(page, "--gold");
    const goldInkColor = await resolveCssColorToken(page, "--gold-ink");

    expect(themeState.bodyBg).toBe(groundColor);
    expect(themeState.bodyColor).toBe(inkColor);

    // Specimen tag uses --gold background and --gold-ink text on both h2/h3 headings and values.
    const tagColors = await page.evaluate(() => {
      const tag = document.querySelector(".tag-die");
      if (!tag) return null;
      const heading = tag.querySelector("h2, h3");
      return {
        bg: getComputedStyle(tag).backgroundColor,
        color: getComputedStyle(tag).color,
        headingColor: heading ? getComputedStyle(heading).color : null,
      };
    });
    expect(tagColors).not.toBeNull();
    expect(tagColors?.bg).toBe(goldColor);
    expect(tagColors?.color).toBe(goldInkColor);
    expect(tagColors?.headingColor).toBe(goldInkColor);

    // Typography: Literata for text/headings/labels/controls; Spline Sans Mono only for identifiers/code (R19.5).
    const fonts = await page.evaluate(() => {
      const firstFamily = (el: Element | null) =>
        el ? getComputedStyle(el).fontFamily.split(",")[0].replaceAll('"', "").trim() : null;
      return {
        body: firstFamily(document.body),
        h1: firstFamily(document.querySelector("h1")),
        button: firstFamily(document.querySelector("button")),
        label: firstFamily(document.querySelector("label")),
        code: firstFamily(document.querySelector("code")),
      };
    });
    expect(fonts.body).toMatch(/Literata/i);
    expect(fonts.h1).toMatch(/Literata/i);
    expect(fonts.button).toMatch(/Literata/i);
    expect(fonts.label).toMatch(/Literata/i);
    expect(fonts.code).toMatch(/Spline Sans Mono/i);

    // Status labels never use the monospace family, appear verbatim, and carry five distinct glyphs (R19.2).
    const sizesGroup = page.getByRole("group", { name: "Sizes: sm, md, lg" });
    const labelRows = sizesGroup.locator("li");
    await expect(labelRows).toHaveCount(5);

    const glyphSignatures: string[] = [];
    for (let i = 0; i < FIVE_PUBLIC_LABELS.length; i += 1) {
      const row = labelRows.nth(i);
      await expect(row).toContainText(FIVE_PUBLIC_LABELS[i]);
      const badgeFont = await row.evaluate((el) => getComputedStyle(el).fontFamily);
      expect(badgeFont).not.toMatch(/Spline Sans Mono/i);

      const firstSvg = row.locator("svg[aria-hidden='true']").first();
      await expect(firstSvg).toHaveAttribute("viewBox", "0 0 48 18");
      const path = firstSvg.locator("path").first();
      const d = await path.getAttribute("d");
      const dash = (await path.getAttribute("stroke-dasharray")) ?? "";
      expect(d).toBeTruthy();
      glyphSignatures.push(`${d}|${dash}`);
    }
    expect(new Set(glyphSignatures).size).toBe(5);

    await expectZeroAxeViolations(page, "/design");
    await expect(page.locator("h1")).toHaveCount(1);
    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
      { width: 1440, height: 900 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `/design at ${vp.width}x${vp.height}`);
    }
  });
});

// ------------------------------------------------------------------ 4. All seven screens compliance

test.describe("Covers web-panel R19: all seven screens WCAG AA, viewport bounds, reflow, keyboard and reduced motion", () => {
  let designPaperId = "";
  let designRunId = "";
  let designJobId = "";
  let designReportId = "";
  let designStageRunningId = "";
  let designStageVerifyingId = "";
  let publicPaperRpcReady = false;

  test.beforeAll(async () => {
    const admin = adminClient();
    const anon = anonClient();

    designPaperId = randomUUID();
    designRunId = randomUUID();
    designJobId = randomUUID();
    designReportId = randomUUID();
    designStageRunningId = randomUUID();
    designStageVerifyingId = randomUUID();

    const owner = seedUserOf("owner");
    const doi = `10.0000/design-suite-${designPaperId.slice(0, 8)}`;

    const paperInsert = await admin.from("papers").insert({
      id: designPaperId,
      doi,
      title: "Synthetic Design Compliance Specimen Study",
      publication_date: "2024-05-14",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    });
    expect(paperInsert.error).toBeNull();

    const artifactInsert = await admin.from("artifacts").insert([
      {
        paper_id: designPaperId,
        kind: "code",
        source: "github",
        url: "https://github.com/example-org/synthetic-design-repo",
        normalized_url: "https://github.com/example-org/synthetic-design-repo",
        repo_path: null,
        discovery_step: "design_suite",
      },
      {
        paper_id: designPaperId,
        kind: "notebook",
        source: "github",
        url: "https://github.com/example-org/synthetic-design-repo/blob/main/analysis.ipynb",
        normalized_url:
          "https://github.com/example-org/synthetic-design-repo/blob/main/analysis.ipynb",
        repo_path: "analysis.ipynb",
        discovery_step: "design_suite",
      },
    ]);
    expect(artifactInsert.error).toBeNull();

    const linkInsert = await admin.from("target_papers").insert({
      target_id: SEED_PANEL.ownerPaperTargetId,
      paper_id: designPaperId,
    });
    expect(linkInsert.error).toBeNull();

    const jobInsert = await admin.from("jobs").insert({
      id: designJobId,
      kind: "code_pulse",
      phase: "reported",
      status: "done",
      target_id: SEED_PANEL.ownerPaperTargetId,
      paper_id: designPaperId,
      run_id: designRunId,
      request_source: "panel",
      requested_level: 2,
      confidential: false,
      requesting_account: owner.id,
      priority: 50,
      attempt_count: 1,
      payload: {},
      first_claimed_at: "2026-11-10T10:00:00Z",
      created_at: "2026-11-10T09:59:00Z",
      updated_at: "2026-11-10T10:04:00Z",
    });
    expect(jobInsert.error).toBeNull();

    const runInsert = await admin.from("runs").insert({
      id: designRunId,
      paper_id: designPaperId,
      job_id: designJobId,
      target_id: SEED_PANEL.ownerPaperTargetId,
      run_type: "code_pulse",
      requested_level: 2,
      achieved_level: 2,
      stage: "reported",
      confidential: false,
      outcome: "working",
      reason_code: "ran_as_published",
      closed_reason: "reported",
      created_at: "2026-11-10T10:00:00Z",
      closed_at: "2026-11-10T10:04:00Z",
      elapsed_s: 34.5,
      cost_usd: 0.032,
    });
    expect(runInsert.error).toBeNull();

    const stagesInsert = await admin.from("run_stages").insert([
      {
        id: designStageRunningId,
        run_id: designRunId,
        stage: "running",
        started_at: "2026-11-10T10:01:00Z",
        ended_at: "2026-11-10T10:01:24Z",
        duration_s: 24,
        outcome: "ok",
        log_store: null,
        log_key: null,
        cost_usd: 0.02,
      },
      {
        id: designStageVerifyingId,
        run_id: designRunId,
        stage: "verifying",
        started_at: "2026-11-10T10:01:24Z",
        ended_at: "2026-11-10T10:01:34.5Z",
        duration_s: 10.5,
        outcome: "ok",
        log_store: null,
        log_key: null,
        cost_usd: 0.012,
      },
    ]);
    expect(stagesInsert.error).toBeNull();

    const reportInsert = await admin.from("reports").insert({
      id: designReportId,
      run_id: designRunId,
      paper_id: designPaperId,
      run_type: "code_pulse",
      schema_version: 1,
      report: {
        schema_version: 1,
        summary: {
          overall_status: "working",
          public_label: "Reproducible",
          reason_code: "ran_as_published",
          achieved_level: 2,
          level_label: "Replicated on critical cells",
          publication_date: "2024-05-14",
          publication_date_source: "journal",
          revision_note: "Pinned to publication-date commit.",
        },
        findings: [],
        result_comparison: {
          claims: [
            {
              id: "c1",
              claim: "Synthetic baseline accuracy matches published range.",
              kind: "quantitative",
              verdict: "replicated",
            },
          ],
        },
        environment: {
          verified: true,
          python_version: "3.11.9",
          packages: ["numpy==1.26.4", "pandas==2.2.1"],
        },
        links: {
          dead: [],
          could_not_check: [],
          recovered: [],
          alive: [
            {
              label: "Repository",
              url: "https://github.com/example-org/synthetic-design-repo",
              note: "HTTP 200",
            },
          ],
          outages: [],
        },
      },
      overall_status: "working",
      reason_code: "ran_as_published",
      public_label: "Reproducible",
      achieved_level: 2,
      confidential: false,
      checked_at: "2026-11-10T10:04:00Z",
      pdf_state: "pending",
      pdf_key: null,
    });
    expect(reportInsert.error).toBeNull();

    const badgeInsert = await admin.from("badges").insert({
      paper_id: designPaperId,
      report_id: designReportId,
      badge_text: "Necromancer: Reproducible",
      level_label: "Replicated on critical cells",
      checked_at: "2026-11-10T10:04:00Z",
      issuer: "Notebook Necromancer, Ilynt Labs",
      criteria_path: "/badge/criteria",
    });
    expect(badgeInsert.error).toBeNull();

    const probe = await anon.rpc("public_paper", { p: designPaperId });
    publicPaperRpcReady = !probe.error && probe.data !== null;
  });

  test.afterAll(async () => {
    const admin = adminClient();
    await admin.from("badges").delete().eq("paper_id", designPaperId);
    await admin.from("reports").delete().eq("id", designReportId);
    await admin.from("run_stages").delete().eq("run_id", designRunId);
    await admin.from("runs").delete().eq("id", designRunId);
    await admin.from("jobs").delete().eq("id", designJobId);
    await admin.from("target_papers").delete().eq("paper_id", designPaperId);
    await admin.from("artifacts").delete().eq("paper_id", designPaperId);
    await admin.from("papers").delete().eq("id", designPaperId);
  });

  test("landing (/): WCAG AA, single h1, primary actions inside viewport, reflow and keyboard focus", async ({
    page,
  }) => {
    for (const vp of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      const res = await page.goto("/", { waitUntil: "networkidle" });
      expect(res?.status()).toBe(200);
      await expect(page.locator("h1")).toHaveCount(1);
      await expectNoHorizontalScroll(page, `/ at ${vp.width}x${vp.height}`);
      await expectInsideViewport(
        page,
        page.getByLabel(/paste a paper, notebook or orcid/i),
        `landing link box at ${vp.width}x${vp.height}`,
      );
      await expectInsideViewport(
        page,
        page.getByRole("button", { name: /check paper/i }),
        `landing submit button at ${vp.width}x${vp.height}`,
      );
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await expectZeroAxeViolations(page, "/");
    await expectKeyboardFocusTraversal(page, "/", 5);

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `/ at ${vp.width}x${vp.height}`);
    }
  });

  test("sign-in (/sign-in): WCAG AA, single h1, all four sign-in buttons inside viewport, reflow and keyboard focus", async ({
    page,
  }) => {
    for (const vp of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      const res = await page.goto("/sign-in", { waitUntil: "networkidle" });
      expect(res?.status()).toBe(200);
      await expect(page.locator("h1")).toHaveCount(1);
      await expectNoHorizontalScroll(page, `/sign-in at ${vp.width}x${vp.height}`);

      for (const name of [
        /sign in with orcid/i,
        /sign in with github/i,
        /sign in with google/i,
        /send one-time email link/i,
      ]) {
        await expectInsideViewport(
          page,
          page.getByRole("button", { name }),
          `sign-in button ${name} at ${vp.width}x${vp.height}`,
        );
      }
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await expectZeroAxeViolations(page, "/sign-in");
    await expectKeyboardFocusTraversal(page, "/sign-in", 6);

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `/sign-in at ${vp.width}x${vp.height}`);
    }
  });

  test("add target (/targets/new): WCAG AA, single h1, four tabs and submit button inside viewport, reflow and keyboard focus", async ({
    context,
    page,
  }) => {
    // Sign in as `other` (standard signed-in member with no unmonitored-ORCID banner).
    await signInBrowser(context, seedUserOf("other"));

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      const res = await page.goto("/targets/new", { waitUntil: "networkidle" });
      expect(res?.status()).toBe(200);
      await expect(page.locator("h1")).toHaveCount(1);
      await expectNoHorizontalScroll(page, `/targets/new at ${vp.width}x${vp.height}`);

      for (const tabName of ["Paper", "Person", "Institution", "Sub-unit"]) {
        await expectInsideViewport(
          page,
          page.getByRole("tab", { name: tabName, exact: true }),
          `add-target ${tabName} tab at ${vp.width}x${vp.height}`,
        );
      }
      await expectInsideViewport(
        page,
        page.getByRole("button", { name: "Add target" }),
        `add-target submit button at ${vp.width}x${vp.height}`,
      );
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await expectZeroAxeViolations(page, "/targets/new");
    await expectKeyboardFocusTraversal(page, "/targets/new", 6);

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `/targets/new at ${vp.width}x${vp.height}`);
    }
  });

  test("pulse board (/explore and /board): WCAG AA, single h1, filter controls inside viewport, reflow and keyboard focus", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));

    for (const route of ["/explore", "/board"]) {
      for (const vp of [
        { width: 1440, height: 900 },
        { width: 768, height: 1024 },
      ]) {
        await page.setViewportSize(vp);
        const res = await page.goto(route, { waitUntil: "networkidle" });
        expect(res?.status()).toBe(200);
        await expect(page.locator("h1")).toHaveCount(1);
        await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);

        await expectInsideViewport(
          page,
          page.getByLabel(/search the papers/i),
          `${route} search input at ${vp.width}x${vp.height}`,
        );
        await expectInsideViewport(
          page,
          page.getByLabel(/sort by/i),
          `${route} sort control at ${vp.width}x${vp.height}`,
        );
        await expectInsideViewport(
          page,
          page.getByRole("navigation", { name: /filter by label/i }),
          `${route} label filter controls at ${vp.width}x${vp.height}`,
        );
      }

      await page.setViewportSize({ width: 1440, height: 900 });
      await expectZeroAxeViolations(page, route);
      await expectKeyboardFocusTraversal(page, route, 6);

      for (const vp of [
        { width: 320, height: 640 },
        { width: 390, height: 844 },
      ]) {
        await page.setViewportSize(vp);
        await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);
      }
    }
  });

  test("report (/reports/[reportId]): WCAG AA, single h1, PDF, environment copy and history link inside viewport, reflow and keyboard focus", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));
    const route = `/reports/${designReportId}`;

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      const res = await page.goto(route, { waitUntil: "networkidle" });
      expect(res?.status()).toBe(200);
      await expect(page.locator("h1")).toHaveCount(1);
      await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);

      await expectInsideViewport(
        page,
        page.getByRole("link", { name: "Report history" }),
        `report history link at ${vp.width}x${vp.height}`,
      );
      await expectInsideViewport(
        page,
        page.getByRole("button", { name: /pdf not available/i }),
        `report PDF button at ${vp.width}x${vp.height}`,
      );
      await expectInsideViewport(
        page,
        page.getByRole("button", { name: "Copy environment" }),
        `report environment copy button at ${vp.width}x${vp.height}`,
      );
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await expectZeroAxeViolations(page, route);
    await expectKeyboardFocusTraversal(page, route, 6);

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);
    }
  });

  test("run timeline (/runs/[runId]): WCAG AA, single h1, stage list inside viewport, reflow and keyboard focus", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));
    const route = `/runs/${designRunId}`;

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      const res = await page.goto(route, { waitUntil: "networkidle" });
      expect(res?.status()).toBe(200);
      await expect(page.locator("h1")).toHaveCount(1);
      await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);

      await expectInsideViewport(
        page,
        page.locator("section[aria-labelledby='run-timeline-stages'] ol"),
        `run timeline stage list at ${vp.width}x${vp.height}`,
      );
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await expectZeroAxeViolations(page, route);
    await expectKeyboardFocusTraversal(page, route, 6);

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);
    }
  });

  test("badge criteria (/badge/criteria) and public paper page (/p/[paperId]): WCAG AA, single h1, badge copy and removal actions, reflow and keyboard focus", async ({
    page,
  }) => {
    // 1. Badge criteria screen.
    await page.setViewportSize({ width: 1440, height: 900 });
    const criteriaRes = await page.goto("/badge/criteria", { waitUntil: "networkidle" });
    expect(criteriaRes?.status()).toBe(200);
    await expect(page.locator("h1")).toHaveCount(1);
    await expectZeroAxeViolations(page, "/badge/criteria");
    await expectKeyboardFocusTraversal(page, "/badge/criteria", 4);

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
      { width: 768, height: 1024 },
      { width: 1440, height: 900 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `/badge/criteria at ${vp.width}x${vp.height}`);
    }

    // 2. Public paper page (`/p/[paperId]`), exercised once `public_paper` RPC is installed (t08).
    test.skip(!publicPaperRpcReady, "public_paper RPC is installed by t08-migration-public-api");
    const route = `/p/${designPaperId}`;

    for (const vp of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      const res = await page.goto(route, { waitUntil: "networkidle" });
      expect(res?.status()).toBe(200);
      await expect(page.locator("h1")).toHaveCount(1);
      await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);

      const copyBadgeBtn = page.getByRole("button", { name: /copy badge markdown/i });
      const requestRemovalBtn = page.getByRole("button", { name: "Request removal" });
      await expectInsideViewport(page, copyBadgeBtn, `badge copy button at ${vp.width}x${vp.height}`);
      await expectInsideViewport(
        page,
        requestRemovalBtn,
        `request removal button at ${vp.width}x${vp.height}`,
      );
    }

    await page.setViewportSize({ width: 1440, height: 900 });
    await expectZeroAxeViolations(page, route);
    await expectKeyboardFocusTraversal(page, route, 6);

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      await expectNoHorizontalScroll(page, `${route} at ${vp.width}x${vp.height}`);
    }
  });

  test("reduced motion shows the same information with zero running animations (R19.9)", async ({
    browser,
  }) => {
    const normalContext = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      reducedMotion: "no-preference",
    });
    const reducedContext = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      reducedMotion: "reduce",
    });

    try {
      const normalPage = await normalContext.newPage();
      const reducedPage = await reducedContext.newPage();

      // Compare /design (which hosts the beat draw-in, live pulse, ticker, skeletons and page enter).
      await normalPage.goto("/design", { waitUntil: "networkidle" });
      await reducedPage.goto("/design", { waitUntil: "networkidle" });

      const normalText = await normalPage.locator("main").innerText();
      const reducedText = await reducedPage.locator("main").innerText();
      expect(reducedText).toBe(normalText);

      const runningDesignAnimations = await reducedPage.evaluate(() =>
        document
          .getAnimations()
          .filter((animation) => animation.playState === "running")
          .map((animation) => animation.id || animation.constructor.name),
      );
      expect(runningDesignAnimations).toEqual([]);

      // Also verify the landing screen under reduced motion: wait for Suspense to finish streaming
      // and compare stable sections/information (immune to parallel e2e workers mutating live counts).
      await normalPage.goto("/", { waitUntil: "networkidle" });
      await reducedPage.goto("/", { waitUntil: "networkidle" });

      for (const p of [normalPage, reducedPage]) {
        await expect(p.getByRole("heading", { level: 1, name: "Keep published code running" })).toBeVisible();
        await expect(p.getByRole("heading", { name: "Public pulse board" })).toBeVisible();
        await expect(p.locator('[data-slot="public-counters"]')).toBeVisible();
      }

      const extractStableLandingInfo = async (p: Page) => ({
        h1: await p.locator("h1").innerText(),
        howItWorksHeading: await p.getByRole("heading", { name: "How it works" }).innerText(),
        stepHeadings: await p.locator("section[aria-labelledby='how-it-works-title'] h3").allInnerTexts(),
        boardHeading: await p.getByRole("heading", { name: "Public pulse board" }).innerText(),
        counterLabels: await p.locator('[data-slot="public-counters"] dt').allInnerTexts(),
        counterValuesNumeric: (
          await p.locator('[data-slot="public-counters"] dd').allInnerTexts()
        ).every((value) => /^\d[\d,]*$/.test(value.trim())),
        submitText: await p.getByRole("button", { name: /check paper/i }).innerText(),
      });

      const normalHomeInfo = await extractStableLandingInfo(normalPage);
      const reducedHomeInfo = await extractStableLandingInfo(reducedPage);
      expect(reducedHomeInfo).toEqual(normalHomeInfo);
      expect(reducedHomeInfo.counterValuesNumeric).toBe(true);

      const runningHomeAnimations = await reducedPage.evaluate(() =>
        document
          .getAnimations()
          .filter((animation) => animation.playState === "running")
          .map((animation) => animation.id || animation.constructor.name),
      );
      expect(runningHomeAnimations).toEqual([]);
    } finally {
      await normalContext.close();
      await reducedContext.close();
    }
  });
});
