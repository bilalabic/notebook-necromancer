import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, anonClient, signInAs, signInBrowser } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

const PUBLIC_STATUS_LABELS = [
  "Reproducible",
  "Reproducible with a tested fix",
  "Code or data unavailable",
  "Not automatically repairable",
  "Not checked yet",
] as const;

test.describe("Covers web-panel R16: journal editor spaces, confidentiality and channel settings", () => {
  test("editor sees confidential submissions, run states, report links, Check failed note and no add-editor control (R16.1, R16.7, R16.8)", async ({
    page,
    context,
  }) => {
    const admin = adminClient();
    const editor = seedUserOf("editor");
    const suffix = randomUUID().slice(0, 8);

    const okTargetId = randomUUID();
    const failedTargetId = randomUUID();
    const okPaperId = randomUUID();
    const okJobId = randomUUID();
    const failedJobId = randomUUID();
    const okRunId = randomUUID();
    const failedRunId = randomUUID();
    const reportId = randomUUID();

    const okSubId = `SUB-SPACE-OK-${suffix}`;
    const failedSubId = `SUB-SPACE-FAIL-${suffix}`;
    const okTitle = `Synthetic Confidential Manuscript ${suffix}`;

    try {
      const targetInsert = await admin.from("targets").insert(
        [
          {
            id: okTargetId,
            owner_id: editor.id,
            type: "paper",
            identifier: okSubId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            submission_id: okSubId,
          },
          {
            id: failedTargetId,
            owner_id: editor.id,
            type: "paper",
            identifier: failedSubId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            submission_id: failedSubId,
          },
        ],
        { defaultToNull: false },
      );
      expect(targetInsert.error).toBeNull();

      const paperInsert = await admin.from("papers").insert({
        id: okPaperId,
        submission_id: okSubId,
        title: okTitle,
        confidential: true,
      });
      expect(paperInsert.error).toBeNull();

      const linkInsert = await admin.from("target_papers").insert({
        target_id: okTargetId,
        paper_id: okPaperId,
      });
      expect(linkInsert.error).toBeNull();

      const jobsInsert = await admin.from("jobs").insert(
        [
          {
            id: okJobId,
            kind: "code_pulse",
            phase: "closed",
            status: "done",
            target_id: okTargetId,
            paper_id: okPaperId,
            run_id: okRunId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            request_source: "submission",
            requested_level: 2,
            confidential: true,
            requesting_account: editor.id,
            priority: 10,
            payload: {},
            updated_at: "2026-12-04T09:00:00Z",
          },
          {
            id: failedJobId,
            kind: "code_pulse",
            phase: "closed",
            status: "check_failed",
            target_id: failedTargetId,
            paper_id: null,
            run_id: failedRunId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            request_source: "submission",
            requested_level: 1,
            confidential: true,
            requesting_account: editor.id,
            priority: 10,
            payload: {},
            updated_at: "2026-12-03T11:30:00Z",
          },
        ],
        { defaultToNull: false },
      );
      expect(jobsInsert.error).toBeNull();

      const runsInsert = await admin.from("runs").insert(
        [
          {
            id: okRunId,
            paper_id: okPaperId,
            job_id: okJobId,
            target_id: okTargetId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            run_type: "code_pulse",
            requested_level: 2,
            achieved_level: 2,
            stage: "reported",
            confidential: true,
            outcome: "working",
            closed_reason: "reported",
            failed_at: null,
          },
          {
            id: failedRunId,
            paper_id: null,
            job_id: failedJobId,
            target_id: failedTargetId,
            journal_space_id: SEED_PANEL.journalSpaceId,
            run_type: "code_pulse",
            requested_level: 1,
            achieved_level: null,
            stage: "queued",
            confidential: true,
            outcome: null,
            closed_reason: "check_failed",
            failed_at: "2026-12-03T11:30:00Z",
          },
        ],
        { defaultToNull: false },
      );
      expect(runsInsert.error).toBeNull();

      const reportInsert = await admin.from("reports").insert({
        id: reportId,
        run_id: okRunId,
        paper_id: okPaperId,
        run_type: "code_pulse",
        schema_version: 1,
        report: { schema_version: 1 },
        overall_status: "working",
        achieved_level: 2,
        public_label: null,
        confidential: true,
        checked_at: "2026-12-04T09:00:00Z",
        pdf_state: "pending",
        pdf_key: null,
      });
      expect(reportInsert.error).toBeNull();

      await signInBrowser(context, editor);

      // Spaces index lists the editor's journal space and has no add-editor control (R16.7).
      await page.goto("/spaces");
      await expect(page.getByRole("heading", { level: 1, name: "Journal spaces" })).toBeVisible();
      const spaceLink = page.getByRole("link", { name: "Synthetic Journal of Reproducibility" });
      await expect(spaceLink).toBeVisible();
      await expect(page.getByRole("button", { name: /add editor|invite editor/i })).toHaveCount(0);

      await spaceLink.click();
      await page.waitForURL(`**/spaces/${SEED_PANEL.journalSpaceId}`);
      await expect(
        page.getByRole("heading", { level: 1, name: "Synthetic Journal of Reproducibility" }),
      ).toBeVisible();

      // Reported confidential submission shows submission ID, title, run state and report link.
      const submissionsTable = page.locator("section[aria-labelledby='submissions-title'] table");
      const okRow = submissionsTable.locator("tr", { hasText: okSubId });
      await expect(okRow).toBeVisible();
      await expect(okRow).toContainText(okTitle);
      await expect(okRow.getByRole("link", { name: "Open report" })).toHaveAttribute(
        "href",
        `/reports/${reportId}`,
      );

      // Failed submission shows "Check failed on <date>" verbatim (R16.8).
      const failedRow = submissionsTable.locator("tr", { hasText: failedSubId });
      await expect(failedRow).toBeVisible();
      await expect(failedRow).toContainText("Check failed on 2026-12-03");

      // Confidential space never renders public status labels.
      const submissionsTableText = await submissionsTable.innerText();
      for (const publicLabel of PUBLIC_STATUS_LABELS) {
        expect(submissionsTableText).not.toContain(publicLabel);
      }

      // R16.7: no add-editor control exists on the space page.
      await expect(page.getByRole("button", { name: /add editor|invite editor/i })).toHaveCount(0);
      await expect(page.getByRole("link", { name: /add editor|invite editor/i })).toHaveCount(0);
    } finally {
      await admin.from("reports").delete().eq("id", reportId);
      await admin.from("runs").delete().in("id", [okRunId, failedRunId]);
      await admin.from("jobs").delete().in("id", [okJobId, failedJobId]);
      await admin.from("target_papers").delete().eq("target_id", okTargetId);
      await admin.from("papers").delete().eq("id", okPaperId);
      await admin.from("targets").delete().in("id", [okTargetId, failedTargetId]);
    }
  });

  test("non-editors and anon cannot view space or confidential rows, and confidential papers stay off public routes (R16.2, R16.3, R16.4)", async ({
    page,
    context,
  }) => {
    const admin = adminClient();
    const editor = seedUserOf("editor");
    const other = seedUserOf("other");
    const suffix = randomUUID().slice(0, 8);

    const confTargetId = randomUUID();
    const confPaperId = randomUUID();
    const confSubId = `SUB-SPACE-PRIV-${suffix}`;
    const confTitle = `Synthetic Private Space Paper ${suffix}`;

    try {
      await admin.from("targets").insert({
        id: confTargetId,
        owner_id: editor.id,
        type: "paper",
        identifier: confSubId,
        journal_space_id: SEED_PANEL.journalSpaceId,
        submission_id: confSubId,
      });
      await admin.from("papers").insert({
        id: confPaperId,
        submission_id: confSubId,
        title: confTitle,
        confidential: true,
      });
      await admin.from("target_papers").insert({
        target_id: confTargetId,
        paper_id: confPaperId,
      });

      // Non-editor signed-in user sees no spaces and gets not-found on the space detail page (R16.2).
      await signInBrowser(context, other);
      await page.goto("/spaces");
      await expect(page.getByText("No journal spaces assigned")).toBeVisible();
      await expect(page.getByText("Synthetic Journal of Reproducibility")).toHaveCount(0);

      await page.goto(`/spaces/${SEED_PANEL.journalSpaceId}`);
      await expect(
        page.getByRole("heading", { level: 1, name: "This page is not on the board" }),
      ).toBeVisible();
      await expect(page.getByText(confSubId)).toHaveCount(0);
      await expect(page.getByText(confTitle)).toHaveCount(0);

      // Non-editor RLS queries return zero rows on journal spaces and confidential targets.
      const { client: otherClient } = await signInAs(other);
      const otherSpaces = await otherClient
        .from("journal_spaces")
        .select("id")
        .eq("id", SEED_PANEL.journalSpaceId);
      expect(otherSpaces.data ?? []).toEqual([]);

      const otherTargets = await otherClient
        .from("targets")
        .select("id")
        .eq("id", confTargetId);
      expect(otherTargets.data ?? []).toEqual([]);

      // R16.3: anon gets permission denied on panel tables and zero confidential papers publicly.
      const anon = anonClient();
      const anonSpaces = await anon.from("journal_spaces").select("id");
      expect(anonSpaces.error?.code).toBe("42501");

      const anonTargets = await anon.from("targets").select("id").eq("id", confTargetId);
      expect(anonTargets.error?.code).toBe("42501");

      // R16.4: confidential paper never appears on public board, public page (404) or badge (404).
      await page.goto("/explore");
      await expect(page.getByText(confTitle)).toHaveCount(0);

      const publicPageRes = await page.goto(`/p/${confPaperId}`);
      expect(publicPageRes?.status()).toBe(404);

      const badgeRes = await page.request.get(`/badge/${confPaperId}`);
      expect(badgeRes.status()).toBe(404);
    } finally {
      await admin.from("target_papers").delete().eq("target_id", confTargetId);
      await admin.from("papers").delete().eq("id", confPaperId);
      await admin.from("targets").delete().eq("id", confTargetId);
    }
  });

  test("editor sets space notification channel (Slack, Telegram, Discord only) with server-only storage and masking (R16.5, R16.6, R8.6, R8.8)", async ({
    page,
    context,
  }) => {
    const admin = adminClient();
    const editor = seedUserOf("editor");
    const tempSpaceId = randomUUID();
    const createdDestIds = new Set<string>();

    try {
      const spaceInsert = await admin.from("journal_spaces").insert({
        id: tempSpaceId,
        name: `Synthetic Editorial Space ${tempSpaceId.slice(0, 8)}`,
        intake_owner_id: editor.id,
      });
      expect(spaceInsert.error).toBeNull();

      const editorInsert = await admin.from("journal_space_editors").insert({
        space_id: tempSpaceId,
        user_id: editor.id,
      });
      expect(editorInsert.error).toBeNull();

      await signInBrowser(context, editor);
      await page.goto(`/spaces/${tempSpaceId}`);

      // R16.6: offers Slack, Telegram and Discord (no None).
      await expect(page.getByRole("radio", { name: "Slack" })).toBeVisible();
      await expect(page.getByRole("radio", { name: "Telegram" })).toBeVisible();
      await expect(page.getByRole("radio", { name: "Discord" })).toBeVisible();
      await expect(page.getByRole("radio", { name: "None" })).toHaveCount(0);

      // Invalid Discord webhook is rejected without resetting the selected channel.
      const saveButton = page.getByRole("button", { name: "Save notification channel" });
      await page.getByRole("radio", { name: "Discord" }).click();
      await page.getByLabel("Discord webhook address").fill("http://evil.example/hook");
      await saveButton.click();
      await expect(saveButton).toBeEnabled();
      await expect(page.getByRole("radio", { name: "Discord" })).toBeChecked();
      await expect(page.getByLabel("Discord webhook address")).toHaveAttribute(
        "aria-invalid",
        "true",
      );
      await expect(page.locator("p[id$='-destination-error']")).toContainText(
        /Enter a Discord webhook URL on https:\/\/discord\.com\/api\/webhooks\//i,
      );

      // Valid Discord webhook is saved via admin client and masked to its last 4 chars.
      const discordWebhook =
        "https://discord.com/api/webhooks/123456789012345678/SyntheticSpaceSecret4321";
      await page.getByLabel("Discord webhook address").fill(discordWebhook);
      await saveButton.click();
      await expect(page.getByText("Notification channel saved.", { exact: true })).toBeVisible();

      await page.reload();
      await expect(page.getByText("4321").first()).toBeVisible();
      const html = await page.content();
      expect(html).not.toContain("SyntheticSpaceSecret4321");
      await expect(page.getByLabel("Discord webhook address")).toHaveValue("");

      const afterSave = await admin
        .from("journal_spaces")
        .select("channel, destination_id, destination_last4")
        .eq("id", tempSpaceId)
        .single();
      expect(afterSave.error).toBeNull();
      expect(afterSave.data).toMatchObject({
        channel: "discord",
        destination_last4: "4321",
      });
      const destId = afterSave.data!.destination_id as string;
      expect(destId).toBeTruthy();
      createdDestIds.add(destId);

      // Destination row exists in channel_destinations and is unreadable by authenticated.
      const destRow = await admin
        .from("channel_destinations")
        .select("id, channel, value")
        .eq("id", destId)
        .single();
      expect(destRow.data).toEqual({
        id: destId,
        channel: "discord",
        value: discordWebhook,
      });

      const { client: editorClient } = await signInAs(editor);
      const authDestRead = await editorClient
        .from("channel_destinations")
        .select("*")
        .eq("id", destId);
      expect(authDestRead.error?.code).toBe("42501");
    } finally {
      await admin
        .from("journal_spaces")
        .update({ channel: null, destination_id: null, destination_last4: null })
        .eq("id", tempSpaceId);
      await admin.from("journal_space_editors").delete().eq("space_id", tempSpaceId);
      await admin.from("journal_spaces").delete().eq("id", tempSpaceId);
      for (const destId of createdDestIds) {
        await admin.from("channel_destinations").delete().eq("id", destId);
      }
    }
  });
});
