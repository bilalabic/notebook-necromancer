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
