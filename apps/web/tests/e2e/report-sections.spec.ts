// Covers web-panel R11: report sections (claim table verdicts/confidence/partial factor/budget
// exceeded, environment copy button yielding name==version, separate Link dead / Could not be
// checked groups and outages, data_missing guard, resurrection spec link, separate Current version
// block, publication date source and revision note) and R19.4/R19.8 viewport bounds.
import { randomUUID } from "node:crypto";

import { expect, test, type Locator, type Page } from "@playwright/test";

import { adminClient, signInBrowser } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

type SeededIds = {
  paperIds: string[];
  runIds: string[];
  reportIds: string[];
  specRunIds: string[];
  targetPaperLinks: { target_id: string; paper_id: string }[];
  uploadedReportKeys: string[];
};

const FORBIDDEN_DATA_MISSING_LABELS = [
  "Replicated on critical cells",
  "Fully replicated",
  "Reproducible with a tested fix",
  "Reproducible",
] as const;

async function expectInsideViewport(page: Page, locator: Locator, label: string): Promise<void> {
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

test.describe("Covers web-panel R11: report sections (claims, environment, links, current version, date source and resurrection spec)", () => {
  const seeded: SeededIds = {
    paperIds: [],
    runIds: [],
    reportIds: [],
    specRunIds: [],
    targetPaperLinks: [],
    uploadedReportKeys: [],
  };

  let fullPaperId = "";
  let fullRunId = "";
  let fullReportId = "";
  let dataMissingWithClaimsReportId = "";
  let dataMissingEmptyClaimsReportId = "";

  const expectedPackagesText = "numpy==1.26.4\npandas==2.2.1\nscipy==1.13.0";

  test.beforeAll(async () => {
    const admin = adminClient();

    fullPaperId = randomUUID();
    const fullDoi = `10.0000/report-sections-full-${fullPaperId.slice(0, 8)}`;

    const missingClaimsPaperId = randomUUID();
    const missingClaimsDoi = `10.0000/report-sections-dm1-${missingClaimsPaperId.slice(0, 8)}`;

    const missingEmptyPaperId = randomUUID();
    const missingEmptyDoi = `10.0000/report-sections-dm2-${missingEmptyPaperId.slice(0, 8)}`;

    const paperInserts = await admin.from("papers").insert(
      [
        {
          id: fullPaperId,
          doi: fullDoi,
          title: "Synthetic Full Section Verification Study",
          publication_date: "2024-08-19",
          publication_date_precision: "day",
          publication_date_source: "journal",
          confidential: false,
        },
        {
          id: missingClaimsPaperId,
          doi: missingClaimsDoi,
          title: "Synthetic Unavailable Dataset Study",
          publication_date: "2024-03-11",
          publication_date_precision: "day",
          publication_date_source: "preprint",
          confidential: false,
        },
        {
          id: missingEmptyPaperId,
          doi: missingEmptyDoi,
          title: "Synthetic Empty Claims Missing Study",
          publication_date: "2024-02-05",
          publication_date_precision: "day",
          publication_date_source: "preprint",
          confidential: false,
        },
      ],
      { defaultToNull: false },
    );
    expect(paperInserts.error).toBeNull();
    seeded.paperIds.push(fullPaperId, missingClaimsPaperId, missingEmptyPaperId);

    const linksToInsert = [
      { target_id: SEED_PANEL.ownerPaperTargetId, paper_id: fullPaperId },
      { target_id: SEED_PANEL.ownerPaperTargetId, paper_id: missingClaimsPaperId },
      { target_id: SEED_PANEL.ownerPaperTargetId, paper_id: missingEmptyPaperId },
    ];
    const tpInsert = await admin
      .from("target_papers")
      .insert(linksToInsert, { defaultToNull: false });
    expect(tpInsert.error).toBeNull();
    seeded.targetPaperLinks.push(...linksToInsert);

    fullRunId = randomUUID();
    const missingClaimsRunId = randomUUID();
    const missingEmptyRunId = randomUUID();

    const runInserts = await admin.from("runs").insert(
      [
        {
          id: fullRunId,
          paper_id: fullPaperId,
          job_id: randomUUID(),
          target_id: SEED_PANEL.ownerPaperTargetId,
          run_type: "code_pulse",
          requested_level: 2,
          achieved_level: 2,
          stage: "reported",
          confidential: false,
          outcome: "working",
          reason_code: "critical_cells_ok",
          closed_reason: "reported",
          closed_at: "2026-12-03T11:30:00Z",
        },
        {
          id: missingClaimsRunId,
          paper_id: missingClaimsPaperId,
          job_id: randomUUID(),
          target_id: SEED_PANEL.ownerPaperTargetId,
          run_type: "code_pulse",
          requested_level: 2,
          achieved_level: 0,
          stage: "reported",
          confidential: false,
          outcome: "data_missing",
          reason_code: "data_unavailable",
          closed_reason: "reported",
          closed_at: "2026-12-03T09:00:00Z",
        },
        {
          id: missingEmptyRunId,
          paper_id: missingEmptyPaperId,
          job_id: randomUUID(),
          target_id: SEED_PANEL.ownerPaperTargetId,
          run_type: "code_pulse",
          requested_level: 1,
          achieved_level: 0,
          stage: "reported",
          confidential: false,
          outcome: "data_missing",
          reason_code: "code_link_missing",
          closed_reason: "reported",
          closed_at: "2026-12-03T08:00:00Z",
        },
      ],
      { defaultToNull: false },
    );
    expect(runInserts.error).toBeNull();
    seeded.runIds.push(fullRunId, missingClaimsRunId, missingEmptyRunId);

    // Upload synthetic resurrection spec files under reports bucket for the full run (R11.9).
    const reqKey = `resurrection/${fullRunId}/requirements.md`;
    const designKey = `resurrection/${fullRunId}/design.md`;
    const tasksKey = `resurrection/${fullRunId}/tasks.md`;
    for (const [key, content] of [
      [reqKey, "# Requirements\nPin synthetic packages to publication date 2024-08-19.\n"],
      [designKey, "# Design\nPython 3.11.9 container with pinned dependencies.\n"],
      [tasksKey, "# Tasks\n1. Install pinned packages.\n2. Execute critical notebook cells.\n"],
    ] as const) {
      const upload = await admin.storage
        .from("reports")
        .upload(key, Buffer.from(content, "utf8"), {
          contentType: "text/markdown",
          upsert: true,
        });
      expect(upload.error, `upload ${key}`).toBeNull();
      seeded.uploadedReportKeys.push(key);
    }

    const specInsert = await admin.from("resurrection_specs").insert({
      run_id: fullRunId,
      requirements_key: reqKey,
      design_key: designKey,
      tasks_key: tasksKey,
    });
    expect(specInsert.error).toBeNull();
    seeded.specRunIds.push(fullRunId);

    fullReportId = randomUUID();
    dataMissingWithClaimsReportId = randomUUID();
    dataMissingEmptyClaimsReportId = randomUUID();

    const fullReportJson = {
      schema_version: 1,
      run: {
        id: fullRunId,
        type: "code_pulse",
        outcome: "working",
        reason_code: "critical_cells_ok",
        requested_level: 2,
        achieved_level: 2,
        confidential: false,
        started_at: "2026-12-03T11:15:00Z",
        ended_at: "2026-12-03T11:30:00Z",
        revision: "1a2b3c4d",
        current_version: {
          commit: "9f8e7d6c5b4a",
          checked_at: "2026-12-03T11:28:00Z",
        },
      },
      paper: {
        id: fullPaperId,
        title: "Synthetic Full Section Verification Study",
        doi: fullDoi,
        arxiv_id: null,
        publication_date: "2024-08-19",
        publication_date_source: "journal",
      },
      summary: {
        overall_status: "working",
        public_label: "Reproducible",
        reason_code: "critical_cells_ok",
        requested_level: 2,
        achieved_level: 2,
        level_label: "Replicated on critical cells",
        changes_since_previous: "First report for this paper.",
        repairable_note: null,
        current_version: {
          commit: "9f8e7d6c5b4a",
          checked_at: "2026-12-03T11:28:00Z",
          note: "Current version of the code, shown for reference. It does not change the status of this report.",
        },
        publication_date: "2024-08-19",
        publication_date_source: "journal",
        revision: "1a2b3c4d",
        revision_reason: "Last commit on or before the publication date",
      },
      findings: [],
      environment: {
        verified: true,
        python_version: "3.11.9",
        install_path: "pinned_to_publication_date",
        packages: [
          { name: "numpy", version: "1.26.4" },
          { name: "pandas", version: "2.2.1" },
          { name: "scipy", version: "1.13.0" },
        ],
        packages_text: expectedPackagesText,
        note: null,
      },
      links: {
        checked: [
          {
            url: "https://example.invalid/dead-data.csv",
            state: "dead",
            kind: "data",
          },
          {
            url: "https://zenodo.org/records/99999999",
            state: "could_not_check",
            kind: "data",
            outage_service: "Zenodo",
            outage_time: "2026-12-03T10:15:00Z",
          },
          {
            url: "https://example.invalid/archived-weights.bin",
            state: "recovered",
            kind: "data",
            recovered_address:
              "https://web.archive.org/web/20240819/https://example.invalid/archived-weights.bin",
            recovery_source: "wayback",
          },
          {
            url: "https://github.com/example/synthetic-bench",
            state: "alive",
            kind: "code",
          },
        ],
        code_link_not_found: false,
      },
      result_comparison: {
        claims: [
          {
            claim: "Macro F1 score on synthetic benchmark",
            table_figure: "Table 1",
            verdict: "replicated",
            paper_value: "0.84",
            produced_value: "0.84",
            tolerance: 0.01,
            partial_factor: null,
            confidence_label: null,
            note: null,
          },
          {
            claim: "Training runtime speedup ratio",
            table_figure: "Table 2",
            verdict: "partial",
            paper_value: "4.0",
            produced_value: "6.4",
            tolerance: 0.1,
            partial_factor: 2,
            confidence_label: null,
            note: null,
          },
          {
            claim: "Baseline recall rate",
            table_figure: "Table 3",
            verdict: "not_replicated",
            paper_value: "0.91",
            produced_value: "0.62",
            tolerance: 0.02,
            partial_factor: null,
            confidence_label: null,
            note: null,
          },
          {
            claim: "Monotonic loss curve convergence",
            table_figure: "Figure 2",
            verdict: "replicated",
            paper_value: null,
            produced_value: null,
            tolerance: null,
            partial_factor: null,
            confidence_label: "low confidence",
            note: null,
          },
          {
            claim: "Pipeline reduces false alarms on noisy batches",
            table_figure: null,
            verdict: "replicated",
            paper_value: null,
            produced_value: null,
            tolerance: null,
            partial_factor: null,
            confidence_label: "LLM assessment, low confidence",
            note: "A human makes the final call.",
          },
          {
            claim: "Full corpus sweep throughput",
            table_figure: "Table 4",
            verdict: "not_checked",
            reason: "budget_exceeded",
            paper_value: "1200",
            produced_value: null,
            tolerance: null,
            partial_factor: null,
            confidence_label: null,
            note: "could not be checked: level 2 exceeded its time or download budget",
          },
        ],
      },
      diff: { first_report: true },
      badge: null,
      resurrection_spec_id: fullRunId,
    };

    const dataMissingWithClaimsJson = {
      schema_version: 1,
      run: {
        id: missingClaimsRunId,
        type: "code_pulse",
        outcome: "data_missing",
        reason_code: "data_unavailable",
        requested_level: 2,
        achieved_level: 0,
        confidential: false,
        started_at: "2026-12-03T08:50:00Z",
        ended_at: "2026-12-03T09:00:00Z",
        revision: "rev-missing-01",
        current_version: null,
      },
      paper: {
        id: missingClaimsPaperId,
        title: "Synthetic Unavailable Dataset Study",
        doi: missingClaimsDoi,
        arxiv_id: null,
        publication_date: "2024-03-11",
        publication_date_source: "preprint",
      },
      summary: {
        overall_status: "data_missing",
        public_label: "Code or data unavailable",
        reason_code: "data_unavailable",
        requested_level: 2,
        achieved_level: 0,
        level_label: "Links checked, code or data missing",
        changes_since_previous: "First report for this paper.",
        repairable_note: null,
        current_version: null,
        publication_date: "2024-03-11",
        publication_date_source: "preprint",
        revision: "rev-missing-01",
        revision_reason: "Snapshot taken from preprint archive",
      },
      findings: [
        {
          what_broke: "Lost data item: synthetic_corpus.parquet",
          why: "Original address: https://example.invalid/synthetic_corpus.parquet. Archives searched: Wayback Machine: not found.",
          evidence: null,
          before_snippet: null,
          after_snippet: null,
          fix_status: null,
          class: "plumbing",
          priority: "high",
          stage: "link_check",
          run_id: missingClaimsRunId,
          url: "https://example.invalid/synthetic_corpus.parquet",
          finding_key: "lost-corpus-1",
        },
      ],
      environment: {
        verified: false,
        note: "no verified environment",
        packages: [],
        packages_text: "",
      },
      links: {
        checked: [
          {
            url: "https://example.invalid/synthetic_corpus.parquet",
            state: "dead",
            kind: "data",
          },
          {
            url: "https://figshare.com/articles/dataset/synthetic-999",
            state: "could_not_check",
            kind: "data",
            outage_service: "Figshare",
            outage_time: "2026-12-03T08:55:00Z",
          },
        ],
        code_link_not_found: true,
        code_link_note: "code link not found",
      },
      result_comparison: {
        claims: [
          {
            claim: "Primary benchmark accuracy",
            table_figure: "Table 1",
            verdict: "data_missing",
            paper_value: "0.78",
            produced_value: null,
            tolerance: null,
            partial_factor: null,
            confidence_label: null,
            note: "Dataset file unavailable.",
          },
        ],
      },
      diff: { first_report: true },
      badge: null,
      resurrection_spec_id: null,
    };

    const dataMissingEmptyClaimsJson = {
      schema_version: 1,
      run: {
        id: missingEmptyRunId,
        type: "code_pulse",
        outcome: "data_missing",
        reason_code: "code_link_missing",
        requested_level: 1,
        achieved_level: 0,
        confidential: false,
        started_at: "2026-12-03T07:50:00Z",
        ended_at: "2026-12-03T08:00:00Z",
        revision: null,
        current_version: null,
      },
      paper: {
        id: missingEmptyPaperId,
        title: "Synthetic Empty Claims Missing Study",
        doi: missingEmptyDoi,
        arxiv_id: null,
        publication_date: "2024-02-05",
        publication_date_source: "preprint",
      },
      summary: {
        overall_status: "data_missing",
        public_label: "Code or data unavailable",
        reason_code: "code_link_missing",
        requested_level: 1,
        achieved_level: 0,
        level_label: "Static check only",
        changes_since_previous: "First report for this paper.",
        repairable_note: null,
        current_version: null,
        publication_date: "2024-02-05",
        publication_date_source: "preprint",
        revision: null,
        revision_reason: null,
      },
      findings: [],
      environment: null,
      links: {
        checked: [],
        code_link_not_found: true,
        code_link_note: "code link not found",
      },
      result_comparison: { claims: [] },
      diff: { first_report: true },
      badge: null,
      resurrection_spec_id: null,
    };

    const reportInserts = await admin.from("reports").insert(
      [
        {
          id: fullReportId,
          run_id: fullRunId,
          paper_id: fullPaperId,
          run_type: "code_pulse",
          schema_version: 1,
          report: fullReportJson,
          overall_status: "working",
          reason_code: "critical_cells_ok",
          public_label: "Reproducible",
          achieved_level: 2,
          confidential: false,
          checked_at: "2026-12-03T11:30:00Z",
          pdf_state: "pending",
          pdf_key: null,
        },
        {
          id: dataMissingWithClaimsReportId,
          run_id: missingClaimsRunId,
          paper_id: missingClaimsPaperId,
          run_type: "code_pulse",
          schema_version: 1,
          report: dataMissingWithClaimsJson,
          overall_status: "data_missing",
          reason_code: "data_unavailable",
          public_label: "Code or data unavailable",
          achieved_level: 0,
          confidential: false,
          checked_at: "2026-12-03T09:00:00Z",
          pdf_state: "pending",
          pdf_key: null,
        },
        {
          id: dataMissingEmptyClaimsReportId,
          run_id: missingEmptyRunId,
          paper_id: missingEmptyPaperId,
          run_type: "code_pulse",
          schema_version: 1,
          report: dataMissingEmptyClaimsJson,
          overall_status: "data_missing",
          reason_code: "code_link_missing",
          public_label: "Code or data unavailable",
          achieved_level: 0,
          confidential: false,
          checked_at: "2026-12-03T08:00:00Z",
          pdf_state: "pending",
          pdf_key: null,
        },
      ],
      { defaultToNull: false },
    );
    expect(reportInserts.error).toBeNull();
    seeded.reportIds.push(
      fullReportId,
      dataMissingWithClaimsReportId,
      dataMissingEmptyClaimsReportId,
    );
  });

  test.afterAll(async () => {
    const admin = adminClient();
    if (seeded.uploadedReportKeys.length > 0) {
      await admin.storage.from("reports").remove(seeded.uploadedReportKeys);
    }
    if (seeded.specRunIds.length > 0) {
      await admin.from("resurrection_specs").delete().in("run_id", seeded.specRunIds);
    }
    if (seeded.reportIds.length > 0) {
      await admin.from("reports").delete().in("id", seeded.reportIds);
    }
    if (seeded.runIds.length > 0) {
      await admin.from("runs").delete().in("id", seeded.runIds);
    }
    for (const link of seeded.targetPaperLinks) {
      await admin
        .from("target_papers")
        .delete()
        .eq("target_id", link.target_id)
        .eq("paper_id", link.paper_id);
    }
    if (seeded.paperIds.length > 0) {
      await admin.from("papers").delete().in("id", seeded.paperIds);
    }
  });

  test("renders claims, environment copy, separate link groups with outage, current version, date source, spec link and viewport bounds (R11.5-R11.7, R11.9, R11.11, R11.12, R19.4, R19.8)", async ({
    context,
    page,
  }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await signInBrowser(context, seedUserOf("owner"));

    const response = await page.goto(`/reports/${fullReportId}`, { waitUntil: "networkidle" });
    expect(response?.status()).toBe(200);

    // Separate Current version block renders without altering the paper's status label (R11.11).
    await expect(page.locator("main")).toContainText("Reproducible");
    const currentVersionSection = page.locator("section[aria-labelledby='current-version-title']");
    await expect(currentVersionSection).toBeVisible();
    await expect(currentVersionSection).toContainText("Current version");
    await expect(currentVersionSection).toContainText("9f8e7d6c5b4a");
    await expect(currentVersionSection).toContainText("does not change the status of this report");

    // Claim table verdicts, confidence labels, partial factor and budget_exceeded (R11.5).
    const claimsSection = page.locator("section[aria-labelledby='claims-title']");
    await expect(claimsSection).toBeVisible();
    await expect(claimsSection.locator("tbody tr")).toHaveCount(6);
    await expect(claimsSection).toContainText("Macro F1 score on synthetic benchmark (Table 1)");
    await expect(claimsSection).toContainText("replicated");
    await expect(claimsSection).toContainText("Training runtime speedup ratio (Table 2)");
    await expect(claimsSection).toContainText("partial");
    await expect(claimsSection).toContainText("partial factor 2x");
    await expect(claimsSection).toContainText("Baseline recall rate (Table 3)");
    await expect(claimsSection).toContainText("not replicated");
    await expect(claimsSection).toContainText("Monotonic loss curve convergence (Figure 2)");
    await expect(claimsSection).toContainText("low confidence");
    await expect(claimsSection).toContainText("Pipeline reduces false alarms on noisy batches");
    await expect(claimsSection).toContainText("LLM assessment, low confidence");
    await expect(claimsSection).toContainText("A human makes the final call.");
    await expect(claimsSection).toContainText("Full corpus sweep throughput (Table 4)");
    await expect(claimsSection).toContainText("could not be checked");
    await expect(claimsSection).toContainText("level 2 exceeded its time or download budget");

    // Links section keeps "Link dead" and "Could not be checked" in separate groups and names outages (R11.7).
    const linksSection = page.locator("section[aria-labelledby='links-title']");
    await expect(linksSection).toBeVisible();

    const deadHeading = linksSection.getByRole("heading", { level: 4, name: "Link dead" });
    const uncheckedHeading = linksSection.getByRole("heading", {
      level: 4,
      name: "Could not be checked",
    });
    await expect(deadHeading).toBeVisible();
    await expect(uncheckedHeading).toBeVisible();

    const deadGroup = deadHeading.locator("xpath=..");
    const uncheckedGroup = uncheckedHeading.locator("xpath=..");
    await expect(deadGroup).toContainText("https://example.invalid/dead-data.csv");
    await expect(deadGroup).not.toContainText("https://zenodo.org/records/99999999");
    await expect(uncheckedGroup).toContainText("https://zenodo.org/records/99999999");
    await expect(uncheckedGroup).not.toContainText("https://example.invalid/dead-data.csv");

    await expect(linksSection).toContainText("Recovered from an archive");
    await expect(linksSection).toContainText("Wayback Machine");
    await expect(linksSection).toContainText("Link works");
    await expect(linksSection).toContainText("https://github.com/example/synthetic-bench");
    await expect(linksSection).toContainText("Zenodo was not reachable at 2026-12-03T10:15:00Z");

    // Environment list + copy buttons produce the report's name==version text (R11.6).
    const envSection = page.locator("section[aria-labelledby='environment-title']");
    await expect(envSection).toBeVisible();
    await expect(envSection).toContainText("3.11.9");
    await expect(envSection).toContainText("Pinned to publication date");

    const copyPackagesBtn = page.getByRole("button", { name: "Copy packages" });
    await expect(copyPackagesBtn).toBeVisible();
    await copyPackagesBtn.click();
    const copiedPackages = (await page.evaluate(() => navigator.clipboard.readText())).replace(
      /\r\n/g,
      "\n",
    );
    expect(copiedPackages).toBe(expectedPackagesText);

    const copyEnvBtn = page.getByRole("button", { name: "Copy environment" });
    await expect(copyEnvBtn).toBeVisible();
    await copyEnvBtn.click();
    const copiedEnv = (await page.evaluate(() => navigator.clipboard.readText())).replace(
      /\r\n/g,
      "\n",
    );
    expect(copiedEnv).toContain(expectedPackagesText);

    // Publication date with "journal date" source and revision note (R11.12).
    const versionSection = page.locator("section[aria-labelledby='version-title']");
    await expect(versionSection).toBeVisible();
    await expect(versionSection).toContainText("2024-08-19, from journal date");
    await expect(versionSection).toContainText(
      "1a2b3c4d (Last commit on or before the publication date)",
    );

    // Primary actions stay inside viewport at 1440x900 and 768x1024; zero overflow at 320/390/1440 (R19.4, R19.8).
    for (const vp of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(vp);
      await page.evaluate(() => window.scrollTo(0, 0));
      await expectInsideViewport(
        page,
        page.getByRole("link", { name: "Report history" }),
        `Report history at ${vp.width}x${vp.height}`,
      );
      await expectInsideViewport(
        page,
        page.getByRole("button", { name: "PDF not available" }),
        `PDF button at ${vp.width}x${vp.height}`,
      );
      await expectInsideViewport(
        page,
        page.getByRole("button", { name: "Copy environment" }),
        `Copy environment button at ${vp.width}x${vp.height}`,
      );
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(overflow, `horizontal overflow at ${vp.width}x${vp.height}`).toBe(false);
    }

    for (const vp of [
      { width: 320, height: 640 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(overflow, `horizontal overflow at ${vp.width}x${vp.height}`).toBe(false);
    }

    // Resurrection spec link opens the three plain-text documents for the owner (R11.9).
    await page.setViewportSize({ width: 1440, height: 900 });
    const specLink = page.getByRole("link", { name: "Resurrection spec" });
    await expect(specLink).toHaveAttribute("href", `/reports/${fullReportId}/spec`);
    await specLink.click();
    await page.waitForURL(`**/reports/${fullReportId}/spec`);
    await expect(page.getByRole("heading", { level: 1, name: "Resurrection spec" })).toBeVisible();
    await expect(page.locator("main")).toContainText(
      "Pin synthetic packages to publication date 2024-08-19.",
    );
    await expect(page.locator("main")).toContainText(
      "Python 3.11.9 container with pinned dependencies.",
    );
    await expect(page.locator("main")).toContainText("2. Execute critical notebook cells.");
  });

  test("data_missing report shows no forbidden verdicts or labels, keeps Link dead and Could not be checked apart, and renders preprint date (R11.7, R11.8, R11.12)", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));

    // 1. data_missing report with claims, separate dead & could_not_check groups, outage, code_link_not_found.
    const res1 = await page.goto(`/reports/${dataMissingWithClaimsReportId}`, {
      waitUntil: "networkidle",
    });
    expect(res1?.status()).toBe(200);

    const mainText1 = await page.locator("main").innerText();
    expect(mainText1).toContain("Code or data unavailable");
    expect(mainText1).toContain("could not be checked");
    expect(mainText1).toContain("no verified environment");
    expect(mainText1).toContain("2024-03-11, from preprint date");
    expect(mainText1).toContain("rev-missing-01 (Snapshot taken from preprint archive)");
    expect(mainText1).toContain("code link not found");
    expect(mainText1).toContain("Figshare was not reachable at 2026-12-03T08:55:00Z");

    // Separate link groups on the data_missing report as well.
    const deadGroup = page
      .getByRole("heading", { level: 4, name: "Link dead" })
      .locator("xpath=..");
    const uncheckedGroup = page
      .getByRole("heading", { level: 4, name: "Could not be checked" })
      .locator("xpath=..");
    await expect(deadGroup).toContainText("https://example.invalid/synthetic_corpus.parquet");
    await expect(deadGroup).not.toContainText("https://figshare.com/articles/dataset/synthetic-999");
    await expect(uncheckedGroup).toContainText(
      "https://figshare.com/articles/dataset/synthetic-999",
    );
    await expect(uncheckedGroup).not.toContainText(
      "https://example.invalid/synthetic_corpus.parquet",
    );

    // Optional blocks absent from JSON must not be invented.
    await expect(page.getByRole("link", { name: "Resurrection spec" })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Current version" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Copy packages" })).toHaveCount(0);

    // Strict R11.8 check: zero forbidden labels or verdicts anywhere in <main>.
    expect(mainText1).not.toMatch(/\breplicated\b/i);
    expect(mainText1).not.toMatch(/\bpartial\b/i);
    for (const forbidden of FORBIDDEN_DATA_MISSING_LABELS) {
      expect(mainText1).not.toContain(forbidden);
    }

    // 2. data_missing report with empty claims array also hides the empty-state verdict legend (R11.8).
    const res2 = await page.goto(`/reports/${dataMissingEmptyClaimsReportId}`, {
      waitUntil: "networkidle",
    });
    expect(res2?.status()).toBe(200);

    const mainText2 = await page.locator("main").innerText();
    expect(mainText2).toContain("Code or data unavailable");
    expect(mainText2).toContain(
      "No claims were compared because the paper's code or data is unavailable.",
    );
    expect(mainText2).toContain("no verified environment");
    expect(mainText2).toContain("2024-02-05, from preprint date");
    expect(mainText2).toContain("code link not found");
    expect(mainText2).not.toMatch(/\breplicated\b/i);
    expect(mainText2).not.toMatch(/\bpartial\b/i);
    for (const forbidden of FORBIDDEN_DATA_MISSING_LABELS) {
      expect(mainText2).not.toContain(forbidden);
    }
  });
});
