// Covers web-panel R7: institution and sub-unit search through institution_candidates, second
// institution_search by ROR ID for sub-units, ROR sub-unit creation, non-ROR sub-unit approval
// and rejection (exactly two decision controls, once per target), and zero resolver HTTP calls.
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, signInBrowser } from "./helpers";
import { seedUserOf } from "./seed";

function isResolverEndpoint(rawUrl: string): boolean {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }
  const host = parsed.hostname.toLowerCase();
  const path = parsed.pathname.toLowerCase();
  if (
    host === "api.ror.org" ||
    host === "ror.org" ||
    host === "api.openalex.org" ||
    host === "openalex.org" ||
    host === "api.crossref.org"
  ) {
    return true;
  }
  return path.includes("/resolver");
}

test.describe("Covers web-panel R7: institution and sub-unit targets and approval", () => {
  test("creates institution and ROR sub-unit targets, enqueues second search by ROR ID, handles non-ROR approval and rejection with two controls, and makes no resolver request", async ({
    browser,
  }) => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const context = await browser.newContext();
    await signInBrowser(context, owner);
    const page = await context.newPage();

    const capturedRequests: string[] = [];
    page.on("request", (request) => {
      capturedRequests.push(request.url());
    });

    // Lowercase hex chars are all valid Crockford base32 characters for synthetic ROR IDs.
    const hexTag = randomUUID().replace(/-/g, "").slice(0, 6);
    const instRor = `0${hexTag}11`;
    const childRorOne = `0${hexTag}21`;
    const childRorTwo = `0${hexTag}22`;
    const instName = `Synthetic University ${hexTag}`;
    const childNameOne = `Faculty of Synthetic Computing ${hexTag}`;
    const childNameTwo = `Institute of Synthetic Data ${hexTag}`;
    const nonRorName = `Department of Synthetic Biology ${hexTag}`;
    const rejectUnitName = `Lab of Synthetic Rejection ${hexTag}`;

    const createdSearchJobIds: string[] = [];
    const createdTargetIds: string[] = [];

    try {
      // ---------------------------------------------------------------- R7.1 & R7.2: Institution tab
      await page.goto("/targets/new");
      await page.getByRole("tab", { name: "Institution", exact: true }).click();
      await page.getByLabel("ROR ID or institution name").fill(instName);
      await page.getByRole("button", { name: "Add target" }).click();

      await page.waitForURL(/[?&]searchJob=/);
      const instSearchUrl = new URL(page.url());
      const instSearchJobId = instSearchUrl.searchParams.get("searchJob");
      expect(instSearchJobId).toBeTruthy();
      if (!instSearchJobId) throw new Error("Missing institution searchJob query parameter");
      createdSearchJobIds.push(instSearchJobId);

      const instJobRow = await admin
        .from("jobs")
        .select("id, kind, status, request_source, confidential, payload")
        .eq("id", instSearchJobId)
        .single();
      expect(instJobRow.error).toBeNull();
      if (!instJobRow.data) throw new Error("Missing institution_search job row");
      expect(instJobRow.data.kind).toBe("institution_search");
      expect(instJobRow.data.request_source).toBe("panel");
      expect(instJobRow.data.confidential).toBe(false);
      expect((instJobRow.data.payload as Record<string, unknown>).name).toBe(instName);

      // Seed resolver candidate row and finish the search job; the 2s poller refreshes the list.
      const seedInstCandidate = await admin.from("institution_candidates").insert({
        job_id: instSearchJobId,
        rank: 1,
        ror_id: instRor,
        name: instName,
        country: "US",
        parent_ror_id: null,
      });
      expect(seedInstCandidate.error).toBeNull();

      const finishInstJob = await admin
        .from("jobs")
        .update({ status: "done" })
        .eq("id", instSearchJobId);
      expect(finishInstJob.error).toBeNull();

      await expect(page.getByRole("cell", { name: instName })).toBeVisible({ timeout: 8000 });
      await page.getByRole("button", { name: "Select institution" }).click();
      await expect(page.getByText("Queued", { exact: true })).toBeVisible();

      const instTarget = await admin
        .from("targets")
        .select("id, type, identifier, ror_id, link_frequency, code_frequency, active")
        .eq("owner_id", owner.id)
        .eq("type", "institution")
        .eq("identifier", instRor)
        .single();
      expect(instTarget.error).toBeNull();
      if (!instTarget.data) throw new Error("Missing created institution target");
      createdTargetIds.push(String(instTarget.data.id));
      expect(instTarget.data.ror_id).toBe(instRor);
      expect(instTarget.data.link_frequency).toBe("weekly");
      expect(instTarget.data.code_frequency).toBe("monthly");
      expect(instTarget.data.active).toBe(true);

      const instResolveJobs = await admin
        .from("jobs")
        .select("id, kind, status")
        .eq("target_id", instTarget.data.id)
        .eq("kind", "resolve_target");
      expect(instResolveJobs.error).toBeNull();
      expect(instResolveJobs.data).toHaveLength(1);

      // ---------------------------------------------------------------- R7.3 & R7.4: Sub-unit tab
      await page.goto("/targets/new");
      await page.getByRole("tab", { name: "Sub-unit", exact: true }).click();
      await page.getByLabel("ROR ID or unit name").fill(instName);
      await page.getByRole("button", { name: "Add target" }).click();

      await page.waitForURL(/[?&]searchJob=/);
      const subStep1Url = new URL(page.url());
      const subSearchJobId = subStep1Url.searchParams.get("searchJob");
      expect(subSearchJobId).toBeTruthy();
      if (!subSearchJobId) throw new Error("Missing sub-unit searchJob query parameter");
      createdSearchJobIds.push(subSearchJobId);

      const seedParentCandidate = await admin.from("institution_candidates").insert({
        job_id: subSearchJobId,
        rank: 1,
        ror_id: instRor,
        name: instName,
        country: "US",
        parent_ror_id: null,
      });
      expect(seedParentCandidate.error).toBeNull();

      const finishParentJob = await admin
        .from("jobs")
        .update({ status: "done" })
        .eq("id", subSearchJobId);
      expect(finishParentJob.error).toBeNull();

      await expect(page.getByRole("button", { name: "List sub-units" })).toBeVisible({
        timeout: 8000,
      });
      await page.getByRole("button", { name: "List sub-units" }).click();

      await page.waitForURL(/[?&]childrenJob=/);
      const subStep2Url = new URL(page.url());
      const childrenJobId = subStep2Url.searchParams.get("childrenJob");
      expect(childrenJobId).toBeTruthy();
      expect(childrenJobId).not.toBe(subSearchJobId);
      expect(subStep2Url.searchParams.get("parentRor")).toBe(instRor);
      if (!childrenJobId) throw new Error("Missing childrenJob query parameter");
      createdSearchJobIds.push(childrenJobId);

      // R7.3: verify second institution_search job was enqueued with the parent's ROR ID.
      const childrenJobRow = await admin
        .from("jobs")
        .select("id, kind, request_source, confidential, payload")
        .eq("id", childrenJobId)
        .single();
      expect(childrenJobRow.error).toBeNull();
      if (!childrenJobRow.data) throw new Error("Missing second institution_search job");
      expect(childrenJobRow.data.kind).toBe("institution_search");
      expect(childrenJobRow.data.request_source).toBe("panel");
      expect(childrenJobRow.data.confidential).toBe(false);
      expect((childrenJobRow.data.payload as Record<string, unknown>).ror_id).toBe(instRor);

      const seedChildren = await admin.from("institution_candidates").insert([
        {
          job_id: childrenJobId,
          rank: 1,
          ror_id: childRorOne,
          name: childNameOne,
          country: "US",
          parent_ror_id: instRor,
        },
        {
          job_id: childrenJobId,
          rank: 2,
          ror_id: childRorTwo,
          name: childNameTwo,
          country: "US",
          parent_ror_id: instRor,
        },
      ]);
      expect(seedChildren.error).toBeNull();

      const finishChildrenJob = await admin
        .from("jobs")
        .update({ status: "done" })
        .eq("id", childrenJobId);
      expect(finishChildrenJob.error).toBeNull();

      const firstCheckbox = page.getByRole("checkbox", { name: `Select ${childNameOne}` });
      const secondCheckbox = page.getByRole("checkbox", { name: `Select ${childNameTwo}` });
      await expect(firstCheckbox).toBeVisible({ timeout: 8000 });
      await firstCheckbox.check();
      await secondCheckbox.check();
      await page.getByRole("button", { name: "Add selected sub-units" }).click();
      await expect(page.getByText("Queued", { exact: true })).toBeVisible();

      for (const childRor of [childRorOne, childRorTwo]) {
        const subTarget = await admin
          .from("targets")
          .select("id, type, identifier, ror_id, active")
          .eq("owner_id", owner.id)
          .eq("type", "sub_unit")
          .eq("identifier", childRor)
          .single();
        expect(subTarget.error, childRor).toBeNull();
        if (!subTarget.data) throw new Error(`Missing sub_unit target for ${childRor}`);
        createdTargetIds.push(String(subTarget.data.id));
        expect(subTarget.data.ror_id).toBe(childRor);
        expect(subTarget.data.active).toBe(true);

        const subJobs = await admin
          .from("jobs")
          .select("id, kind, status")
          .eq("target_id", subTarget.data.id)
          .eq("kind", "resolve_target");
        expect(subJobs.error, childRor).toBeNull();
        expect(subJobs.data).toHaveLength(1);
      }

      // ---------------------------------------------------------------- R7.5, R7.6, R7.8, R7.10: Non-ROR approval
      await page.getByLabel("Faculty, department or lab name").fill(nonRorName);
      await page.getByRole("button", { name: "Continue to author approval" }).click();

      await page.waitForURL(/\/targets\/[0-9a-f-]{36}\/approval$/);
      const approvalPathMatch = /\/targets\/([0-9a-f-]{36})\/approval$/.exec(
        new URL(page.url()).pathname,
      );
      expect(approvalPathMatch).not.toBeNull();
      const nonRorTargetId = approvalPathMatch?.[1];
      if (!nonRorTargetId) throw new Error("Missing non-ROR sub-unit target id in approval URL");
      createdTargetIds.push(nonRorTargetId);

      const nonRorTargetRow = await admin
        .from("targets")
        .select("id, type, identifier, ror_id, subunit_selection, active")
        .eq("id", nonRorTargetId)
        .single();
      expect(nonRorTargetRow.error).toBeNull();
      if (!nonRorTargetRow.data) throw new Error("Missing non-ROR sub_unit target");
      expect(nonRorTargetRow.data.type).toBe("sub_unit");
      expect(nonRorTargetRow.data.identifier).toBe(nonRorName);
      expect(nonRorTargetRow.data.ror_id).toBeNull();
      expect(nonRorTargetRow.data.subunit_selection).toBe(instRor);

      // Mark the initial affiliation scan job done and write matched authors to subunit_author_matches.
      const finishScanJob = await admin
        .from("jobs")
        .update({ status: "done" })
        .eq("target_id", nonRorTargetId)
        .eq("kind", "resolve_target");
      expect(finishScanJob.error).toBeNull();

      const seedMatches = await admin.from("subunit_author_matches").insert([
        {
          target_id: nonRorTargetId,
          openalex_author_id: `https://openalex.org/A500001${hexTag}`,
          author_name: `Dr. Ada Synthetic ${hexTag}`,
          matching_works: 12,
          evidence: [`${nonRorName}, ${instName}`],
        },
        {
          target_id: nonRorTargetId,
          openalex_author_id: `https://openalex.org/A500002${hexTag}`,
          author_name: `Dr. Alan Synthetic ${hexTag}`,
          matching_works: 7,
          evidence: [`${nonRorName}`],
        },
      ]);
      expect(seedMatches.error).toBeNull();

      await page.reload();
      await expect(page.getByText(`Dr. Ada Synthetic ${hexTag}`)).toBeVisible();
      await expect(page.getByText(`Dr. Alan Synthetic ${hexTag}`)).toBeVisible();

      // R7.10: exactly two decision controls (Approve and Reject), zero per-author edit controls.
      await expect(page.locator("main button")).toHaveCount(2);
      await expect(page.locator("main input[type='checkbox']")).toHaveCount(0);
      await expect(page.getByRole("button", { name: "Approve", exact: true })).toBeVisible();
      await expect(page.getByRole("button", { name: "Reject", exact: true })).toBeVisible();

      await page.getByRole("button", { name: "Approve", exact: true }).click();
      await expect(page.getByText("Matched author list approved")).toBeVisible();
      await expect(page.locator("main button")).toHaveCount(0);

      // R7.6: one subunit_approvals row and one new queued resolve_target job.
      const approvalRows = await admin
        .from("subunit_approvals")
        .select("target_id, decision, decided_by, decided_at")
        .eq("target_id", nonRorTargetId);
      expect(approvalRows.error).toBeNull();
      expect(approvalRows.data).toHaveLength(1);
      expect(approvalRows.data?.[0].decision).toBe("approved");
      expect(approvalRows.data?.[0].decided_by).toBe(owner.id);
      expect(approvalRows.data?.[0].decided_at).toBeTruthy();

      const queuedAfterApproval = await admin
        .from("jobs")
        .select("id, kind, status")
        .eq("target_id", nonRorTargetId)
        .eq("kind", "resolve_target")
        .eq("status", "queued");
      expect(queuedAfterApproval.error).toBeNull();
      expect(queuedAfterApproval.data).toHaveLength(1);

      // R7.8: reloading the approval page never asks for a second decision.
      await page.reload();
      await expect(page.getByText("Matched author list approved")).toBeVisible();
      await expect(page.locator("main button")).toHaveCount(0);

      // ---------------------------------------------------------------- R7.7: Rejection
      const rejectTargetId = randomUUID();
      const seedRejectTarget = await admin.from("targets").insert({
        id: rejectTargetId,
        owner_id: owner.id,
        type: "sub_unit",
        identifier: rejectUnitName,
        ror_id: null,
        subunit_selection: instRor,
        active: true,
      });
      expect(seedRejectTarget.error).toBeNull();
      createdTargetIds.push(rejectTargetId);

      const seedRejectMatch = await admin.from("subunit_author_matches").insert({
        target_id: rejectTargetId,
        openalex_author_id: `https://openalex.org/A500003${hexTag}`,
        author_name: `Dr. Grace Synthetic ${hexTag}`,
        matching_works: 4,
        evidence: [rejectUnitName],
      });
      expect(seedRejectMatch.error).toBeNull();

      await page.goto(`/targets/${rejectTargetId}/approval`);
      await expect(page.getByText(`Dr. Grace Synthetic ${hexTag}`)).toBeVisible();
      await expect(page.locator("main button")).toHaveCount(2);

      await page.getByRole("button", { name: "Reject", exact: true }).click();
      await expect(page.getByText("Matched author list rejected")).toBeVisible();
      await expect(page.locator("main button")).toHaveCount(0);

      const rejectApproval = await admin
        .from("subunit_approvals")
        .select("decision, decided_by")
        .eq("target_id", rejectTargetId)
        .single();
      expect(rejectApproval.error).toBeNull();
      if (!rejectApproval.data) throw new Error("Missing rejection approval row");
      expect(rejectApproval.data.decision).toBe("rejected");
      expect(rejectApproval.data.decided_by).toBe(owner.id);

      const rejectedTarget = await admin
        .from("targets")
        .select("active")
        .eq("id", rejectTargetId)
        .single();
      expect(rejectedTarget.error).toBeNull();
      expect(rejectedTarget.data?.active).toBe(false);

      const rejectedJobs = await admin
        .from("jobs")
        .select("id")
        .eq("target_id", rejectTargetId);
      expect(rejectedJobs.error).toBeNull();
      expect(rejectedJobs.data).toEqual([]);

      // ---------------------------------------------------------------- R7.9: Zero resolver requests
      const resolverRequests = capturedRequests.filter(isResolverEndpoint);
      expect(resolverRequests).toEqual([]);
    } finally {
      await context.close();
      if (createdTargetIds.length > 0) {
        await admin.from("subunit_approvals").delete().in("target_id", createdTargetIds);
        await admin.from("subunit_author_matches").delete().in("target_id", createdTargetIds);
        await admin.from("jobs").delete().in("target_id", createdTargetIds);
        await admin.from("targets").delete().in("id", createdTargetIds);
      }
      if (createdSearchJobIds.length > 0) {
        await admin.from("institution_candidates").delete().in("job_id", createdSearchJobIds);
        await admin.from("jobs").delete().in("id", createdSearchJobIds);
      }
    }
  });
});
