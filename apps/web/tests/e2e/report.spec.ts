// Covers web-panel R11: report page header (pulse line, verbatim label, reason code, achieved
// level label, failed-check note), finding cards (what broke, why, evidence, diff, fix status,
// class, priority, "tried in sandbox, works", "needs the author's attention"), data_missing guard
// and RLS 404 boundaries.
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, signInBrowser } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

type SeededIds = {
  paperIds: string[];
  runIds: string[];
  reportIds: string[];
  targetPaperLinks: { target_id: string; paper_id: string }[];
};

const FORBIDDEN_DATA_MISSING_LABELS = [
  "Replicated on critical cells",
  "Fully replicated",
  "Reproducible with a tested fix",
  "Reproducible",
] as const;

function buildSyntheticReportJson(params: {
  runId: string;
  paperId: string;
  paperTitle: string;
  doi: string;
  outcome: "working" | "repaired" | "unrepairable" | "data_missing";
  overallStatus: "working" | "repairable" | "unrepairable" | "data_missing";
  publicLabel: string | null;
  reasonCode: string | null;
  achievedLevel: 0 | 1 | 2 | 3;
  levelLabel: string;
  confidential: boolean;
  checkedAt: string;
  findings: Record<string, unknown>[];
  changesSincePrevious?: string;
  repairableNote?: string | null;
}): Record<string, unknown> {
  return {
    schema_version: 1,
    run: {
      id: params.runId,
      type: "code_pulse",
      outcome: params.outcome,
      reason_code: params.reasonCode,
      requested_level: 1,
      achieved_level: params.achievedLevel,
      confidential: params.confidential,
      started_at: params.checkedAt,
      ended_at: params.checkedAt,
      revision: "synthetic-rev-001",
      current_version: null,
    },
    paper: {
      id: params.paperId,
      title: params.paperTitle,
      doi: params.doi,
      arxiv_id: null,
      publication_date: "2024-06-15",
      publication_date_source: "journal",
    },
    summary: {
      overall_status: params.overallStatus,
      public_label: params.publicLabel,
      reason_code: params.reasonCode,
      requested_level: 1,
      achieved_level: params.achievedLevel,
      level_label: params.levelLabel,
      changes_since_previous: params.changesSincePrevious ?? "First report for this paper.",
      repairable_note: params.repairableNote ?? null,
      current_version: null,
      publication_date: "2024-06-15",
      publication_date_source: "journal",
      revision: "synthetic-rev-001",
      revision_reason: null,
    },
    findings: params.findings,
    links: { checked: [], code_link_not_found: false },
    environment: null,
    result_comparison: { claims: [] },
    diff: { first_report: true },
    badge: null,
    resurrection_spec_id: null,
  };
}

test.describe("Covers web-panel R11: report header, finding cards and access boundaries", () => {
  const seeded: SeededIds = {
    paperIds: [],
    runIds: [],
    reportIds: [],
    targetPaperLinks: [],
  };

  let repairedPaperId = "";
  let repairedReportId = "";
  let scientificReportId = "";
  let dataMissingReportId = "";
  let confidentialReportId = "";

  test.beforeAll(async () => {
    const admin = adminClient();

    // 1. Repaired paper with an earlier unrepairable run and a newer repaired run (2 pulse points)
    repairedPaperId = randomUUID();
    const repairedDoi = `10.0000/report-repaired-${repairedPaperId.slice(0, 8)}`;
    const repairedTitle = "Synthetic Notebook Repair Benchmark";

    const scientificPaperId = randomUUID();
    const scientificDoi = `10.0000/report-scientific-${scientificPaperId.slice(0, 8)}`;
    const scientificTitle = "Synthetic Scientific Cell Analysis";

    const missingPaperId = randomUUID();
    const missingDoi = `10.0000/report-missing-${missingPaperId.slice(0, 8)}`;
    const missingTitle = "Synthetic Missing Archive Study";

    const confidentialPaperId = randomUUID();
    const confidentialDoi = `10.0000/report-conf-${confidentialPaperId.slice(0, 8)}`;
    const confidentialTitle = "Synthetic Confidential Submission Study";

    const paperInserts = await admin.from("papers").insert([
      {
        id: repairedPaperId,
        doi: repairedDoi,
        title: repairedTitle,
        publication_date: "2024-06-15",
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
      {
        id: scientificPaperId,
        doi: scientificDoi,
        title: scientificTitle,
        publication_date: "2024-05-10",
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
      {
        id: missingPaperId,
        doi: missingDoi,
        title: missingTitle,
        publication_date: "2024-04-01",
        publication_date_precision: "day",
        publication_date_source: "preprint",
        confidential: false,
      },
      {
        id: confidentialPaperId,
        doi: confidentialDoi,
        title: confidentialTitle,
        publication_date: "2024-07-01",
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: true,
      },
    ]);
    if (paperInserts.error) throw new Error(`Seed papers failed: ${paperInserts.error.message}`);
    seeded.paperIds.push(repairedPaperId, scientificPaperId, missingPaperId, confidentialPaperId);

    const links = [
      { target_id: SEED_PANEL.ownerPaperTargetId, paper_id: repairedPaperId },
      { target_id: SEED_PANEL.ownerPaperTargetId, paper_id: scientificPaperId },
      { target_id: SEED_PANEL.ownerPaperTargetId, paper_id: missingPaperId },
      { target_id: SEED_PANEL.submissionTargetId, paper_id: confidentialPaperId },
    ];
    const linkInserts = await admin.from("target_papers").insert(links);
    if (linkInserts.error) {
      throw new Error(`Seed target_papers failed: ${linkInserts.error.message}`);
    }
    seeded.targetPaperLinks.push(...links);

    const earlierRunId = randomUUID();
    const repairedRunId = randomUUID();
    const scientificRunId = randomUUID();
    const missingRunId = randomUUID();
    const confidentialRunId = randomUUID();

    const runInserts = await admin.from("runs").insert([
      {
        id: earlierRunId,
        paper_id: repairedPaperId,
        job_id: randomUUID(),
        target_id: SEED_PANEL.ownerPaperTargetId,
        run_type: "code_pulse",
        requested_level: 1,
        achieved_level: 0,
        stage: "reported",
        confidential: false,
        outcome: "unrepairable",
        reason_code: "environment_not_installable",
        closed_reason: "reported",
        closed_at: "2026-11-20T10:00:00Z",
      },
      {
        id: repairedRunId,
        paper_id: repairedPaperId,
        job_id: randomUUID(),
        target_id: SEED_PANEL.ownerPaperTargetId,
        run_type: "code_pulse",
        requested_level: 1,
        achieved_level: 1,
        stage: "reported",
        confidential: false,
        outcome: "repaired",
        reason_code: "fix_tested",
        closed_reason: "reported",
        closed_at: "2026-12-01T10:00:00Z",
      },
      {
        id: scientificRunId,
        paper_id: scientificPaperId,
        job_id: randomUUID(),
        target_id: SEED_PANEL.ownerPaperTargetId,
        run_type: "code_pulse",
        requested_level: 1,
        achieved_level: 0,
        stage: "reported",
        confidential: false,
        outcome: "unrepairable",
        reason_code: "scientific_change_needed",
        closed_reason: "reported",
        closed_at: "2026-12-01T11:00:00Z",
      },
      {
        id: missingRunId,
        paper_id: missingPaperId,
        job_id: randomUUID(),
        target_id: SEED_PANEL.ownerPaperTargetId,
        run_type: "code_pulse",
        requested_level: 1,
        achieved_level: 0,
        stage: "reported",
        confidential: false,
        outcome: "data_missing",
        reason_code: "data_unavailable",
        closed_reason: "reported",
        closed_at: "2026-12-01T12:00:00Z",
      },
      {
        id: confidentialRunId,
        paper_id: confidentialPaperId,
        job_id: randomUUID(),
        target_id: SEED_PANEL.submissionTargetId,
        journal_space_id: SEED_PANEL.journalSpaceId,
        run_type: "code_pulse",
        requested_level: 1,
        achieved_level: 1,
        stage: "reported",
        confidential: true,
        outcome: "repaired",
        reason_code: "fix_tested",
        closed_reason: "reported",
        closed_at: "2026-12-01T13:00:00Z",
      },
    ]);
    if (runInserts.error) throw new Error(`Seed runs failed: ${runInserts.error.message}`);
    seeded.runIds.push(earlierRunId, repairedRunId, scientificRunId, missingRunId, confidentialRunId);

    const earlierReportId = randomUUID();
    repairedReportId = randomUUID();
    scientificReportId = randomUUID();
    dataMissingReportId = randomUUID();
    confidentialReportId = randomUUID();

    // Intentionally insert low-priority card before medium-priority card in the JSON array to
    // verify high -> medium -> low ordering on the rendered page.
    const repairedReportJson = buildSyntheticReportJson({
      runId: repairedRunId,
      paperId: repairedPaperId,
      paperTitle: repairedTitle,
      doi: repairedDoi,
      outcome: "repaired",
      overallStatus: "repairable",
      publicLabel: "Reproducible with a tested fix",
      reasonCode: "fix_tested",
      achievedLevel: 1,
      levelLabel: "Code runs",
      confidential: false,
      checkedAt: "2026-12-01T10:00:00Z",
      changesSincePrevious: "Status changed from unrepairable to repairable.",
      repairableNote:
        "A fix was tested in the sandbox and works. It has not been applied to the original code; the authors decide whether to adopt it.",
      findings: [
        {
          what_broke: "Optional plotting dependency pin failed in sandbox",
          why: "A secondary helper script requested an unpinned plotting extra.",
          evidence: {
            excerpt: "ModuleNotFoundError: No module named 'synthetic_plot_extra'",
            log_location: `logs/${repairedRunId}/repairing.log`,
          },
          before_snippet: "synthetic_plot_extra",
          after_snippet: "synthetic_plot_extra==0.1.0",
          fix_status: "failed_in_sandbox",
          class: "plumbing",
          priority: "low",
          stage: "repairing",
          run_id: repairedRunId,
          notebook_path: "notebooks/plot_helper.ipynb",
          finding_key: "low-failed-fix",
        },
        {
          what_broke: "Unpinned dependency broke notebook import",
          why: "The notebook imported a renamed helper after a newer release changed its API.",
          evidence: {
            excerpt: "ImportError: cannot import name 'old_loader' from 'synthetic_pkg'",
            log_location: `logs/${repairedRunId}/running.log`,
          },
          before_snippet: "synthetic_pkg\nnumpy==1.26.4",
          after_snippet: "synthetic_pkg==1.2.0\nnumpy==1.26.4",
          fix_status: "works_in_sandbox",
          class: "plumbing",
          priority: "medium",
          stage: "repairing",
          run_id: repairedRunId,
          notebook_path: "notebooks/main.ipynb",
          finding_key: "medium-working-fix",
        },
      ],
    });

    const earlierReportJson = buildSyntheticReportJson({
      runId: earlierRunId,
      paperId: repairedPaperId,
      paperTitle: repairedTitle,
      doi: repairedDoi,
      outcome: "unrepairable",
      overallStatus: "unrepairable",
      publicLabel: "Not automatically repairable",
      reasonCode: "environment_not_installable",
      achievedLevel: 0,
      levelLabel: "Ready to run",
      confidential: false,
      checkedAt: "2026-11-20T10:00:00Z",
      findings: [],
    });

    const scientificReportJson = buildSyntheticReportJson({
      runId: scientificRunId,
      paperId: scientificPaperId,
      paperTitle: scientificTitle,
      doi: scientificDoi,
      outcome: "unrepairable",
      overallStatus: "unrepairable",
      publicLabel: "Not automatically repairable",
      reasonCode: "scientific_change_needed",
      achievedLevel: 0,
      levelLabel: "Ready to run",
      confidential: false,
      checkedAt: "2026-12-01T11:00:00Z",
      findings: [
        {
          what_broke: "Model equation cell raises shape mismatch",
          why: "Resolving the mismatch requires changing the scientific formula in cell-04.",
          evidence: {
            excerpt: "ValueError: operands could not be broadcast together",
            log_location: `logs/${scientificRunId}/running.log`,
          },
          before_snippet: "score = matrix @ weights",
          after_snippet: null,
          fix_status: null,
          class: "scientific",
          priority: "high",
          stage: "reported",
          run_id: scientificRunId,
          cell_id: "cell-04",
          notebook_path: "analysis/model.ipynb",
          finding_key: "high-scientific",
        },
      ],
    });

    const missingReportJson = buildSyntheticReportJson({
      runId: missingRunId,
      paperId: missingPaperId,
      paperTitle: missingTitle,
      doi: missingDoi,
      outcome: "data_missing",
      overallStatus: "data_missing",
      publicLabel: "Code or data unavailable",
      reasonCode: "data_unavailable",
      achievedLevel: 0,
      levelLabel: "missing: dataset.csv",
      confidential: false,
      checkedAt: "2026-12-01T12:00:00Z",
      findings: [
        {
          what_broke: "Lost data item: dataset.csv",
          why: "Original address: https://example.test/dataset.csv. Archives searched: wayback: not found.",
          evidence: null,
          before_snippet: null,
          after_snippet: null,
          fix_status: null,
          class: "plumbing",
          priority: "high",
          stage: "link_check",
          run_id: missingRunId,
          url: "https://example.test/dataset.csv",
          finding_key: "high-lost-data",
        },
      ],
    });

    const confidentialReportJson = buildSyntheticReportJson({
      runId: confidentialRunId,
      paperId: confidentialPaperId,
      paperTitle: confidentialTitle,
      doi: confidentialDoi,
      outcome: "repaired",
      overallStatus: "repairable",
      publicLabel: null,
      reasonCode: "fix_tested",
      achievedLevel: 1,
      levelLabel: "Code runs",
      confidential: true,
      checkedAt: "2026-12-01T13:00:00Z",
      findings: [
        {
          what_broke: "Submission notebook missed pinned dependency",
          why: "Pinning the dependency resolved the sandbox error.",
          evidence: {
            excerpt: "ModuleNotFoundError: No module named 'synthetic_sub_pkg'",
            log_location: `logs/${confidentialRunId}/running.log`,
          },
          before_snippet: "synthetic_sub_pkg",
          after_snippet: "synthetic_sub_pkg==2.0.0",
          fix_status: "works_in_sandbox",
          class: "plumbing",
          priority: "medium",
          stage: "repairing",
          run_id: confidentialRunId,
          notebook_path: "submission/check.ipynb",
          finding_key: "conf-fix",
        },
      ],
    });

    const reportInserts = await admin.from("reports").insert([
      {
        id: earlierReportId,
        run_id: earlierRunId,
        paper_id: repairedPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        report: earlierReportJson,
        overall_status: "unrepairable",
        reason_code: "environment_not_installable",
        public_label: "Not automatically repairable",
        achieved_level: 0,
        confidential: false,
        checked_at: "2026-11-20T10:00:00Z",
        pdf_state: "pending",
      },
      {
        id: repairedReportId,
        run_id: repairedRunId,
        paper_id: repairedPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        report: repairedReportJson,
        overall_status: "repairable",
        reason_code: "fix_tested",
        public_label: "Reproducible with a tested fix",
        achieved_level: 1,
        confidential: false,
        checked_at: "2026-12-01T10:00:00Z",
        pdf_state: "pending",
      },
      {
        id: scientificReportId,
        run_id: scientificRunId,
        paper_id: scientificPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        report: scientificReportJson,
        overall_status: "unrepairable",
        reason_code: "scientific_change_needed",
        public_label: "Not automatically repairable",
        achieved_level: 0,
        confidential: false,
        checked_at: "2026-12-01T11:00:00Z",
        pdf_state: "pending",
      },
      {
        id: dataMissingReportId,
        run_id: missingRunId,
        paper_id: missingPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        report: missingReportJson,
        overall_status: "data_missing",
        reason_code: "data_unavailable",
        public_label: "Code or data unavailable",
        achieved_level: 0,
        confidential: false,
        checked_at: "2026-12-01T12:00:00Z",
        pdf_state: "pending",
      },
      {
        id: confidentialReportId,
        run_id: confidentialRunId,
        paper_id: confidentialPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        report: confidentialReportJson,
        overall_status: "repairable",
        reason_code: "fix_tested",
        public_label: null,
        achieved_level: 1,
        confidential: true,
        checked_at: "2026-12-01T13:00:00Z",
        pdf_state: "pending",
      },
    ]);
    if (reportInserts.error) {
      throw new Error(`Seed reports failed: ${reportInserts.error.message}`);
    }
    seeded.reportIds.push(
      earlierReportId,
      repairedReportId,
      scientificReportId,
      dataMissingReportId,
      confidentialReportId,
    );
  });

  test.afterAll(async () => {
    const admin = adminClient();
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

  test("renders header with pulse line, verbatim label, reason code, level label and ordered findings (R11.1, R11.2, R11.3)", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));

    const response = await page.goto(`/reports/${repairedReportId}`, { waitUntil: "networkidle" });
    expect(response?.status()).toBe(200);

    await expect(
      page.getByRole("heading", { level: 1, name: "Synthetic Notebook Repair Benchmark" }),
    ).toBeVisible();

    const pulseSvg = page.locator("main svg[role='img']").first();
    await expect(pulseSvg).toBeVisible();
    await expect(pulseSvg).toHaveAttribute("aria-label", /Last 2 checks/i);

    await expect(page.locator("main")).toContainText("Reproducible with a tested fix");
    await expect(page.locator("main")).toContainText("fix_tested");
    await expect(page.locator("main")).toContainText("Code runs");
    await expect(page.getByRole("button", { name: "PDF not available" })).toBeDisabled();
    await expect(page.getByRole("link", { name: "Report history" })).toHaveAttribute(
      "href",
      `/papers/${repairedPaperId}/reports`,
    );

    const articles = page.locator("main article");
    await expect(articles).toHaveCount(2);

    // Medium-priority working fix sorts ahead of low-priority failed fix.
    const firstCard = articles.nth(0);
    await expect(firstCard).toContainText("Unpinned dependency broke notebook import");
    await expect(firstCard).toContainText(
      "The notebook imported a renamed helper after a newer release changed its API.",
    );
    await expect(firstCard).toContainText(
      "ImportError: cannot import name 'old_loader' from 'synthetic_pkg'",
    );
    await expect(firstCard).toContainText("notebooks/main.ipynb");
    await expect(firstCard).toContainText("Plumbing");
    await expect(firstCard).toContainText("Priority: medium.");
    await expect(firstCard).toContainText("synthetic_pkg==1.2.0");
    await expect(firstCard).toContainText("tried in sandbox, works");

    const secondCard = articles.nth(1);
    await expect(secondCard).toContainText("Optional plotting dependency pin failed in sandbox");
    await expect(secondCard).toContainText("Priority: low.");
    await expect(secondCard).toContainText("tried in sandbox, failed");
    await expect(secondCard).not.toContainText("tried in sandbox, works");

    for (const width of [1440, 320]) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(overflow, `horizontal overflow at ${width}px`).toBe(false);
    }
  });

  test("scientific finding shows 'needs the author's attention' with cell metadata and no after snippet (R11.2, R11.4)", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));

    const response = await page.goto(`/reports/${scientificReportId}`, {
      waitUntil: "networkidle",
    });
    expect(response?.status()).toBe(200);

    await expect(page.locator("main")).toContainText("Not automatically repairable");
    await expect(page.locator("main")).toContainText("scientific_change_needed");
    await expect(page.locator("main")).toContainText("Ready to run");

    const card = page.locator("main article").first();
    await expect(card).toContainText("Model equation cell raises shape mismatch");
    await expect(card).toContainText("Scientific");
    await expect(card).toContainText("Priority: high.");
    await expect(card).toContainText("needs the author's attention");
    await expect(card).toContainText("cell-04");
    await expect(card).toContainText("analysis/model.ipynb");
    await expect(card).not.toContainText("Tested fix");
    await expect(card).not.toContainText("tried in sandbox, works");
  });

  test("newer check_failed run shows 'Last check failed on <date>' beside unchanged label (R11.10)", async ({
    context,
    page,
  }) => {
    const admin = adminClient();
    const failedRunId = randomUUID();
    const insertFailed = await admin.from("runs").insert({
      id: failedRunId,
      paper_id: repairedPaperId,
      job_id: randomUUID(),
      target_id: SEED_PANEL.ownerPaperTargetId,
      run_type: "code_pulse",
      requested_level: 1,
      stage: "running",
      confidential: false,
      closed_reason: "check_failed",
      failed_at: "2026-12-03T12:00:00Z",
      failed_stage: "running",
      closed_at: "2026-12-03T12:00:00Z",
    });
    expect(insertFailed.error).toBeNull();

    try {
      await signInBrowser(context, seedUserOf("owner"));
      const response = await page.goto(`/reports/${repairedReportId}`, {
        waitUntil: "networkidle",
      });
      expect(response?.status()).toBe(200);

      await expect(page.locator("main")).toContainText("Reproducible with a tested fix");
      await expect(page.locator("main")).toContainText("Last check failed on 2026-12-03");
    } finally {
      await admin.from("runs").delete().eq("id", failedRunId);
    }
  });

  test("data_missing report shows no forbidden label (R11.8)", async ({ context, page }) => {
    await signInBrowser(context, seedUserOf("owner"));

    const response = await page.goto(`/reports/${dataMissingReportId}`, {
      waitUntil: "networkidle",
    });
    expect(response?.status()).toBe(200);

    const mainText = await page.locator("main").innerText();
    expect(mainText).toContain("Code or data unavailable");
    expect(mainText).toContain("data_unavailable");
    expect(mainText).toContain("missing: dataset.csv");
    expect(mainText).toContain("Lost data item: dataset.csv");

    for (const forbidden of FORBIDDEN_DATA_MISSING_LABELS) {
      expect(mainText).not.toContain(forbidden);
    }
  });

  test("confidential report is visible only to its space editor; others and unknown ids get 404 (R4.4, R16.2)", async ({
    browser,
  }) => {
    // Space editor sees the confidential report without a public label.
    const editorContext = await browser.newContext();
    try {
      await signInBrowser(editorContext, seedUserOf("editor"));
      const editorPage = await editorContext.newPage();
      const res = await editorPage.goto(`/reports/${confidentialReportId}`, {
        waitUntil: "networkidle",
      });
      expect(res?.status()).toBe(200);
      await expect(editorPage.locator("main")).toContainText(
        "Synthetic Confidential Submission Study",
      );
      await expect(editorPage.locator("main")).toContainText("Confidential");
      await expect(editorPage.locator("main")).toContainText("fix_tested");
      await expect(editorPage.locator("main")).toContainText("tried in sandbox, works");
    } finally {
      await editorContext.close();
    }

    // Foreign signed-in user gets 404.
    const otherContext = await browser.newContext();
    try {
      await signInBrowser(otherContext, seedUserOf("other"));
      const otherPage = await otherContext.newPage();
      const forbiddenRes = await otherPage.goto(`/reports/${confidentialReportId}`);
      expect(forbiddenRes?.status()).toBe(404);

      const unknownRes = await otherPage.goto(
        "/reports/00000000-0000-4000-8000-000000009999",
      );
      expect(unknownRes?.status()).toBe(404);

      const malformedRes = await otherPage.goto("/reports/not-a-valid-uuid");
      expect(malformedRes?.status()).toBe(404);
    } finally {
      await otherContext.close();
    }

    // Signed-out caller gets 404.
    const anonContext = await browser.newContext();
    try {
      const anonPage = await anonContext.newPage();
      const anonRes = await anonPage.goto(`/reports/${confidentialReportId}`);
      expect(anonRes?.status()).toBe(404);
    } finally {
      await anonContext.close();
    }
  });
});
