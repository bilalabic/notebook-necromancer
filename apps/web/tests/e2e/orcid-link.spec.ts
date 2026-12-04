import { expect, test } from "@playwright/test";

import { DEFAULT_FAKE_ORCID_ID } from "./fakes/orcid-server";
import {
  adminClient,
  configureFakeOrcid,
  resetFakeOrcid,
  signInAs,
  signInBrowser,
} from "./helpers";
import { SEED_OWNER_ORCID, seedUserOf } from "./seed";

test.describe("Covers web-panel R3: ORCID linking in account settings", () => {
  test.describe.configure({ mode: "serial" });

  test.afterEach(async () => {
    await resetFakeOrcid();
  });

  test("signed-out visitors are redirected to sign-in with return path (R2.6, R3.1)", async ({
    page,
  }) => {
    await page.goto("/settings/account");
    await page.waitForURL((url) => url.pathname === "/sign-in");
    const redirected = new URL(page.url());
    expect(redirected.pathname).toBe("/sign-in");
    expect(redirected.searchParams.get("next")).toBe("/settings/account");

    await page.goto("/auth/orcid/start?mode=link");
    await page.waitForURL((url) => url.pathname === "/sign-in");
    const linkRedirect = new URL(page.url());
    expect(linkRedirect.pathname).toBe("/sign-in");
    expect(linkRedirect.searchParams.get("next")).toBe("/settings/account");
  });

  test("linking stores the verified ORCID via the admin client and offers a prefilled Person target (R3.1, R3.4)", async ({
    page,
    context,
  }) => {
    const other = seedUserOf("other");
    const admin = adminClient();
    const linkedOrcid = DEFAULT_FAKE_ORCID_ID;

    // Ensure a clean starting state for `other`.
    await admin.from("users").update({ orcid: null }).eq("id", other.id);
    await admin
      .from("targets")
      .delete()
      .eq("owner_id", other.id)
      .eq("type", "person")
      .eq("identifier", linkedOrcid);

    try {
      await signInBrowser(context, other);
      await configureFakeOrcid({ orcid: linkedOrcid, name: "Synthetic Other Researcher" });

      await page.goto("/settings/account");
      await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
      await expect(page.getByText("Not linked")).toBeVisible();

      const linkButton = page.getByRole("link", { name: "Link ORCID iD" });
      await expect(linkButton).toBeVisible();
      await expect(linkButton).toHaveAttribute(
        "href",
        "/auth/orcid/start?mode=link&next=%2Fsettings%2Faccount",
      );

      await linkButton.click();
      await page.waitForURL("**/settings/account");

      const afterUrl = new URL(page.url());
      expect(afterUrl.pathname).toBe("/settings/account");
      expect(afterUrl.searchParams.get("error")).toBeNull();
      await expect(page.getByText(linkedOrcid)).toBeVisible();

      // Verified ORCID was stored by the server-side admin client; sign_in_method is preserved.
      const { data: userRow, error: userError } = await admin
        .from("users")
        .select("orcid, sign_in_method")
        .eq("id", other.id)
        .single();
      expect(userError).toBeNull();
      expect(userRow).toEqual({ orcid: linkedOrcid, sign_in_method: "email" });

      // Direct authenticated updates to users.orcid stay refused (R10.10).
      const { client: authed } = await signInAs(other);
      const directWrite = await authed
        .from("users")
        .update({ orcid: "0000-0001-9000-001X" })
        .eq("id", other.id);
      expect(directWrite.error?.code).toBe("42501");

      // With no Person target for the linked ORCID, account settings offers a prefilled handoff (R3.4).
      const addPersonLink = page.getByRole("link", { name: "Add Person target" });
      await expect(addPersonLink).toBeVisible();
      await expect(addPersonLink).toHaveAttribute(
        "href",
        `/targets/new?type=person&q=${encodeURIComponent(linkedOrcid)}`,
      );

      // Opening the add-target page directly also offers the prefilled Person target (R3.4).
      await page.goto("/targets/new");
      await expect(page.getByText("Monitor your linked ORCID iD")).toBeVisible();
      const prefillLink = page.getByRole("link", { name: "Prefill Person target" });
      await expect(prefillLink).toHaveAttribute(
        "href",
        `/targets/new?type=person&q=${encodeURIComponent(linkedOrcid)}`,
      );

      await prefillLink.click();
      await page.waitForURL(`**/targets/new?type=person&q=${encodeURIComponent(linkedOrcid)}`);
      await expect(page.getByRole("tab", { name: "Person" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      await expect(page.locator('input[name="query"]')).toHaveValue(linkedOrcid);

      // Once a Person target exists for that ORCID, account settings no longer offers to add it.
      const { data: insertedTarget, error: insertError } = await admin
        .from("targets")
        .insert({
          owner_id: other.id,
          type: "person",
          identifier: linkedOrcid,
        })
        .select("id")
        .single();
      expect(insertError).toBeNull();

      await page.goto("/settings/account");
      await expect(page.getByRole("link", { name: "Add Person target" })).toHaveCount(0);
      await expect(page.getByRole("link", { name: "View Person target" })).toHaveAttribute(
        "href",
        `/targets/${insertedTarget!.id}`,
      );
    } finally {
      await admin
        .from("targets")
        .delete()
        .eq("owner_id", other.id)
        .eq("type", "person")
        .eq("identifier", linkedOrcid);
      await admin.from("users").update({ orcid: null }).eq("id", other.id);
    }
  });

  test("an ORCID iD already linked to another account is refused and leaves both accounts unchanged (R3.2, R3.3)", async ({
    page,
    context,
  }) => {
    const owner = seedUserOf("owner");
    const other = seedUserOf("other");
    const admin = adminClient();

    await admin.from("users").update({ orcid: null }).eq("id", other.id);

    await signInBrowser(context, other);
    await configureFakeOrcid({ orcid: SEED_OWNER_ORCID, name: "Synthetic Owner" });

    await page.goto("/settings/account");
    await page.getByRole("link", { name: "Link ORCID iD" }).click();
    await page.waitForURL("**/settings/account?error=orcid_conflict");

    await expect(
      page.getByText("This ORCID iD is linked to another account"),
    ).toBeVisible();

    // Neither account changed.
    const { data: ownerRow } = await admin
      .from("users")
      .select("orcid, sign_in_method")
      .eq("id", owner.id)
      .single();
    expect(ownerRow).toEqual({ orcid: SEED_OWNER_ORCID, sign_in_method: "email" });

    const { data: otherRow } = await admin
      .from("users")
      .select("orcid, sign_in_method")
      .eq("id", other.id)
      .single();
    expect(otherRow).toEqual({ orcid: null, sign_in_method: "email" });

    // Database unique constraint independently enforces one account per ORCID iD (R3.3).
    const dupAttempt = await admin
      .from("users")
      .update({ orcid: SEED_OWNER_ORCID })
      .eq("id", other.id);
    expect(dupAttempt.error?.code).toBe("23505");
  });

  test("a failed ORCID verification shows an error notice and leaves the account unchanged (R3.1)", async ({
    page,
    context,
  }) => {
    const other = seedUserOf("other");
    const admin = adminClient();

    await admin.from("users").update({ orcid: null }).eq("id", other.id);
    await signInBrowser(context, other);
    await configureFakeOrcid({ tokenError: true });

    await page.goto("/settings/account");
    await page.getByRole("link", { name: "Link ORCID iD" }).click();
    await page.waitForURL("**/settings/account?error=orcid_failed");

    await expect(page.getByText("Could not link ORCID")).toBeVisible();

    const { data: otherRow } = await admin
      .from("users")
      .select("orcid")
      .eq("id", other.id)
      .single();
    expect(otherRow).toEqual({ orcid: null });
  });
});
