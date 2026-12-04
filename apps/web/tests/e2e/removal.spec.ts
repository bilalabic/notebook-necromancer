import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, anonClient, signInAs, signInBrowser } from "./helpers";
import { SEED_OWNER_ORCID, seedUserOf } from "./seed";

test.describe("Covers web-panel R10: removal requests and operator review", () => {
  let removalsReady = false;
  let authorPaperId = "";
  let acceptPaperId = "";
  let rejectPaperId = "";
  let rateLimitPaperId = "";
  const createdPaperIds: string[] = [];

  test.beforeAll(async () => {
    const admin = adminClient();
    const probeTable = await admin.from("removal_requests").select("id").limit(1);
    const probePublic = await anonClient().rpc("is_public_paper", { p: randomUUID() });
    if (probeTable.error || probePublic.error?.code === "PGRST202") {
      removalsReady = false;
      return;
    }
    removalsReady = true;

    authorPaperId = randomUUID();
    acceptPaperId = randomUUID();
    rejectPaperId = randomUUID();
    rateLimitPaperId = randomUUID();
    createdPaperIds.push(authorPaperId, acceptPaperId, rejectPaperId, rateLimitPaperId);

    const papersInsert = await admin.from("papers").insert([
      {
        id: authorPaperId,
        doi: `10.0000/removal-author-${authorPaperId.slice(0, 8)}`,
        title: "Synthetic Author Paper for Instant ORCID Removal",
        publication_date: "2024-05-10",
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
      {
        id: acceptPaperId,
        doi: `10.0000/removal-accept-${acceptPaperId.slice(0, 8)}`,
        title: "Synthetic Public Paper for Operator Accept",
        publication_date: "2024-05-11",
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
      {
        id: rejectPaperId,
        doi: `10.0000/removal-reject-${rejectPaperId.slice(0, 8)}`,
        title: "Synthetic Public Paper for Operator Reject",
        publication_date: "2024-05-12",
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
      {
        id: rateLimitPaperId,
        doi: `10.0000/removal-limit-${rateLimitPaperId.slice(0, 8)}`,
        title: "Synthetic Public Paper for Unsigned Rate Limit",
        publication_date: "2024-05-13",
        publication_date_precision: "day",
        publication_date_source: "journal",
        confidential: false,
      },
    ]);
    if (papersInsert.error) {
      throw new Error(`Seeding removal test papers failed: ${papersInsert.error.message}`);
    }

    const authorshipInsert = await admin.from("authorships").insert({
      paper_id: authorPaperId,
      position: 1,
      author_name: "Synthetic Verified Author",
      orcid: SEED_OWNER_ORCID,
    });
    if (authorshipInsert.error) {
      throw new Error(`Seeding removal test authorship failed: ${authorshipInsert.error.message}`);
    }
  });

  test.afterAll(async () => {
    if (!removalsReady || createdPaperIds.length === 0) return;
    const admin = adminClient();
    await admin.from("removal_requests").delete().in("paper_id", createdPaperIds);
    await admin.from("authorships").delete().in("paper_id", createdPaperIds);
    await admin.from("papers").delete().in("id", createdPaperIds);
  });

  test("non-operator and signed-out visitors get HTTP 404 on /operator/removals and cannot update removal_requests (R10.7)", async ({
    browser,
    request,
  }) => {
    const anonResponse = await request.get("/operator/removals");
    expect(anonResponse.status()).toBe(404);

    const otherContext = await browser.newContext();
    try {
      await signInBrowser(otherContext, seedUserOf("other"));
      const page = await otherContext.newPage();
      const nonOpResponse = await page.goto("/operator/removals");
      expect(nonOpResponse?.status()).toBe(404);
    } finally {
      await otherContext.close();
    }

    test.skip(!removalsReady, "removal_requests migration (t09) is not applied yet");

    const { client: otherClient } = await signInAs(seedUserOf("other"));
    const admin = adminClient();
    const { data: seededReq, error: seedErr } = await admin
      .from("removal_requests")
      .insert({
        paper_id: rejectPaperId,
        contact_email: "non-op-check@example.test",
        ip_hash: `non-op-check-${randomUUID()}`,
        status: "pending",
      })
      .select("id")
      .single();
    expect(seedErr).toBeNull();
    const reqId = seededReq!.id as string;

    try {
      const updateAttempt = await otherClient
        .from("removal_requests")
        .update({ status: "accepted_operator" })
        .eq("id", reqId)
        .select("id");
      expect(updateAttempt.data ?? []).toEqual([]);

      const verify = await admin
        .from("removal_requests")
        .select("status")
        .eq("id", reqId)
        .single();
      expect(verify.data?.status).toBe("pending");
    } finally {
      await admin.from("removal_requests").delete().eq("id", reqId);
    }
  });

  test("matching-ORCID author removes a paper in one click and hides its page and badge with HTTP 404 (R10.3, R10.4)", async ({
    browser,
    request,
  }) => {
    test.skip(!removalsReady, "removal_requests migration (t09) is not applied yet");

    const ownerContext = await browser.newContext();
    try {
      await signInBrowser(ownerContext, seedUserOf("owner"));
      const page = await ownerContext.newPage();

      const beforePage = await page.goto(`/p/${authorPaperId}`);
      expect(beforePage?.status()).toBe(200);

      await page.getByRole("button", { name: "Request removal" }).click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.getByRole("button", { name: /Confirm removal|Send request/ }).click();
      await expect(page.getByRole("dialog")).toContainText("removed from the public board");

      const admin = adminClient();
      const { data: rows, error } = await admin
        .from("removal_requests")
        .select("status, requester_user_id")
        .eq("paper_id", authorPaperId);
      expect(error).toBeNull();
      expect(rows?.some((r) => r.status === "accepted_author" && r.requester_user_id === seedUserOf("owner").id)).toBe(
        true,
      );

      const afterPage = await request.get(`/p/${authorPaperId}`);
      expect(afterPage.status()).toBe(404);
      const afterBadge = await request.get(`/badge/${authorPaperId}`);
      expect(afterBadge.status()).toBe(404);
    } finally {
      await ownerContext.close();
    }
  });

  test("unsigned requests stay pending until an operator accepts or rejects them (R10.5, R10.6)", async ({
    browser,
    request,
  }) => {
    test.skip(!removalsReady, "removal_requests migration (t09) is not applied yet");

    const visitorContext = await browser.newContext({
      extraHTTPHeaders: { "x-forwarded-for": "198.51.100.11" },
    });
    try {
      const page = await visitorContext.newPage();
      for (const [paperId, email] of [
        [acceptPaperId, "accept-req@example.test"],
        [rejectPaperId, "reject-req@example.test"],
      ] as const) {
        const res = await page.goto(`/p/${paperId}`);
        expect(res?.status()).toBe(200);
        await page.getByRole("button", { name: "Request removal" }).click();
        await page.getByLabel("E-mail address").fill(email);
        await page.getByRole("button", { name: "Send request" }).click();
        await expect(page.getByRole("dialog")).toContainText("operator reviews it");
        await page
          .getByRole("dialog")
          .getByRole("button", { name: "Close", exact: true })
          .first()
          .click();
        await expect(page.getByRole("dialog")).toBeHidden();
      }
    } finally {
      await visitorContext.close();
    }

    // Both papers stay public while requests are pending.
    expect((await request.get(`/p/${acceptPaperId}`)).status()).toBe(200);
    expect((await request.get(`/p/${rejectPaperId}`)).status()).toBe(200);

    const opContext = await browser.newContext();
    try {
      await signInBrowser(opContext, seedUserOf("operator"));
      const page = await opContext.newPage();
      const opRes = await page.goto("/operator/removals");
      expect(opRes?.status()).toBe(200);

      const acceptRow = page.locator("tr", { hasText: "Synthetic Public Paper for Operator Accept" });
      await expect(acceptRow).toBeVisible();
      await acceptRow.getByRole("button", { name: "Accept" }).click();
      await expect(acceptRow).toHaveCount(0);

      const rejectRow = page.locator("tr", { hasText: "Synthetic Public Paper for Operator Reject" });
      await expect(rejectRow).toBeVisible();
      await rejectRow.getByRole("button", { name: "Reject" }).click();
      await expect(rejectRow).toHaveCount(0);
    } finally {
      await opContext.close();
    }

    // Accepted paper is now hidden (404); rejected paper remains public (200).
    expect((await request.get(`/p/${acceptPaperId}`)).status()).toBe(404);
    expect((await request.get(`/badge/${acceptPaperId}`)).status()).toBe(404);
    expect((await request.get(`/p/${rejectPaperId}`)).status()).toBe(200);
  });

  test("the sixth unsigned request from one IP in a day shows Too many requests today and stores no row (R10.9)", async ({
    browser,
  }) => {
    test.skip(!removalsReady, "removal_requests migration (t09) is not applied yet");

    const rateIp = `203.0.113.${Math.floor(10 + Math.random() * 200)}`;
    const visitorContext = await browser.newContext({
      extraHTTPHeaders: { "x-forwarded-for": rateIp },
    });

    try {
      const page = await visitorContext.newPage();
      await page.goto(`/p/${rateLimitPaperId}`);

      for (let attempt = 1; attempt <= 5; attempt++) {
        await page.getByRole("button", { name: "Request removal" }).click();
        await page.getByLabel("E-mail address").fill(`rate-${attempt}@example.test`);
        await page.getByRole("button", { name: "Send request" }).click();
        await expect(page.getByRole("dialog")).toContainText("operator reviews it");
        await page
          .getByRole("dialog")
          .getByRole("button", { name: "Close", exact: true })
          .first()
          .click();
        await expect(page.getByRole("dialog")).toBeHidden();
      }

      await page.getByRole("button", { name: "Request removal" }).click();
      await page.getByLabel("E-mail address").fill("rate-6@example.test");
      await page.getByRole("button", { name: "Send request" }).click();
      await expect(page.getByRole("dialog")).toContainText("Too many requests today");

      const admin = adminClient();
      const { data: stored, error } = await admin
        .from("removal_requests")
        .select("contact_email")
        .eq("paper_id", rateLimitPaperId);
      expect(error).toBeNull();
      expect(stored?.length).toBe(5);
      expect(stored?.map((r) => r.contact_email)).not.toContain("rate-6@example.test");
    } finally {
      await visitorContext.close();
    }
  });
});
