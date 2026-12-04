import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, signInBrowser } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

const SYNTHETIC_PDF_BYTES = Buffer.from(
  "%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
  "utf8",
);

test.describe("Covers web-panel R11, R12: report history, PDF route and resurrection spec", () => {
  test("lists reports newest first, enforces PDF access/prefix checks and renders spec as plain text", async ({
    browser,
    page,
  }) => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const editor = seedUserOf("editor");

    const paperId = randomUUID();
    const olderRunId = randomUUID();
    const newerRunId = randomUUID();
    const badKeyRunId = randomUUID();
    const olderJobId = randomUUID();
    const newerJobId = randomUUID();
    const badKeyJobId = randomUUID();
    const olderReportId = randomUUID();
    const newerReportId = randomUUID();
    const badKeyReportId = randomUUID();

    const pdfKey = `reports/${newerRunId}/report.pdf`;
    const reqKey = `resurrection/${newerRunId}/requirements.md`;
    const designKey = `resurrection/${newerRunId}/design.md`;
    const tasksKey = `resurrection/${newerRunId}/tasks.md`;

    const uploadedKeys: string[] = [];

    try {
      // Confidential paper linked only to editor's journal space submission target so `other`
      // cannot see it through RLS while `editor` can.
      const paperInsert = await admin.from("papers").insert({
        id: paperId,
        doi: `10.0000/history-e2e-${paperId.slice(0, 8)}`,
        title: "Synthetic History Specimen Paper",
        confidential: true,
      });
      expect(paperInsert.error).toBeNull();

      const linkInsert = await admin.from("target_papers").insert({
        target_id: SEED_PANEL.submissionTargetId,
        paper_id: paperId,
      });
      expect(linkInsert.error).toBeNull();

      const runsInsert = await admin.from("runs").insert([
        {
          id: olderRunId,
          paper_id: paperId,
          job_id: olderJobId,
          target_id: SEED_PANEL.submissionTargetId,
          journal_space_id: SEED_PANEL.journalSpaceId,
          run_type: "link_pulse",
          stage: "reported",
          confidential: true,
          outcome: "working",
          closed_reason: "reported",
        },
        {
          id: newerRunId,
          paper_id: paperId,
          job_id: newerJobId,
          target_id: SEED_PANEL.submissionTargetId,
          journal_space_id: SEED_PANEL.journalSpaceId,
          run_type: "code_pulse",
          stage: "reported",
          confidential: true,
          outcome: "repaired",
          closed_reason: "reported",
        },
        {
          id: badKeyRunId,
          paper_id: paperId,
          job_id: badKeyJobId,
          target_id: SEED_PANEL.submissionTargetId,
          journal_space_id: SEED_PANEL.journalSpaceId,
          run_type: "full_replication",
          stage: "reported",
          confidential: true,
          outcome: "working",
          closed_reason: "reported",
        },
      ]);
      expect(runsInsert.error).toBeNull();

      for (const [key, body, contentType] of [
        [pdfKey, SYNTHETIC_PDF_BYTES, "application/pdf"],
        [reqKey, Buffer.from("# Requirements\n<script>window.__xss=1</script>\nClaim A: replicated\n"), "text/markdown"],
        [designKey, Buffer.from("# Design\nPython 3.12, pinned_to_publication_date\n"), "text/markdown"],
        [tasksKey, Buffer.from("# Tasks\n1. Update import path — works_in_sandbox\n"), "text/markdown"],
      ] as const) {
        const up = await admin.storage
          .from("reports")
          .upload(key, body, { contentType, upsert: true });
        expect(up.error, `upload ${key}`).toBeNull();
        uploadedKeys.push(key);
      }

      const reportsInsert = await admin.from("reports").insert([
        {
          id: olderReportId,
          run_id: olderRunId,
          paper_id: paperId,
          run_type: "link_pulse",
          schema_version: 1,
          report: {
            schema_version: 1,
            summary: { changes_since_previous: "First report" },
            diff: { first_report: true },
          },
          overall_status: null,
          public_label: null,
          confidential: true,
          checked_at: "2026-12-01T10:00:00Z",
          pdf_state: "pending",
          pdf_key: null,
        },
        {
          id: newerReportId,
          run_id: newerRunId,
          paper_id: paperId,
          run_type: "code_pulse",
          schema_version: 1,
          report: {
            schema_version: 1,
            summary: { changes_since_previous: "1 finding resolved; status improved" },
            resurrection_spec_id: newerRunId,
          },
          overall_status: "repairable",
          public_label: null,
          confidential: true,
          checked_at: "2026-12-04T10:00:00Z",
          pdf_state: "done",
          pdf_key: pdfKey,
        },
        {
          id: badKeyReportId,
          run_id: badKeyRunId,
          paper_id: paperId,
          run_type: "full_replication",
          schema_version: 1,
          report: {
            schema_version: 1,
            summary: { changes_since_previous: "No changes since the previous report" },
          },
          overall_status: "working",
          public_label: null,
          confidential: true,
          checked_at: "2026-12-02T10:00:00Z",
          pdf_state: "done",
          pdf_key: `reports/${newerRunId}/report.pdf`,
        },
      ]);
      expect(reportsInsert.error).toBeNull();

      const specInsert = await admin.from("resurrection_specs").insert({
        run_id: newerRunId,
        requirements_key: reqKey,
        design_key: designKey,
        tasks_key: tasksKey,
      });
      expect(specInsert.error).toBeNull();

      // Sign in as the space editor who owns/edits the confidential submission.
      await signInBrowser(page.context(), editor);
      await page.goto(`/papers/${paperId}/reports`);

      await expect(page.getByRole("heading", { level: 1, name: "Report history" })).toBeVisible();
      await expect(page.getByText("Synthetic History Specimen Paper")).toBeVisible();

      // Rows must appear newest first: 2026-12-04, 2026-12-02, 2026-12-01 (R12.1).
      const rows = page.locator("tbody tr");
      await expect(rows).toHaveCount(3);
      await expect(rows.nth(0)).toContainText("2026-12-04");
      await expect(rows.nth(0)).toContainText("Code pulse");
      await expect(rows.nth(0)).toContainText("1 finding resolved; status improved");
      await expect(rows.nth(0).getByRole("link", { name: "Download PDF" })).toBeVisible();

      await expect(rows.nth(1)).toContainText("2026-12-02");
      await expect(rows.nth(1)).toContainText("Full replication");

      await expect(rows.nth(2)).toContainText("2026-12-01");
      await expect(rows.nth(2)).toContainText("Link pulse");
      await expect(rows.nth(2)).toContainText("First report");
      await expect(rows.nth(2).getByRole("button", { name: "PDF not available" })).toBeDisabled();

      // Authorized PDF request redirects to a signed URL serving the stored PDF (R12.2).
      const pdfResponse = await page.request.get(`/reports/${newerReportId}/pdf`, {
        maxRedirects: 0,
      });
      expect(pdfResponse.status()).toBe(302);
      const location = pdfResponse.headers()["location"];
      expect(location).toBeTruthy();
      expect(location).toContain("/storage/v1/object/sign/reports/");
      const fetchedPdf = await page.request.get(location!);
      expect(fetchedPdf.status()).toBe(200);
      expect((await fetchedPdf.body()).toString("utf8")).toContain("%PDF-1.4");

      // A report whose pdf_key points at another run's prefix is never signed.
      const badKeyResponse = await page.request.get(`/reports/${badKeyReportId}/pdf`, {
        maxRedirects: 0,
      });
      expect(badKeyResponse.status()).toBe(404);

      // Resurrection spec renders all three documents as plain text without running HTML (R11.9).
      await page.goto(`/reports/${newerReportId}/spec`);
      await expect(
        page.getByRole("heading", { level: 1, name: "Resurrection spec" }),
      ).toBeVisible();
      await expect(page.getByText("<script>window.__xss=1</script>")).toBeVisible();
      await expect(page.getByText("Python 3.12, pinned_to_publication_date")).toBeVisible();
      await expect(page.getByText("Update import path — works_in_sandbox")).toBeVisible();
      const xssRan = await page.evaluate(
        () => Boolean((window as unknown as { __xss?: unknown }).__xss),
      );
      expect(xssRan).toBe(false);

      // Another user (not an editor of the space) gets 403 on PDF and 404 on pages (R12.3).
      const otherContext = await browser.newContext();
      try {
        await signInBrowser(otherContext, other);
        const forbiddenPdf = await otherContext.request.get(`/reports/${newerReportId}/pdf`, {
          maxRedirects: 0,
        });
        expect(forbiddenPdf.status()).toBe(403);

        const forbiddenSpec = await otherContext.request.get(`/reports/${newerReportId}/spec`);
        expect(forbiddenSpec.status()).toBe(404);

        const forbiddenHistory = await otherContext.request.get(`/papers/${paperId}/reports`);
        expect(forbiddenHistory.status()).toBe(404);
      } finally {
        await otherContext.close();
      }

      // Signed-out caller also receives 403 on PDF (R12.3).
      const anonContext = await browser.newContext();
      try {
        const anonPdf = await anonContext.request.get(`/reports/${newerReportId}/pdf`, {
          maxRedirects: 0,
        });
        expect(anonPdf.status()).toBe(403);
      } finally {
        await anonContext.close();
      }

      // Sanity: unused owner binding check avoided while keeping owner available for future cases.
      expect(owner.id).not.toBe(editor.id);
    } finally {
      if (uploadedKeys.length > 0) {
        await admin.storage.from("reports").remove(uploadedKeys);
      }
      await admin.from("resurrection_specs").delete().eq("run_id", newerRunId);
      await admin
        .from("reports")
        .delete()
        .in("id", [olderReportId, newerReportId, badKeyReportId]);
      await admin.from("runs").delete().in("id", [olderRunId, newerRunId, badKeyRunId]);
      await admin.from("target_papers").delete().eq("paper_id", paperId);
      await admin.from("papers").delete().eq("id", paperId);
    }
  });
});

test.describe("Covers web-panel R12, R15: anonymous and cross-user PDF download boundaries", () => {
  test("allows anon PDF download for public reports while keeping confidential, removed and private reports 403", async ({
    browser,
  }) => {
    const admin = adminClient();
    const other = seedUserOf("other");

    const publicPaperId = randomUUID();
    const removedPaperId = randomUUID();
    const privatePaperId = randomUUID();

    const publicRunId = randomUUID();
    const publicPendingRunId = randomUUID();
    const publicBadKeyRunId = randomUUID();
    const removedRunId = randomUUID();
    const privateConfRunId = randomUUID();
    const privateNonConfRunId = randomUUID();

    const publicReportId = randomUUID();
    const publicPendingReportId = randomUUID();
    const publicBadKeyReportId = randomUUID();
    const removedReportId = randomUUID();
    const privateConfReportId = randomUUID();
    const privateNonConfReportId = randomUUID();

    const publicPdfKey = `reports/${publicRunId}/report.pdf`;
    const removedPdfKey = `reports/${removedRunId}/report.pdf`;
    const privateConfPdfKey = `reports/${privateConfRunId}/report.pdf`;
    const privateNonConfPdfKey = `reports/${privateNonConfRunId}/report.pdf`;

    const uploadedKeys: string[] = [];
    let hasRemovalsTable = false;

    try {
      const papersInsert = await admin.from("papers").insert([
        {
          id: publicPaperId,
          doi: `10.0000/pdf-public-${publicPaperId.slice(0, 8)}`,
          title: "Synthetic Public Paper for Anon PDF Download",
          publication_date: "2024-06-15",
          publication_date_precision: "day",
          publication_date_source: "journal",
          confidential: false,
        },
        {
          id: removedPaperId,
          doi: `10.0000/pdf-removed-${removedPaperId.slice(0, 8)}`,
          title: "Synthetic Removed Paper for PDF 403 Check",
          confidential: false,
        },
        {
          id: privatePaperId,
          doi: `10.0000/pdf-private-${privatePaperId.slice(0, 8)}`,
          title: "Synthetic Private Paper for PDF 403 Check",
          confidential: true,
        },
      ]);
      expect(papersInsert.error).toBeNull();

      const runsInsert = await admin.from("runs").insert([
        {
          id: publicRunId,
          paper_id: publicPaperId,
          job_id: randomUUID(),
          run_type: "code_pulse",
          stage: "reported",
          confidential: false,
          outcome: "working",
          closed_reason: "reported",
        },
        {
          id: publicPendingRunId,
          paper_id: publicPaperId,
          job_id: randomUUID(),
          run_type: "link_pulse",
          stage: "reported",
          confidential: false,
          outcome: "working",
          closed_reason: "reported",
        },
        {
          id: publicBadKeyRunId,
          paper_id: publicPaperId,
          job_id: randomUUID(),
          run_type: "link_pulse",
          stage: "reported",
          confidential: false,
          outcome: "working",
          closed_reason: "reported",
        },
        {
          id: removedRunId,
          paper_id: removedPaperId,
          job_id: randomUUID(),
          run_type: "code_pulse",
          stage: "reported",
          confidential: false,
          outcome: "working",
          closed_reason: "reported",
        },
        {
          id: privateConfRunId,
          paper_id: privatePaperId,
          job_id: randomUUID(),
          run_type: "code_pulse",
          stage: "reported",
          confidential: true,
          outcome: "working",
          closed_reason: "reported",
        },
        {
          id: privateNonConfRunId,
          paper_id: privatePaperId,
          job_id: randomUUID(),
          run_type: "link_pulse",
          stage: "reported",
          confidential: false,
          outcome: "working",
          closed_reason: "reported",
        },
      ]);
      expect(runsInsert.error).toBeNull();

      for (const key of [publicPdfKey, removedPdfKey, privateConfPdfKey, privateNonConfPdfKey]) {
        const up = await admin.storage
          .from("reports")
          .upload(key, SYNTHETIC_PDF_BYTES, { contentType: "application/pdf", upsert: true });
        expect(up.error, `upload ${key}`).toBeNull();
        uploadedKeys.push(key);
      }

      const reportsInsert = await admin.from("reports").insert([
        {
          id: publicReportId,
          run_id: publicRunId,
          paper_id: publicPaperId,
          run_type: "code_pulse",
          schema_version: 1,
          report: {
            schema_version: 1,
            summary: { overall_status: "working", public_label: "Reproducible" },
          },
          overall_status: "working",
          public_label: "Reproducible",
          confidential: false,
          checked_at: "2026-12-04T11:00:00Z",
          pdf_state: "done",
          pdf_key: publicPdfKey,
        },
        {
          id: publicPendingReportId,
          run_id: publicPendingRunId,
          paper_id: publicPaperId,
          run_type: "link_pulse",
          schema_version: 1,
          report: { schema_version: 1, summary: {} },
          overall_status: null,
          public_label: null,
          confidential: false,
          checked_at: "2026-12-03T11:00:00Z",
          pdf_state: "pending",
          pdf_key: null,
        },
        {
          id: publicBadKeyReportId,
          run_id: publicBadKeyRunId,
          paper_id: publicPaperId,
          run_type: "link_pulse",
          schema_version: 1,
          report: { schema_version: 1, summary: {} },
          overall_status: null,
          public_label: null,
          confidential: false,
          checked_at: "2026-12-02T11:00:00Z",
          pdf_state: "done",
          pdf_key: publicPdfKey,
        },
        {
          id: removedReportId,
          run_id: removedRunId,
          paper_id: removedPaperId,
          run_type: "code_pulse",
          schema_version: 1,
          report: {
            schema_version: 1,
            summary: { overall_status: "working", public_label: "Reproducible" },
          },
          overall_status: "working",
          public_label: "Reproducible",
          confidential: false,
          checked_at: "2026-12-04T11:00:00Z",
          pdf_state: "done",
          pdf_key: removedPdfKey,
        },
        {
          id: privateConfReportId,
          run_id: privateConfRunId,
          paper_id: privatePaperId,
          run_type: "code_pulse",
          schema_version: 1,
          report: { schema_version: 1, summary: { overall_status: "working" } },
          overall_status: "working",
          public_label: null,
          confidential: true,
          checked_at: "2026-12-04T11:00:00Z",
          pdf_state: "done",
          pdf_key: privateConfPdfKey,
        },
        {
          id: privateNonConfReportId,
          run_id: privateNonConfRunId,
          paper_id: privatePaperId,
          run_type: "link_pulse",
          schema_version: 1,
          report: { schema_version: 1, summary: {} },
          overall_status: null,
          public_label: null,
          confidential: false,
          checked_at: "2026-12-04T11:00:00Z",
          pdf_state: "done",
          pdf_key: privateNonConfPdfKey,
        },
      ]);
      expect(reportsInsert.error).toBeNull();

      const removalInsert = await admin.from("removal_requests").insert({
        paper_id: removedPaperId,
        contact_email: "author@pdf-e2e.example.test",
        ip_hash: `pdf-e2e-${removedPaperId}`,
        status: "accepted_author",
      });
      if (!removalInsert.error) {
        hasRemovalsTable = true;
      }

      // 1. Anonymous visitor on public paper page sees Download PDF link and receives 302 -> 200 PDF bytes.
      const anonContext = await browser.newContext();
      try {
        const anonPage = await anonContext.newPage();
        const pageRes = await anonPage.goto(`/p/${publicPaperId}`);
        expect(pageRes?.status()).toBe(200);
        const downloadLink = anonPage.getByRole("link", { name: "Download PDF" });
        await expect(downloadLink).toBeVisible();
        await expect(downloadLink).toHaveAttribute("href", `/reports/${publicReportId}/pdf`);

        const publicPdfRes = await anonContext.request.get(`/reports/${publicReportId}/pdf`, {
          maxRedirects: 0,
        });
        expect(publicPdfRes.status()).toBe(302);
        expect(publicPdfRes.headers()["cache-control"]).toContain("no-store");
        const location = publicPdfRes.headers()["location"];
        expect(location).toBeTruthy();
        expect(location).toContain("/storage/v1/object/sign/reports/");
        const fetchedPdf = await anonContext.request.get(location!);
        expect(fetchedPdf.status()).toBe(200);
        expect((await fetchedPdf.body()).toString("utf8")).toContain("%PDF-1.4");

        // Public reports without a finished PDF or with a mismatched run prefix return 404.
        const pendingRes = await anonContext.request.get(`/reports/${publicPendingReportId}/pdf`, {
          maxRedirects: 0,
        });
        expect(pendingRes.status()).toBe(404);

        const badKeyRes = await anonContext.request.get(`/reports/${publicBadKeyReportId}/pdf`, {
          maxRedirects: 0,
        });
        expect(badKeyRes.status()).toBe(404);

        // Confidential report, private paper report and removed-paper report all return 403 to anon.
        const anonPrivateConf = await anonContext.request.get(
          `/reports/${privateConfReportId}/pdf`,
          { maxRedirects: 0 },
        );
        expect(anonPrivateConf.status()).toBe(403);
        expect(anonPrivateConf.headers()["cache-control"]).toContain("no-store");

        const anonPrivateNonConf = await anonContext.request.get(
          `/reports/${privateNonConfReportId}/pdf`,
          { maxRedirects: 0 },
        );
        expect(anonPrivateNonConf.status()).toBe(403);

        if (hasRemovalsTable) {
          const anonRemoved = await anonContext.request.get(`/reports/${removedReportId}/pdf`, {
            maxRedirects: 0,
          });
          expect(anonRemoved.status()).toBe(403);
          expect(anonRemoved.headers()["cache-control"]).toContain("no-store");
        }
      } finally {
        await anonContext.close();
      }

      // 2. Unrelated authenticated user still gets 403 on confidential, private and removed reports.
      const otherContext = await browser.newContext();
      try {
        await signInBrowser(otherContext, other);

        const otherPrivateConf = await otherContext.request.get(
          `/reports/${privateConfReportId}/pdf`,
          { maxRedirects: 0 },
        );
        expect(otherPrivateConf.status()).toBe(403);

        const otherPrivateNonConf = await otherContext.request.get(
          `/reports/${privateNonConfReportId}/pdf`,
          { maxRedirects: 0 },
        );
        expect(otherPrivateNonConf.status()).toBe(403);

        if (hasRemovalsTable) {
          const otherRemoved = await otherContext.request.get(`/reports/${removedReportId}/pdf`, {
            maxRedirects: 0,
          });
          expect(otherRemoved.status()).toBe(403);
        }
      } finally {
        await otherContext.close();
      }
    } finally {
      if (uploadedKeys.length > 0) {
        await admin.storage.from("reports").remove(uploadedKeys);
      }
      if (hasRemovalsTable) {
        await admin.from("removal_requests").delete().eq("paper_id", removedPaperId);
      }
      await admin
        .from("reports")
        .delete()
        .in("id", [
          publicReportId,
          publicPendingReportId,
          publicBadKeyReportId,
          removedReportId,
          privateConfReportId,
          privateNonConfReportId,
        ]);
      await admin
        .from("runs")
        .delete()
        .in("id", [
          publicRunId,
          publicPendingRunId,
          publicBadKeyRunId,
          removedRunId,
          privateConfRunId,
          privateNonConfRunId,
        ]);
      await admin
        .from("papers")
        .delete()
        .in("id", [publicPaperId, removedPaperId, privatePaperId]);
    }
  });
});
