import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { accessionNumber } from "../../lib/format";
import { adminClient, anonClient } from "./helpers";

const PUBLISHED_ON = "2024-06-15";
const CHECKED_AT_ISO = "2026-12-03T12:00:00Z";
const CHECKED_DATE = "2026-12-03";
const FAILED_AT_ISO = "2026-12-04T08:00:00Z";
const FAILED_DATE = "2026-12-04";

test.describe("Covers web-panel R14, R15: public paper page 404 handling", () => {
  test("returns a real HTTP 404 for malformed and unknown paper ids (R15.3)", async ({
    request,
    page,
  }) => {
    const malformed = await request.get("/p/not-a-valid-uuid");
    expect(malformed.status()).toBe(404);

    const unknownId = randomUUID();
    const unknown = await request.get(`/p/${unknownId}`);
    expect(unknown.status()).toBe(404);

    const navResponse = await page.goto(`/p/${unknownId}`);
    expect(navResponse?.status()).toBe(404);
    await expect(page.locator("main")).toContainText("This page is not on the board");
  });
});

test.describe("Covers web-panel R14, R15: public paper health page on stored data", () => {
  let publicPaperReady = false;
  let publicPaperId = "";
  let publicPaperDoi = "";
  let uncheckedPaperId = "";
  let uncheckedArxivId = "";
  let dataMissingPaperId = "";
  let confidentialPaperId = "";
  let removedPaperId = "";
  const createdRunIds: string[] = [];
  const createdReportIds: string[] = [];
  const createdBadgePaperIds: string[] = [];
  let hasRemovalsTable = false;

  test.beforeAll(async () => {
    const probeId = randomUUID();
    const anon = anonClient();
    const probe = await anon.rpc("public_paper", { p: probeId });
    if (probe.error?.code === "PGRST202") {
      const altProbe = await anon.rpc("public_paper", { p_paper_id: probeId });
      if (altProbe.error?.code === "PGRST202") {
        publicPaperReady = false;
        return;
      }
    }
    publicPaperReady = true;

    const admin = adminClient();
    publicPaperId = randomUUID();
    publicPaperDoi = `10.0000/public-page-${publicPaperId.slice(0, 8)}`;
    uncheckedPaperId = randomUUID();
    uncheckedArxivId = `2601.${String(Math.floor(10000 + Math.random() * 89999))}`;
    dataMissingPaperId = randomUUID();
    confidentialPaperId = randomUUID();
    removedPaperId = randomUUID();

    const papersInsert = await admin.from("papers").insert([
      {
        id: publicPaperId,
        doi: publicPaperDoi,
        title: "Synthetic Public Paper for Health Page Verification",
        publication_date: PUBLISHED_ON,
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
      {
        id: uncheckedPaperId,
        arxiv_id: uncheckedArxivId,
        title: "Synthetic Unchecked Preprint for Public Page",
        publication_date: PUBLISHED_ON,
        publication_date_precision: "day",
        publication_date_source: "preprint",
        confidential: false,
      },
      {
        id: dataMissingPaperId,
        doi: `10.0000/public-missing-${dataMissingPaperId.slice(0, 8)}`,
        title: "Synthetic Data Missing Paper for Public Page",
        publication_date: PUBLISHED_ON,
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
      {
        id: confidentialPaperId,
        doi: `10.0000/public-conf-${confidentialPaperId.slice(0, 8)}`,
        title: "Synthetic Confidential Submission Never Shown Publicly",
        confidential: true,
      },
      {
        id: removedPaperId,
        doi: `10.0000/public-removed-${removedPaperId.slice(0, 8)}`,
        title: "Synthetic Author-Removed Paper",
        confidential: false,
      },
    ]);
    if (papersInsert.error) {
      throw new Error(`Seeding public-page papers failed: ${papersInsert.error.message}`);
    }

    const artifactsInsert = await admin.from("artifacts").insert([
      {
        paper_id: publicPaperId,
        kind: "code",
        source: "github",
        url: "https://github.com/acme-lab/synthetic-public-repo",
        normalized_url: "https://github.com/acme-lab/synthetic-public-repo",
        discovery_step: "test_seed",
      },
      {
        paper_id: publicPaperId,
        kind: "notebook",
        source: "github",
        url: "https://github.com/acme-lab/synthetic-public-repo/blob/main/analysis.ipynb",
        normalized_url: "https://github.com/acme-lab/synthetic-public-repo/blob/main/analysis.ipynb",
        repo_path: "analysis.ipynb",
        discovery_step: "test_seed",
      },
    ]);
    if (artifactsInsert.error) {
      throw new Error(`Seeding public-page artifacts failed: ${artifactsInsert.error.message}`);
    }

    const reportedRunId = randomUUID();
    const failedRunId = randomUUID();
    const missingRunId = randomUUID();
    createdRunIds.push(reportedRunId, failedRunId, missingRunId);

    const runsInsert = await admin.from("runs").insert([
      {
        id: reportedRunId,
        paper_id: publicPaperId,
        job_id: randomUUID(),
        run_type: "code_pulse",
        requested_level: 2,
        achieved_level: 2,
        stage: "reported",
        confidential: false,
        outcome: "repaired",
        reason_code: "dependency_repaired",
        closed_reason: "reported",
        closed_at: CHECKED_AT_ISO,
      },
      {
        id: failedRunId,
        paper_id: publicPaperId,
        job_id: randomUUID(),
        run_type: "code_pulse",
        requested_level: 1,
        stage: "running",
        confidential: false,
        outcome: null,
        closed_reason: "check_failed",
        failed_at: FAILED_AT_ISO,
        closed_at: FAILED_AT_ISO,
      },
      {
        id: missingRunId,
        paper_id: dataMissingPaperId,
        job_id: randomUUID(),
        run_type: "code_pulse",
        requested_level: 1,
        achieved_level: 0,
        stage: "reported",
        confidential: false,
        outcome: "data_missing",
        reason_code: "data_unavailable",
        closed_reason: "reported",
        closed_at: CHECKED_AT_ISO,
      },
    ]);
    if (runsInsert.error) {
      throw new Error(`Seeding public-page runs failed: ${runsInsert.error.message}`);
    }

    const publicReportId = randomUUID();
    const missingReportId = randomUUID();
    createdReportIds.push(publicReportId, missingReportId);

    const reportsInsert = await admin.from("reports").insert([
      {
        id: publicReportId,
        run_id: reportedRunId,
        paper_id: publicPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        overall_status: "repairable",
        reason_code: "dependency_repaired",
        public_label: "Reproducible with a tested fix",
        achieved_level: 2,
        confidential: false,
        checked_at: CHECKED_AT_ISO,
        report: {
          schema_version: 1,
          summary: {
            overall_status: "repairable",
            reason_code: "dependency_repaired",
            public_label: "Reproducible with a tested fix",
            achieved_level: 2,
            achieved_level_label: "Replicated on critical cells",
            publication_date: PUBLISHED_ON,
            publication_date_source: "journal",
            revision_note: "Pinned to last commit on or before 2024-06-15.",
            current_version: {
              status: "Code runs",
              summary: "Default branch executed at level 1.",
              checked_at: CHECKED_AT_ISO,
              ref: "main",
            },
          },
          findings: [],
          result_comparison: {
            claims: [
              {
                id: "c1",
                claim: "Synthetic primary metric matches table entry",
                table_figure: "Table 1",
                kind: "quantitative",
                verdict: "replicated",
              },
              {
                id: "c2",
                claim: "Synthetic qualitative trend description",
                kind: "qualitative",
                verdict: "partial",
              },
            ],
          },
          links: {
            dead: [
              {
                label: "Supplementary archive",
                url: "https://example.test/gone.csv",
                note: "Returned HTTP 404.",
              },
            ],
            could_not_check: [
              {
                label: "Portal mirror",
                url: "https://mirror.example.test/data.zip",
                note: "Archive service timed out.",
              },
            ],
            recovered: [],
            alive: [
              {
                label: "Primary repository",
                url: "https://github.com/acme-lab/synthetic-public-repo",
                note: "Reachable.",
              },
            ],
            outages: [{ service: "Zenodo", at: CHECKED_AT_ISO }],
          },
          environment: {
            python_version: "3.11",
            install_path: "repaired",
            packages: ["numpy==1.26.4", "pandas==2.1.4"],
          },
        },
      },
      {
        id: missingReportId,
        run_id: missingRunId,
        paper_id: dataMissingPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        overall_status: "data_missing",
        reason_code: "data_unavailable",
        public_label: "Code or data unavailable",
        achieved_level: 0,
        confidential: false,
        checked_at: CHECKED_AT_ISO,
        report: {
          schema_version: 1,
          summary: {
            overall_status: "data_missing",
            reason_code: "data_unavailable",
            public_label: "Code or data unavailable",
            achieved_level: 0,
            achieved_level_label: "missing: dataset.csv",
            publication_date: PUBLISHED_ON,
            publication_date_source: "journal",
          },
          findings: [],
          result_comparison: { claims: [] },
          links: { dead: [], could_not_check: [], recovered: [], alive: [], outages: [] },
          environment: { verified: false, status: "no verified environment" },
        },
      },
    ]);
    if (reportsInsert.error) {
      throw new Error(`Seeding public-page reports failed: ${reportsInsert.error.message}`);
    }

    const badgesInsert = await admin.from("badges").insert([
      {
        paper_id: publicPaperId,
        report_id: publicReportId,
        badge_text: "Necromancer: Reproducible with a tested fix",
        level_label: "Replicated on critical cells",
        checked_at: CHECKED_AT_ISO,
        issuer: "Notebook Necromancer, Ilynt Labs",
        criteria_path: "/badge/criteria",
      },
      {
        paper_id: dataMissingPaperId,
        report_id: missingReportId,
        badge_text: "Necromancer: Code or data unavailable",
        level_label: "missing: dataset.csv",
        checked_at: CHECKED_AT_ISO,
        issuer: "Notebook Necromancer, Ilynt Labs",
        criteria_path: "/badge/criteria",
      },
    ]);
    if (badgesInsert.error) {
      throw new Error(`Seeding public-page badges failed: ${badgesInsert.error.message}`);
    }
    createdBadgePaperIds.push(publicPaperId, dataMissingPaperId);

    const removalInsert = await admin.from("removal_requests").insert({
      paper_id: removedPaperId,
      contact_email: "author@public-page-e2e.example.test",
      ip_hash: `public-page-e2e-${removedPaperId}`,
      status: "accepted_author",
    });
    if (!removalInsert.error) {
      hasRemovalsTable = true;
    }
  });

  test.afterAll(async () => {
    if (!publicPaperReady) return;
    const admin = adminClient();
    const paperIds = [
      publicPaperId,
      uncheckedPaperId,
      dataMissingPaperId,
      confidentialPaperId,
      removedPaperId,
    ].filter(Boolean);

    if (createdBadgePaperIds.length > 0) {
      await admin.from("badges").delete().in("paper_id", createdBadgePaperIds);
    }
    if (createdReportIds.length > 0) {
      await admin.from("reports").delete().in("id", createdReportIds);
    }
    if (createdRunIds.length > 0) {
      await admin.from("runs").delete().in("id", createdRunIds);
    }
    if (hasRemovalsTable && removedPaperId) {
      await admin.from("removal_requests").delete().eq("paper_id", removedPaperId);
    }
    if (paperIds.length > 0) {
      await admin.from("artifacts").delete().in("paper_id", paperIds);
      await admin.from("papers").delete().in("id", paperIds);
    }
  });

  test("renders stored fields, accession number, pulse history, current version, date source, failed-check note, badge Markdown snippet and removal button (R14.2, R15.1, R15.4, R15.5)", async ({
    page,
  }) => {
    test.skip(!publicPaperReady, "public_paper RPC migration (t08) is not applied yet");

    const response = await page.goto(`/p/${publicPaperId}`);
    expect(response?.status()).toBe(200);

    const h1 = page.locator("h1");
    await expect(h1).toHaveCount(1);
    await expect(h1).toHaveText("Synthetic Public Paper for Health Page Verification");

    const main = page.locator("main");
    await expect(main).toContainText(publicPaperDoi);
    await expect(main).toContainText(accessionNumber(PUBLISHED_ON, publicPaperDoi));
    await expect(main).toContainText("Reproducible with a tested fix");
    await expect(main).toContainText("dependency_repaired");
    await expect(main).toContainText(CHECKED_DATE);
    await expect(main).toContainText("journal date");
    await expect(main).toContainText(`Last check failed on ${FAILED_DATE}`);

    // No IllustrativeNote once wired to stored data.
    await expect(main).not.toContainText("Illustrative:");
    await expect(main).not.toContainText("Synthetic sample");

    // Current version block shown separately (R15.4).
    const currentVersionSection = page.locator('section[aria-labelledby="current-version-result-title"]');
    await expect(currentVersionSection).toBeVisible();
    await expect(currentVersionSection).toContainText("Current version");
    await expect(currentVersionSection).toContainText("Code runs");

    // Link states kept in separate groups and claim verdict summary shown (R15.1).
    await expect(main).toContainText("Link dead");
    await expect(main).toContainText("Could not be checked");
    await expect(main).toContainText("Zenodo");
    await expect(main).toContainText("Verdict summary: 1 replicated, 1 partial.");

    // Badge Markdown snippet embeds /badge/<id> and links to /p/<id> (R14.2).
    const snippetBlock = page.locator("pre code").filter({ hasText: `/badge/${publicPaperId}` });
    await expect(snippetBlock).toBeVisible();
    await expect(snippetBlock).toContainText(`/p/${publicPaperId}`);
    await expect(page.getByRole("button", { name: "Copy badge Markdown" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Request removal" })).toBeVisible();
  });

  test("renders an unchecked public paper with arXiv ID, preprint date and Not checked yet (R14.5, R15.1)", async ({
    page,
  }) => {
    test.skip(!publicPaperReady, "public_paper RPC migration (t08) is not applied yet");

    const response = await page.goto(`/p/${uncheckedPaperId}`);
    expect(response?.status()).toBe(200);

    const main = page.locator("main");
    await expect(main).toContainText(uncheckedArxivId);
    await expect(main).toContainText("preprint date");
    await expect(main).toContainText("Not checked yet");
    await expect(page.locator("pre code")).toContainText(`/badge/${uncheckedPaperId}`);
    await expect(page.getByRole("button", { name: "Request removal" })).toBeVisible();
  });

  test("renders a data_missing paper with neutral wording and no forbidden labels (R11.8, R15.2)", async ({
    page,
  }) => {
    test.skip(!publicPaperReady, "public_paper RPC migration (t08) is not applied yet");

    const response = await page.goto(`/p/${dataMissingPaperId}`);
    expect(response?.status()).toBe(200);

    const main = page.locator("main");
    await expect(main).toContainText("Code or data unavailable");
    await expect(main).not.toContainText("Reproducible with a tested fix");
    await expect(main).not.toContainText("Replicated on critical cells");
    await expect(main).not.toContainText("Fully replicated");
    const text = (await main.textContent()) ?? "";
    expect(text).not.toMatch(/\bReproducible\b/);
    expect(text.toLowerCase()).not.toMatch(/\bwrong\b/);
  });

  test("returns real HTTP 404 for confidential and removed papers (R10.4, R15.3)", async ({
    request,
  }) => {
    test.skip(!publicPaperReady, "public_paper RPC migration (t08) is not applied yet");

    const confidential = await request.get(`/p/${confidentialPaperId}`);
    expect(confidential.status()).toBe(404);

    if (hasRemovalsTable) {
      const removed = await request.get(`/p/${removedPaperId}`);
      expect(removed.status()).toBe(404);
    }
  });
});
