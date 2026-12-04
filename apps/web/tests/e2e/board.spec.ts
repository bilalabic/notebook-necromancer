// Covers web-panel R9: signed-in user's pulse board with verbatim status labels, reason codes,
// mini pulse lines (beats, flat ticks, check_failed gaps), open findings counts, failed-check
// notes, never-checked rows, filters (status, target, verification level, open findings) and
// isolation from other users and confidential papers.
import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import { adminClient, signInBrowser } from "./helpers";
import { SEED_PANEL, seedUserOf } from "./seed";

const FIXTURE = {
  firstOwnerTargetId: "00000000-0000-4000-8000-000000000980",
  secondOwnerTargetId: "00000000-0000-4000-8000-000000000981",
  paperReproId: "00000000-0000-4000-8000-000000000991",
  paperFixedId: "00000000-0000-4000-8000-000000000992",
  paperUnrepFailedId: "00000000-0000-4000-8000-000000000993",
  paperUnavailableId: "00000000-0000-4000-8000-000000000994",
  paperUncheckedId: "00000000-0000-4000-8000-000000000995",
  paperOtherUserId: "00000000-0000-4000-8000-000000000996",
  paperConfidentialId: "00000000-0000-4000-8000-000000000997",
} as const;

const ALL_PAPER_IDS = [
  FIXTURE.paperReproId,
  FIXTURE.paperFixedId,
  FIXTURE.paperUnrepFailedId,
  FIXTURE.paperUnavailableId,
  FIXTURE.paperUncheckedId,
  FIXTURE.paperOtherUserId,
  FIXTURE.paperConfidentialId,
];

const TITLES = {
  repro: "Synthetic Board Paper Alpha: Verified Critical Cells",
  fixed: "Synthetic Board Paper Beta: Repaired Plumbing Environment",
  unrepFailed: "Synthetic Board Paper Gamma: Unrepairable With Recent Check Failure",
  unavailable: "Synthetic Board Paper Delta: Missing Archived Dataset",
  unchecked: "Synthetic Board Paper Epsilon: Newly Added Unchecked Paper",
  otherUser: "Synthetic Foreign User Paper Zeta: Must Stay Hidden",
  confidential: "Synthetic Confidential Submission Eta: Never On Board",
} as const;

function syntheticFinding(
  runId: string,
  key: string,
  whatBroke: string,
): Record<string, unknown> {
  return {
    id: randomUUID(),
    run_id: runId,
    stage: "repairing",
    what_broke: whatBroke,
    why: "Synthetic test finding for board open findings count.",
    evidence: {
      excerpt: "ImportError: synthetic dependency mismatch",
      log_location: `logs/${runId}/repairing.log`,
    },
    before_snippet: "old_pkg",
    after_snippet: "old_pkg==1.0.0",
    fix_status: "works_in_sandbox",
    class: "plumbing",
    priority: "medium",
    finding_key: key,
  };
}

async function cleanupFixture(): Promise<void> {
  const admin = adminClient();
  const { data: runRows } = await admin
    .from("runs")
    .select("id")
    .in("paper_id", ALL_PAPER_IDS);
  const runIds = (runRows ?? []).map((row) => row.id as string);

  if (runIds.length > 0) {
    await admin.from("findings").delete().in("run_id", runIds);
  }
  await admin.from("reports").delete().in("paper_id", ALL_PAPER_IDS);
  await admin.from("runs").delete().in("paper_id", ALL_PAPER_IDS);
  await admin.from("artifacts").delete().in("paper_id", ALL_PAPER_IDS);
  await admin.from("target_papers").delete().in("paper_id", ALL_PAPER_IDS);
  await admin.from("papers").delete().in("id", ALL_PAPER_IDS);
  await admin
    .from("targets")
    .delete()
    .in("id", [FIXTURE.firstOwnerTargetId, FIXTURE.secondOwnerTargetId]);
}

async function seedFixture(): Promise<void> {
  await cleanupFixture();
  const admin = adminClient();
  const owner = seedUserOf("owner");

  const { error: targetErr } = await admin.from("targets").insert([
    {
      id: FIXTURE.firstOwnerTargetId,
      owner_id: owner.id,
      type: "paper",
      identifier: "10.0000/board-fixture-target-1",
    },
    {
      id: FIXTURE.secondOwnerTargetId,
      owner_id: owner.id,
      type: "paper",
      identifier: "10.0000/board-fixture-target-2",
    },
  ]);
  if (targetErr) throw new Error(`Seeding owner board targets failed: ${targetErr.message}`);

  const { error: papersErr } = await admin.from("papers").insert([
    {
      id: FIXTURE.paperReproId,
      doi: "10.0000/board-alpha-1",
      title: TITLES.repro,
      publication_date: "2022-03-14",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
    {
      id: FIXTURE.paperFixedId,
      doi: "10.0000/board-beta-2",
      title: TITLES.fixed,
      publication_date: "2021-06-20",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
    {
      id: FIXTURE.paperUnrepFailedId,
      doi: "10.0000/board-gamma-3",
      title: TITLES.unrepFailed,
      publication_date: "2020-09-10",
      publication_date_precision: "day",
      publication_date_source: "preprint",
      confidential: false,
    },
    {
      id: FIXTURE.paperUnavailableId,
      doi: "10.0000/board-delta-4",
      title: TITLES.unavailable,
      publication_date: "2019-11-01",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
    {
      id: FIXTURE.paperUncheckedId,
      doi: "10.0000/board-epsilon-5",
      title: TITLES.unchecked,
      publication_date: "2023-01-15",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
    {
      id: FIXTURE.paperOtherUserId,
      doi: "10.0000/board-zeta-6",
      title: TITLES.otherUser,
      publication_date: "2022-02-02",
      publication_date_precision: "day",
      publication_date_source: "journal",
      confidential: false,
    },
    {
      id: FIXTURE.paperConfidentialId,
      submission_id: "SUB-BOARD-CONF-001",
      title: TITLES.confidential,
      publication_date: "2026-01-01",
      publication_date_precision: "day",
      publication_date_source: "preprint",
      confidential: true,
    },
  ]);
  if (papersErr) throw new Error(`Seeding board papers failed: ${papersErr.message}`);

  const { error: linksErr } = await admin.from("target_papers").insert([
    { target_id: FIXTURE.firstOwnerTargetId, paper_id: FIXTURE.paperReproId },
    { target_id: FIXTURE.firstOwnerTargetId, paper_id: FIXTURE.paperFixedId },
    { target_id: FIXTURE.firstOwnerTargetId, paper_id: FIXTURE.paperUnrepFailedId },
    { target_id: FIXTURE.secondOwnerTargetId, paper_id: FIXTURE.paperUnavailableId },
    { target_id: FIXTURE.secondOwnerTargetId, paper_id: FIXTURE.paperUncheckedId },
    { target_id: SEED_PANEL.otherPaperTargetId, paper_id: FIXTURE.paperOtherUserId },
    { target_id: SEED_PANEL.submissionTargetId, paper_id: FIXTURE.paperConfidentialId },
  ]);
  if (linksErr) throw new Error(`Seeding target_papers failed: ${linksErr.message}`);

  // Synthetic runs: completed checks + check_failed runs.
  const runAlpha1 = randomUUID();
  const runAlpha2 = randomUUID();
  const runBeta1 = randomUUID();
  const runBetaFail = randomUUID();
  const runBeta2 = randomUUID();
  const runGamma1 = randomUUID();
  const runGammaFail = randomUUID();
  const runDelta1 = randomUUID();

  const { error: runsErr } = await admin.from("runs").insert([
    {
      id: runAlpha1,
      paper_id: FIXTURE.paperReproId,
      job_id: randomUUID(),
      target_id: FIXTURE.firstOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 2,
      achieved_level: 2,
      stage: "reported",
      confidential: false,
      outcome: "working",
      closed_reason: "reported",
      created_at: "2026-10-15T10:00:00Z",
      closed_at: "2026-10-15T10:20:00Z",
    },
    {
      id: runAlpha2,
      paper_id: FIXTURE.paperReproId,
      job_id: randomUUID(),
      target_id: FIXTURE.firstOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 2,
      achieved_level: 2,
      stage: "reported",
      confidential: false,
      outcome: "working",
      closed_reason: "reported",
      created_at: "2026-11-25T10:00:00Z",
      closed_at: "2026-11-25T10:20:00Z",
    },
    {
      id: runBeta1,
      paper_id: FIXTURE.paperFixedId,
      job_id: randomUUID(),
      target_id: FIXTURE.firstOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 0,
      stage: "reported",
      confidential: false,
      outcome: "unrepairable",
      reason_code: "no_automatic_fix",
      closed_reason: "reported",
      created_at: "2026-10-10T10:00:00Z",
      closed_at: "2026-10-10T10:20:00Z",
    },
    {
      id: runBetaFail,
      paper_id: FIXTURE.paperFixedId,
      job_id: randomUUID(),
      target_id: FIXTURE.firstOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 1,
      stage: "building_environment",
      confidential: false,
      closed_reason: "check_failed",
      failed_at: "2026-11-01T10:00:00Z",
      failed_stage: "building_environment",
      created_at: "2026-11-01T09:50:00Z",
      closed_at: "2026-11-01T10:00:00Z",
    },
    {
      id: runBeta2,
      paper_id: FIXTURE.paperFixedId,
      job_id: randomUUID(),
      target_id: FIXTURE.firstOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 1,
      stage: "reported",
      confidential: false,
      outcome: "repaired",
      reason_code: "fix_tested",
      closed_reason: "reported",
      created_at: "2026-11-20T10:00:00Z",
      closed_at: "2026-11-20T10:30:00Z",
    },
    {
      id: runGamma1,
      paper_id: FIXTURE.paperUnrepFailedId,
      job_id: randomUUID(),
      target_id: FIXTURE.firstOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 0,
      stage: "reported",
      confidential: false,
      outcome: "unrepairable",
      reason_code: "no_automatic_fix",
      closed_reason: "reported",
      created_at: "2026-11-18T10:00:00Z",
      closed_at: "2026-11-18T10:25:00Z",
    },
    {
      id: runGammaFail,
      paper_id: FIXTURE.paperUnrepFailedId,
      job_id: randomUUID(),
      target_id: FIXTURE.firstOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 1,
      stage: "building_environment",
      confidential: false,
      closed_reason: "check_failed",
      failed_at: "2026-11-30T11:00:00Z",
      failed_stage: "building_environment",
      created_at: "2026-11-30T10:50:00Z",
      closed_at: "2026-11-30T11:00:00Z",
    },
    {
      id: runDelta1,
      paper_id: FIXTURE.paperUnavailableId,
      job_id: randomUUID(),
      target_id: FIXTURE.secondOwnerTargetId,
      run_type: "code_pulse",
      requested_level: 1,
      achieved_level: 0,
      stage: "reported",
      confidential: false,
      outcome: "data_missing",
      reason_code: "data_missing",
      closed_reason: "reported",
      created_at: "2026-11-12T10:00:00Z",
      closed_at: "2026-11-12T10:20:00Z",
    },
  ]);
  if (runsErr) throw new Error(`Seeding board runs failed: ${runsErr.message}`);

  const betaFindings = [
    syntheticFinding(runBeta2, "board-beta-f1", "Unpinned package version"),
    syntheticFinding(runBeta2, "board-beta-f2", "Relative data path adjustment"),
  ];
  const gammaFinding = syntheticFinding(runGamma1, "board-gamma-f1", "Removed library module");
  const deltaFinding = syntheticFinding(runDelta1, "board-delta-f1", "Missing archived dataset");

  const { error: reportsErr } = await admin.from("reports").insert([
    {
      id: randomUUID(),
      run_id: runAlpha1,
      paper_id: FIXTURE.paperReproId,
      run_type: "code_pulse",
      schema_version: 1,
      report: { schema_version: 1, findings: [] },
      overall_status: "working",
      reason_code: null,
      public_label: "Reproducible",
      achieved_level: 2,
      confidential: false,
      checked_at: "2026-10-15T10:20:00Z",
    },
    {
      id: randomUUID(),
      run_id: runAlpha2,
      paper_id: FIXTURE.paperReproId,
      run_type: "code_pulse",
      schema_version: 1,
      report: { schema_version: 1, findings: [] },
      overall_status: "working",
      reason_code: null,
      public_label: "Reproducible",
      achieved_level: 2,
      confidential: false,
      checked_at: "2026-11-25T10:20:00Z",
    },
    {
      id: randomUUID(),
      run_id: runBeta1,
      paper_id: FIXTURE.paperFixedId,
      run_type: "code_pulse",
      schema_version: 1,
      report: { schema_version: 1, findings: [syntheticFinding(runBeta1, "old-f", "Old stop")] },
      overall_status: "unrepairable",
      reason_code: "no_automatic_fix",
      public_label: "Not automatically repairable",
      achieved_level: 0,
      confidential: false,
      checked_at: "2026-10-10T10:20:00Z",
    },
    {
      id: randomUUID(),
      run_id: runBeta2,
      paper_id: FIXTURE.paperFixedId,
      run_type: "code_pulse",
      schema_version: 1,
      report: { schema_version: 1, findings: betaFindings },
      overall_status: "repairable",
      reason_code: "fix_tested",
      public_label: "Reproducible with a tested fix",
      achieved_level: 1,
      confidential: false,
      checked_at: "2026-11-20T10:30:00Z",
    },
    {
      id: randomUUID(),
      run_id: runGamma1,
      paper_id: FIXTURE.paperUnrepFailedId,
      run_type: "code_pulse",
      schema_version: 1,
      report: { schema_version: 1, findings: [gammaFinding] },
      overall_status: "unrepairable",
      reason_code: "no_automatic_fix",
      public_label: "Not automatically repairable",
      achieved_level: 0,
      confidential: false,
      checked_at: "2026-11-18T10:25:00Z",
    },
    {
      id: randomUUID(),
      run_id: runDelta1,
      paper_id: FIXTURE.paperUnavailableId,
      run_type: "code_pulse",
      schema_version: 1,
      report: { schema_version: 1, findings: [deltaFinding] },
      overall_status: "data_missing",
      reason_code: "data_missing",
      public_label: "Code or data unavailable",
      achieved_level: 0,
      confidential: false,
      checked_at: "2026-11-12T10:20:00Z",
    },
  ]);
  if (reportsErr) throw new Error(`Seeding board reports failed: ${reportsErr.message}`);

  const { error: findingsErr } = await admin
    .from("findings")
    .insert([...betaFindings, gammaFinding, deltaFinding]);
  if (findingsErr) throw new Error(`Seeding board findings failed: ${findingsErr.message}`);
}

test.describe("Covers web-panel R9: own pulse board, verbatim labels, pulse lines and filters", () => {
  test.beforeAll(async () => {
    await seedFixture();
  });

  test.afterAll(async () => {
    await cleanupFixture();
  });

  test("redirects signed-out visitors to /sign-in with return path (R2.6)", async ({ page }) => {
    await page.goto("/board");
    await expect(page).toHaveURL(/\/sign-in\?next=%2Fboard/);
  });

  test("renders own papers with verbatim labels, reason codes, pulse lines, open findings and failed-check note, never 'dead'", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));
    await page.goto("/board");

    await expect(page.getByRole("heading", { level: 1, name: "Your pulse board" })).toBeVisible();

    const rows = page.locator("table tbody tr");
    await expect(rows.first()).toBeVisible();
    const rowCount = await rows.count();
    expect(rowCount).toBeGreaterThanOrEqual(5);

    // Other user's paper and confidential submission must never appear on the board (R4, R16.4).
    const tableText = (await page.locator("table").textContent()) ?? "";
    expect(tableText).not.toContain(TITLES.otherUser);
    expect(tableText).not.toContain(TITLES.confidential);

    // Paper Alpha: Reproducible, level 2, 0 open findings, 2 beat checks.
    const alphaRow = rows.filter({ hasText: TITLES.repro });
    await expect(alphaRow).toHaveCount(1);
    await expect(alphaRow).toContainText("Reproducible");
    await expect(alphaRow).toContainText("0 open findings.");
    await expect(alphaRow).toContainText("Level 2");
    await expect(alphaRow).toContainText("2026-11-25");
    await expect(alphaRow.locator("svg[role='img']")).toHaveAttribute(
      "aria-label",
      /Last 2 checks.*Showing 2 of 12 places\./,
    );

    // Paper Beta: Reproducible with a tested fix, reason code, 2 open findings, flat + lift + beat.
    const betaRow = rows.filter({ hasText: TITLES.fixed });
    await expect(betaRow).toHaveCount(1);
    await expect(betaRow).toContainText("Reproducible with a tested fix");
    await expect(betaRow).toContainText("fix_tested");
    await expect(betaRow).toContainText("2 open findings.");
    await expect(betaRow.locator("svg[role='img']")).toHaveAttribute(
      "aria-label",
      /Last 3 checks.*1 check that did not finish.*Showing 3 of 12 places\./,
    );
    await expect(betaRow.locator("svg[role='img'] .trace-lift")).toHaveCount(1);
    await expect(betaRow.locator("svg[role='img'] .trace-beat")).toHaveCount(1);

    // Paper Gamma: Not automatically repairable + neutral failed-check note leaving label unchanged (R9.6).
    const gammaRow = rows.filter({ hasText: TITLES.unrepFailed });
    await expect(gammaRow).toHaveCount(1);
    await expect(gammaRow).toContainText("Not automatically repairable");
    await expect(gammaRow).toContainText("no_automatic_fix");
    await expect(gammaRow).toContainText("1 open finding.");
    await expect(gammaRow).toContainText("Last check failed on 2026-11-30.");

    // Paper Delta: Code or data unavailable, 1 open finding, never "dead" (R9.5).
    const deltaRow = rows.filter({ hasText: TITLES.unavailable });
    await expect(deltaRow).toHaveCount(1);
    await expect(deltaRow).toContainText("Code or data unavailable");
    await expect(deltaRow).toContainText("data_missing");
    await expect(deltaRow).toContainText("1 open finding.");

    // Paper Epsilon: Never checked -> "Not checked yet" and empty pulse line (R9.7).
    const epsilonRow = rows.filter({ hasText: TITLES.unchecked });
    await expect(epsilonRow).toHaveCount(1);
    await expect(epsilonRow).toContainText("Not checked yet");
    await expect(epsilonRow).toContainText("0 open findings.");
    await expect(epsilonRow).toContainText("No finished check yet");
    await expect(epsilonRow.locator("svg[role='img']")).toHaveAttribute("aria-label", "No checks yet.");

    // No status cell may ever contain the word "dead" (R9.5).
    for (let i = 0; i < rowCount; i += 1) {
      const statusText = (await rows.nth(i).locator("td").nth(1).textContent()) ?? "";
      expect(statusText).not.toMatch(/\bdead\b/i);
    }
  });

  test("filters rows by status, target, verification level and open findings (R9.4)", async ({
    context,
    page,
  }) => {
    await signInBrowser(context, seedUserOf("owner"));
    await page.goto("/board");

    const rows = page.locator("table tbody tr");
    await expect(rows.first()).toBeVisible();
    expect(await rows.count()).toBeGreaterThanOrEqual(5);

    // Filter by status label chip.
    const labelNav = page.getByRole("navigation", { name: "Filter by label" });
    await labelNav.getByRole("link", { name: /Reproducible with a tested fix/ }).click();
    await expect(page).toHaveURL(/label=reproducible_fixed/);
    await expect(page.locator("table")).toContainText(TITLES.fixed);
    await expect(page.locator("table")).not.toContainText(TITLES.repro);
    await expect(page.locator("table")).not.toContainText(TITLES.unrepFailed);
    await expect(page.locator("table")).not.toContainText(TITLES.unavailable);
    await expect(page.locator("table")).not.toContainText(TITLES.unchecked);

    // Reset back to full board and wait for the client-side navigation to clear the hidden label
    // input before submitting the target filter form (avoids submitting stale label=reproducible_fixed).
    const allPapersLink = labelNav.getByRole("link", { name: /All papers/ });
    await allPapersLink.click();
    await expect(page).toHaveURL(/\/board$/);
    await expect(allPapersLink).toHaveAttribute("aria-current", "true");
    await expect(page.locator('form[action="/board"] input[name="label"]')).toHaveCount(0);

    await page.getByLabel("Target", { exact: true }).selectOption(FIXTURE.secondOwnerTargetId);
    await page.getByRole("button", { name: "Apply filters" }).click();
    await expect(page).toHaveURL(new RegExp(`target=${FIXTURE.secondOwnerTargetId}`));
    await expect(rows).toHaveCount(2);
    await expect(page.locator("table")).toContainText(TITLES.unavailable);
    await expect(page.locator("table")).toContainText(TITLES.unchecked);

    // Filter by target + verification level (Level 2 inside target 1 -> exact count = 1).
    const resetLink = page.getByRole("link", { name: "Reset filters" });
    await resetLink.click();
    await expect(page).toHaveURL(/\/board$/);
    await expect(resetLink).toHaveCount(0);

    await page.getByLabel("Target", { exact: true }).selectOption(FIXTURE.firstOwnerTargetId);
    await page.getByLabel("Verification level", { exact: true }).selectOption("2");
    await page.getByRole("button", { name: "Apply filters" }).click();
    await expect(page).toHaveURL(new RegExp(`target=${FIXTURE.firstOwnerTargetId}.*level=2`));
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText(TITLES.repro);

    // Filter by open findings inside target 1 (Has open findings -> Beta, Gamma; No open findings -> Alpha).
    await page.getByLabel("Verification level", { exact: true }).selectOption("all");
    await page.getByLabel("Open findings", { exact: true }).selectOption("open");
    await page.getByRole("button", { name: "Apply filters" }).click();
    await expect(page).toHaveURL(/findings=open/);
    await expect(rows).toHaveCount(2);
    await expect(page.locator("table")).toContainText(TITLES.fixed);
    await expect(page.locator("table")).toContainText(TITLES.unrepFailed);
    await expect(page.locator("table")).not.toContainText(TITLES.repro);

    await page.getByLabel("Open findings", { exact: true }).selectOption("none");
    await page.getByRole("button", { name: "Apply filters" }).click();
    await expect(page).toHaveURL(/findings=none/);
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText(TITLES.repro);
  });
});
