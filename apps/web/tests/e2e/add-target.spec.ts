// Covers web-panel R1, R6: add paper (DOI, arXiv ID, every notebook URL form) and person
// (ORCID iD, GitHub profile URL) targets, inline errors, "Already monitored", intake slip
// staying empty before resolution, and /targets listing resolve_target job state + papers.
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, signInBrowser } from "./helpers";
import { seedUserOf } from "./seed";

test.describe("Covers web-panel R1, R6: add paper and person targets", () => {
  test("paper and person tabs create targets and resolve_target jobs, reject invalid and duplicate inputs, and list state on /targets", async ({
    browser,
  }) => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const context = await browser.newContext();
    await signInBrowser(context, owner);
    const page = await context.newPage();

    const suffix = randomUUID().slice(0, 8);
    const createdTargetIds: string[] = [];
    const createdPaperIds: string[] = [];

    const paperInputs: {
      label: string;
      input: string;
      expectedIdentifier: string;
      expectedNotebookUrl: string | null;
    }[] = [
      {
        label: "DOI",
        input: `https://doi.org/10.0000/e2e-paper-${suffix}`,
        expectedIdentifier: `10.0000/e2e-paper-${suffix}`,
        expectedNotebookUrl: null,
      },
      {
        label: "arXiv ID",
        input: `arXiv:2401.9${suffix.replace(/[^0-9]/g, "1").slice(0, 4).padEnd(4, "7")}`,
        expectedIdentifier: `2401.9${suffix.replace(/[^0-9]/g, "1").slice(0, 4).padEnd(4, "7")}`,
        expectedNotebookUrl: null,
      },
      {
        label: "GitHub blob notebook",
        input: `https://github.com/synth-lab-${suffix}/repo/blob/main/analysis.ipynb`,
        expectedIdentifier: `https://github.com/synth-lab-${suffix}/repo/blob/main/analysis.ipynb`,
        expectedNotebookUrl: `https://github.com/synth-lab-${suffix}/repo/blob/main/analysis.ipynb`,
      },
      {
        label: "GitHub raw notebook",
        input: `https://raw.githubusercontent.com/synth-lab-${suffix}/repo/main/raw.ipynb`,
        expectedIdentifier: `https://raw.githubusercontent.com/synth-lab-${suffix}/repo/main/raw.ipynb`,
        expectedNotebookUrl: `https://raw.githubusercontent.com/synth-lab-${suffix}/repo/main/raw.ipynb`,
      },
      {
        label: "nbviewer notebook",
        input: `https://nbviewer.org/github/synth-lab-${suffix}/repo/blob/main/view.ipynb`,
        expectedIdentifier: `https://nbviewer.org/github/synth-lab-${suffix}/repo/blob/main/view.ipynb`,
        expectedNotebookUrl: `https://nbviewer.org/github/synth-lab-${suffix}/repo/blob/main/view.ipynb`,
      },
      {
        label: "Colab GitHub notebook",
        input: `https://colab.research.google.com/github/synth-lab-${suffix}/repo/blob/main/colab.ipynb`,
        expectedIdentifier: `https://colab.research.google.com/github/synth-lab-${suffix}/repo/blob/main/colab.ipynb`,
        expectedNotebookUrl: `https://colab.research.google.com/github/synth-lab-${suffix}/repo/blob/main/colab.ipynb`,
      },
      {
        label: "Colab Drive notebook",
        input: `https://colab.research.google.com/drive/1SynthDrive${suffix}`,
        expectedIdentifier: `https://colab.research.google.com/drive/1SynthDrive${suffix}`,
        expectedNotebookUrl: `https://colab.research.google.com/drive/1SynthDrive${suffix}`,
      },
      {
        label: "Kaggle notebook",
        input: `https://www.kaggle.com/code/synthuser/nb-${suffix}`,
        expectedIdentifier: `https://www.kaggle.com/code/synthuser/nb-${suffix}`,
        expectedNotebookUrl: `https://www.kaggle.com/code/synthuser/nb-${suffix}`,
      },
    ];

    const personInputs: {
      label: string;
      input: string;
      expectedIdentifier: string;
    }[] = [
      {
        label: "ORCID iD",
        input: "0000-0002-1825-0097",
        expectedIdentifier: "0000-0002-1825-0097",
      },
      {
        label: "GitHub profile URL",
        input: `https://github.com/synth-person-${suffix}`,
        expectedIdentifier: `https://github.com/synth-person-${suffix}`,
      },
    ];

    try {
      await page.goto("/targets/new");

      // R6.1: all four tabs exist.
      for (const tabName of ["Paper", "Person", "Institution", "Sub-unit"]) {
        await expect(page.getByRole("tab", { name: tabName, exact: true })).toBeVisible();
      }

      // Intake slip shows no resolved value before the job writes one.
      const input = page.getByLabel("DOI, arXiv ID or notebook link");
      await input.fill(paperInputs[0].input);
      await expect(
        page.getByText("Assigned once the engine resolves the identifier", { exact: true }),
      ).toBeVisible();
      await expect(page.getByText("Empty until resolved").first()).toBeVisible();

      // R6.5: invalid paper input shows inline error and creates no target.
      await input.fill("not-a-valid-identifier");
      await page.getByRole("button", { name: "Add target" }).click();
      await expect(
        page.getByText("Enter a DOI, an arXiv ID or a link to a notebook on GitHub, Kaggle or Colab."),
      ).toBeVisible();
      const invalidCheck = await admin
        .from("targets")
        .select("id")
        .eq("owner_id", owner.id)
        .eq("identifier", "not-a-valid-identifier");
      expect(invalidCheck.error).toBeNull();
      expect(invalidCheck.data).toEqual([]);

      // R6.2 & R6.3: submit DOI, arXiv ID and every notebook URL form.
      for (const item of paperInputs) {
        await page.goto("/targets/new");
        await page.getByLabel("DOI, arXiv ID or notebook link").fill(item.input);
        await page.getByRole("button", { name: "Add target" }).click();
        await expect(page.getByText("Queued", { exact: true })).toBeVisible();

        const row = await admin
          .from("targets")
          .select("id, type, identifier, notebook_url, link_frequency, code_frequency, active")
          .eq("owner_id", owner.id)
          .eq("type", "paper")
          .eq("identifier", item.expectedIdentifier)
          .single();
        expect(row.error, item.label).toBeNull();
        if (!row.data) throw new Error(`Missing target row for ${item.label}`);
        createdTargetIds.push(String(row.data.id));
        expect(row.data.notebook_url).toBe(item.expectedNotebookUrl);
        expect(row.data.link_frequency).toBe("weekly");
        expect(row.data.code_frequency).toBe("monthly");
        expect(row.data.active).toBe(true);

        const jobs = await admin
          .from("jobs")
          .select("id, kind, status, request_source, confidential")
          .eq("target_id", row.data.id)
          .eq("kind", "resolve_target");
        expect(jobs.error, item.label).toBeNull();
        expect(jobs.data).toHaveLength(1);
        expect(jobs.data?.[0].status).toBe("queued");
        expect(jobs.data?.[0].request_source).toBe("panel");
        expect(jobs.data?.[0].confidential).toBe(false);
      }

      // R6.6: duplicate target shows "Already monitored" and creates no second row.
      await page.goto("/targets/new");
      await page.getByLabel("DOI, arXiv ID or notebook link").fill(paperInputs[0].input);
      await page.getByRole("button", { name: "Add target" }).click();
      await expect(page.getByText("Already monitored", { exact: true })).toBeVisible();
      const dupRows = await admin
        .from("targets")
        .select("id")
        .eq("owner_id", owner.id)
        .eq("type", "paper")
        .eq("identifier", paperInputs[0].expectedIdentifier);
      expect(dupRows.error).toBeNull();
      expect(dupRows.data).toHaveLength(1);

      // R6.4 & R6.5: Person tab rejects invalid ORCID checksum and accepts ORCID + GitHub profile.
      await page.goto("/targets/new");
      await page.getByRole("tab", { name: "Person", exact: true }).click();
      await page.getByLabel("ORCID iD, GitHub profile or name").fill("0000-0002-1825-0098");
      await page.getByRole("button", { name: "Add target" }).click();
      await expect(page.getByText(/Problem:.*last character does not match/)).toBeVisible();

      for (const item of personInputs) {
        await page.goto("/targets/new");
        await page.getByRole("tab", { name: "Person", exact: true }).click();
        await page.getByLabel("ORCID iD, GitHub profile or name").fill(item.input);
        await page.getByRole("button", { name: "Add target" }).click();
        await expect(page.getByText("Queued", { exact: true })).toBeVisible();

        const row = await admin
          .from("targets")
          .select("id, type, identifier, active")
          .eq("owner_id", owner.id)
          .eq("type", "person")
          .eq("identifier", item.expectedIdentifier)
          .single();
        expect(row.error, item.label).toBeNull();
        if (!row.data) throw new Error(`Missing person target for ${item.label}`);
        createdTargetIds.push(String(row.data.id));
        expect(row.data.active).toBe(true);

        const jobs = await admin
          .from("jobs")
          .select("id, kind, status")
          .eq("target_id", row.data.id)
          .eq("kind", "resolve_target");
        expect(jobs.error, item.label).toBeNull();
        expect(jobs.data).toHaveLength(1);
        expect(jobs.data?.[0].status).toBe("queued");
      }

      // R6.7: /targets lists created targets with their resolve_target job state and linked papers.
      const trackedTargetId = createdTargetIds[0];
      await page.goto("/targets");
      await expect(page.getByRole("heading", { level: 1, name: "Your targets" })).toBeVisible();
      await expect(page.getByText(paperInputs[0].expectedIdentifier)).toBeVisible();
      await expect(page.getByText("Queued").first()).toBeVisible();

      // Simulate the resolver writing a paper and finishing resolve_target.
      const resolvedPaperId = randomUUID();
      const paperTitle = `Synthetic Resolved Paper ${suffix}`;
      const insertedPaper = await admin.from("papers").insert({
        id: resolvedPaperId,
        doi: paperInputs[0].expectedIdentifier,
        title: paperTitle,
        confidential: false,
      });
      expect(insertedPaper.error).toBeNull();
      createdPaperIds.push(resolvedPaperId);

      const linked = await admin.from("target_papers").insert({
        target_id: trackedTargetId,
        paper_id: resolvedPaperId,
      });
      expect(linked.error).toBeNull();

      const updatedJob = await admin
        .from("jobs")
        .update({ status: "done" })
        .eq("target_id", trackedTargetId)
        .eq("kind", "resolve_target");
      expect(updatedJob.error).toBeNull();

      await page.reload();
      await expect(page.getByText("Resolved").first()).toBeVisible();
      await expect(page.getByRole("link", { name: paperTitle })).toHaveAttribute(
        "href",
        `/p/${resolvedPaperId}`,
      );
    } finally {
      await context.close();
      if (createdTargetIds.length > 0) {
        await admin.from("jobs").delete().in("target_id", createdTargetIds);
        await admin.from("target_papers").delete().in("target_id", createdTargetIds);
        await admin.from("targets").delete().in("id", createdTargetIds);
      }
      if (createdPaperIds.length > 0) {
        await admin.from("papers").delete().in("id", createdPaperIds);
      }
    }
  });
});
