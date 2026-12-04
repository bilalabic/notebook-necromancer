import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, signInAs, signInBrowser } from "./helpers";
import { seedUserOf } from "./seed";

test.describe("Covers web-panel R8, R8.9: target settings, level requests and notification channels", () => {
  test("signed-out visitors redirect to sign-in and foreign targets return 404 (R2.6, R4.2)", async ({
    browser,
    page,
  }) => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const suffix = randomUUID();

    const { data: target, error } = await admin
      .from("targets")
      .insert({
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/r8-access-${suffix}`,
      })
      .select("id")
      .single();
    expect(error).toBeNull();
    const targetId = target!.id as string;

    try {
      await page.goto(`/targets/${targetId}`);
      const redirected = new URL(page.url());
      expect(redirected.pathname).toBe("/sign-in");
      expect(redirected.searchParams.get("next")).toBe(`/targets/${targetId}`);

      const otherContext = await browser.newContext();
      try {
        await signInBrowser(otherContext, other);
        const otherPage = await otherContext.newPage();
        await otherPage.goto(`/targets/${targetId}`);
        await expect(
          otherPage.getByRole("heading", { level: 1, name: "This page is not on the board" }),
        ).toBeVisible();
        await expect(otherPage.getByText(`10.0000/r8-access-${suffix}`)).toHaveCount(0);
        await expect(otherPage.getByRole("heading", { name: "Target settings" })).toHaveCount(0);
      } finally {
        await otherContext.close();
      }
    } finally {
      await admin.from("targets").delete().eq("id", targetId);
    }
  });

  test("default frequencies, allowed choices, masked destinations and None deletion (R8.1, R8.2, R8.5, R8.6, R8.8, R8.9)", async ({
    page,
    context,
  }) => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const suffix = randomUUID();

    const { data: created, error: createError } = await admin
      .from("targets")
      .insert({
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/r8-settings-${suffix}`,
      })
      .select("id, link_frequency, code_frequency, channel, destination_id, destination_last4")
      .single();
    expect(createError).toBeNull();
    const targetId = created!.id as string;

    // R8.1 & R8.9: defaults without explicit frequency or channel choice.
    expect(created).toMatchObject({
      link_frequency: "weekly",
      code_frequency: "monthly",
      channel: null,
      destination_id: null,
      destination_last4: null,
    });

    const createdDestIds = new Set<string>();
    try {
      await signInBrowser(context, owner);
      await page.goto(`/targets/${targetId}`);
      await expect(page.getByRole("heading", { level: 2, name: "Target settings" })).toBeVisible();

      // R8.2: only listed frequencies are offered for each check type.
      await page.getByLabel("Link pulse frequency").click();
      await expect(page.getByRole("option", { name: "Daily" })).toBeVisible();
      await expect(page.getByRole("option", { name: "Weekly" })).toBeVisible();
      await expect(page.getByRole("option", { name: "Monthly" })).toBeVisible();
      await expect(page.getByRole("option", { name: "Quarterly" })).toHaveCount(0);
      await page.getByRole("option", { name: "Daily" }).click();

      await page.getByLabel("Code pulse frequency").click();
      await expect(page.getByRole("option", { name: "Weekly" })).toBeVisible();
      await expect(page.getByRole("option", { name: "Monthly" })).toBeVisible();
      await expect(page.getByRole("option", { name: "Quarterly" })).toBeVisible();
      await expect(page.getByRole("option", { name: "Daily" })).toHaveCount(0);
      await page.getByRole("option", { name: "Quarterly" }).click();

      // R8.8: invalid Slack destination is refused and nothing is stored; selected channel stays Slack.
      const saveButton = page.getByRole("button", { name: "Save settings" });
      await page.getByRole("radio", { name: "Slack" }).click();
      const destinationInput = page.getByLabel("Slack webhook address");
      await destinationInput.fill("http://evil.example/not-slack");
      await saveButton.click();
      await expect(saveButton).toBeEnabled();
      await expect(page.getByRole("radio", { name: "Slack" })).toBeChecked();
      await expect(page.getByText(/Problem:.*hooks\.slack\.com/i)).toBeVisible();

      const afterInvalid = await admin
        .from("targets")
        .select("channel, destination_id, destination_last4")
        .eq("id", targetId)
        .single();
      expect(afterInvalid.data).toEqual({
        channel: null,
        destination_id: null,
        destination_last4: null,
      });

      // Valid Slack webhook stores destination via admin client and masks all but last 4 chars (R8.6, R8.8).
      const slackSecret = `https://hooks.slack.com/services/T00000000/B00000000/SyntheticSecret5678`;
      await destinationInput.fill(slackSecret);
      await saveButton.click();
      await expect(page.getByText("Settings saved.", { exact: true })).toBeVisible();

      // Reload and assert only the last 4 characters appear in the rendered page (never the secret).
      await page.reload();
      await expect(page.getByText("5678").first()).toBeVisible();
      const html = await page.content();
      expect(html).not.toContain("SyntheticSecret5678");
      await expect(page.getByLabel("Slack webhook address")).toHaveValue("");

      const afterSlack = await admin
        .from("targets")
        .select("link_frequency, code_frequency, channel, destination_id, destination_last4")
        .eq("id", targetId)
        .single();
      expect(afterSlack.error).toBeNull();
      expect(afterSlack.data).toMatchObject({
        link_frequency: "daily",
        code_frequency: "quarterly",
        channel: "slack",
        destination_last4: "5678",
      });
      const slackDestId = afterSlack.data!.destination_id as string;
      expect(slackDestId).toBeTruthy();
      createdDestIds.add(slackDestId);

      // R8.8: stored destination row is readable by service role and unreadable by authenticated.
      const storedDest = await admin
        .from("channel_destinations")
        .select("id, owner_id, channel, value")
        .eq("id", slackDestId)
        .single();
      expect(storedDest.error).toBeNull();
      expect(storedDest.data).toEqual({
        id: slackDestId,
        owner_id: owner.id,
        channel: "slack",
        value: slackSecret,
      });

      const { client: authed } = await signInAs(owner);
      const authDestRead = await authed
        .from("channel_destinations")
        .select("*")
        .eq("id", slackDestId);
      expect(authDestRead.error?.code).toBe("42501");

      // Switch to Telegram chat ID: replaces destination and removes the earlier Slack row.
      await page.getByRole("radio", { name: "Telegram" }).click();
      await page.getByLabel("Telegram chat ID").fill("-1009998887776");
      await page.getByRole("button", { name: "Save settings" }).click();
      await expect(page.getByText("Settings saved.", { exact: true })).toBeVisible();
      await expect(page.getByRole("complementary", { name: "Monitoring" })).toContainText(
        "Telegram ending in 7776",
      );

      const afterTelegram = await admin
        .from("targets")
        .select("channel, destination_id, destination_last4")
        .eq("id", targetId)
        .single();
      expect(afterTelegram.data).toMatchObject({
        channel: "telegram",
        destination_last4: "7776",
      });
      const telegramDestId = afterTelegram.data!.destination_id as string;
      expect(telegramDestId).toBeTruthy();
      expect(telegramDestId).not.toBe(slackDestId);
      createdDestIds.add(telegramDestId);

      const oldSlackCheck = await admin
        .from("channel_destinations")
        .select("id")
        .eq("id", slackDestId)
        .maybeSingle();
      expect(oldSlackCheck.data).toBeNull();

      // R8.9: choosing None clears channel, destination_id, destination_last4 and deletes the row.
      await page.getByRole("radio", { name: "None" }).click();
      await page.getByRole("button", { name: "Save settings" }).click();
      await expect(page.getByText("Settings saved.", { exact: true })).toBeVisible();
      await expect(page.getByRole("complementary", { name: "Monitoring" })).toContainText("None");

      const afterNone = await admin
        .from("targets")
        .select("channel, destination_id, destination_last4")
        .eq("id", targetId)
        .single();
      expect(afterNone.data).toEqual({
        channel: null,
        destination_id: null,
        destination_last4: null,
      });

      const deletedTelegram = await admin
        .from("channel_destinations")
        .select("id")
        .eq("id", telegramDestId)
        .maybeSingle();
      expect(deletedTelegram.data).toBeNull();
    } finally {
      await admin
        .from("targets")
        .update({ channel: null, destination_id: null, destination_last4: null })
        .eq("id", targetId);
      await admin.from("targets").delete().eq("id", targetId);
      for (const destId of createdDestIds) {
        await admin.from("channel_destinations").delete().eq("id", destId);
      }
    }
  });

  test("level-2 critical-cell and level-3 full-replication requests create one job each and show queued (R8.3, R8.4, R8.7)", async ({
    page,
    context,
  }) => {
    const admin = adminClient();
    const owner = seedUserOf("owner");
    const suffix = randomUUID();
    const paperTitle = `Synthetic Target Settings Paper ${suffix.slice(0, 8)}`;

    const { data: target, error: targetError } = await admin
      .from("targets")
      .insert({
        owner_id: owner.id,
        type: "paper",
        identifier: `10.0000/r8-levels-${suffix}`,
      })
      .select("id")
      .single();
    expect(targetError).toBeNull();
    const targetId = target!.id as string;

    const { data: paper, error: paperError } = await admin
      .from("papers")
      .insert({
        doi: `10.0000/r8-levels-${suffix}`,
        title: paperTitle,
        publication_date: "2026-01-15",
        confidential: false,
      })
      .select("id")
      .single();
    expect(paperError).toBeNull();
    const paperId = paper!.id as string;

    const { error: linkError } = await admin
      .from("target_papers")
      .insert({ target_id: targetId, paper_id: paperId });
    expect(linkError).toBeNull();

    try {
      // R8.4: no full_replication job exists before a user explicitly requests it.
      const beforeJobs = await admin
        .from("jobs")
        .select("id")
        .eq("target_id", targetId)
        .eq("kind", "full_replication");
      expect(beforeJobs.data ?? []).toEqual([]);

      await signInBrowser(context, owner);
      await page.goto(`/targets/${targetId}`);
      await expect(page.getByText(paperTitle).first()).toBeVisible();

      // R8.7: critical-cell check creates one code_pulse job with requested_level = 2.
      await page
        .getByRole("button", { name: `Run critical-cell check for ${paperTitle}` })
        .click();
      await expect(page.getByText(/Critical-cell check queued/i)).toBeVisible();
      await expect(page.getByText(/Request queued/i)).toBeVisible();

      const level2Jobs = await admin
        .from("jobs")
        .select("id, kind, requested_level, request_source, status, confidential")
        .eq("target_id", targetId)
        .eq("paper_id", paperId)
        .eq("kind", "code_pulse");
      expect(level2Jobs.error).toBeNull();
      expect(level2Jobs.data).toHaveLength(1);
      expect(level2Jobs.data![0]).toMatchObject({
        kind: "code_pulse",
        requested_level: 2,
        request_source: "panel",
        status: "queued",
        confidential: false,
      });

      // R8.3: full replication creates one full_replication job with requested_level = 3.
      await page
        .getByRole("button", { name: `Request full replication for ${paperTitle}` })
        .click();
      await expect(page.getByText(/Full replication queued/i)).toBeVisible();

      const level3Jobs = await admin
        .from("jobs")
        .select("id, kind, requested_level, request_source, status, confidential")
        .eq("target_id", targetId)
        .eq("paper_id", paperId)
        .eq("kind", "full_replication");
      expect(level3Jobs.error).toBeNull();
      expect(level3Jobs.data).toHaveLength(1);
      expect(level3Jobs.data![0]).toMatchObject({
        kind: "full_replication",
        requested_level: 3,
        request_source: "panel",
        status: "queued",
        confidential: false,
      });
    } finally {
      await admin.from("jobs").delete().eq("target_id", targetId);
      await admin.from("target_papers").delete().eq("target_id", targetId);
      await admin.from("papers").delete().eq("id", paperId);
      await admin.from("targets").delete().eq("id", targetId);
    }
  });
});
