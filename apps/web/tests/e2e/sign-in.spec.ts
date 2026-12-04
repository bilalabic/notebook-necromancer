import { randomUUID } from "node:crypto";

import { expect, test } from "@playwright/test";

import {
  adminClient,
  e2eEnv,
  linksIn,
  waitForMail,
} from "./helpers";
import { seedUserOf } from "./seed";

function hasAuthCookie(cookies: readonly { name: string }[]): boolean {
  return cookies.some((cookie) => /^sb-.*-auth-token(\.\d+)?$/.test(cookie.name));
}

test.describe("Covers web-panel R2: sign-in page, OAuth redirects and email links", () => {
  test("sign-in page renders all four sign-in buttons inside the viewport", async ({ page }) => {
    for (const viewport of [
      { width: 1440, height: 900 },
      { width: 768, height: 1024 },
    ]) {
      await page.setViewportSize(viewport);
      await page.goto("/sign-in");

      await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();

      const buttons = [
        page.getByRole("button", { name: /ORCID/i }),
        page.getByRole("button", { name: /GitHub/i }),
        page.getByRole("button", { name: /Google/i }),
        page.getByRole("button", { name: /email link/i }),
      ];

      for (const button of buttons) {
        await expect(button).toBeVisible();
        const box = await button.boundingBox();
        expect(box).not.toBeNull();
        expect(box!.y + box!.height).toBeLessThanOrEqual(viewport.height);
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x + box!.width).toBeLessThanOrEqual(viewport.width);
      }

      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(0);
    }
  });

  test("GitHub and Google buttons redirect to the provider authorize URLs (R2.1, R2.2)", async ({
    page,
  }) => {
    const supabaseOrigin = e2eEnv().supabaseUrl;

    for (const provider of [
      { label: /GitHub/i, slug: "github", externalHost: "github.com" },
      { label: /Google/i, slug: "google", externalHost: "accounts.google.com" },
    ]) {
      let authorizeRequestUrl: URL | null = null;
      let providerAuthorizeUrl: URL | null = null;

      // Playwright's `page.route()` does not intercept subsequent server-side 302 redirect hops.
      // Fetch the local Supabase `/auth/v1/authorize` response with `maxRedirects: 0` so we inspect
      // the real 302 `Location` to GitHub/Google without hitting live external OAuth servers.
      await page.route(`${supabaseOrigin}/auth/v1/authorize**`, async (route) => {
        authorizeRequestUrl = new URL(route.request().url());
        const upstream = await route.fetch({ maxRedirects: 0 });
        const location = upstream.headers()["location"];
        if (location) {
          providerAuthorizeUrl = new URL(location);
        }
        await route.fulfill({
          status: 200,
          contentType: "text/html",
          body: `<html><body><p id="oauth-stub">Captured ${provider.slug} authorize</p></body></html>`,
        });
      });

      await page.goto("/sign-in");
      await page.getByRole("button", { name: provider.label }).click();
      await expect(page.locator("#oauth-stub")).toHaveText(`Captured ${provider.slug} authorize`);

      expect(authorizeRequestUrl).not.toBeNull();
      expect(authorizeRequestUrl!.searchParams.get("provider")).toBe(provider.slug);
      expect(authorizeRequestUrl!.searchParams.get("redirect_to")).toMatch(/\/auth\/callback$/);

      expect(providerAuthorizeUrl).not.toBeNull();
      expect(providerAuthorizeUrl!.hostname).toBe(provider.externalHost);
      expect(providerAuthorizeUrl!.searchParams.get("client_id")).toBeTruthy();

      await page.unrouteAll({ behavior: "ignoreErrors" });
    }
  });

  test("email link creates a session and a public.users row, and reusing it shows expired (R2.2, R2.5)", async ({
    browser,
    page,
  }) => {
    const admin = adminClient();
    const email = `signin-${randomUUID()}@seed.example.test`;
    let createdUserId: string | null = null;

    try {
      await page.goto("/sign-in");

      await page.getByLabel("Email address").fill(email);
      await page.getByRole("button", { name: /email link/i }).click();
      await expect(page.getByText("Check your email")).toBeVisible();

      const mail = await waitForMail(email);
      const links = linksIn(mail);
      expect(links.length).toBeGreaterThan(0);
      const verifyLink = links[0];

      await page.goto(verifyLink);
      await page.waitForURL(/\/explore(?:\?|$)/);

      const cookies = await page.context().cookies();
      expect(hasAuthCookie(cookies)).toBe(true);

      const listed = await admin.auth.admin.listUsers({ page: 1, perPage: 1000 });
      expect(listed.error).toBeNull();
      const authUser = listed.data.users.find((candidate) => candidate.email === email);
      expect(authUser).toBeDefined();
      createdUserId = authUser!.id;

      const userRow = await admin
        .from("users")
        .select("id, sign_in_method, is_operator")
        .eq("id", createdUserId)
        .single();
      expect(userRow.error).toBeNull();
      expect(userRow.data).toEqual({
        id: createdUserId,
        sign_in_method: "email",
        is_operator: false,
      });

      // Reusing the one-time link in a clean context shows "This link has expired" and creates no session.
      const freshContext = await browser.newContext();
      try {
        const freshPage = await freshContext.newPage();
        await freshPage.goto(verifyLink);
        await freshPage.waitForURL(/\/sign-in\?error=expired/);
        await expect(freshPage.getByText("This link has expired")).toBeVisible();
        expect(hasAuthCookie(await freshContext.cookies())).toBe(false);
      } finally {
        await freshContext.close();
      }
    } finally {
      if (createdUserId) {
        await admin.from("users").delete().eq("id", createdUserId);
        await admin.auth.admin.deleteUser(createdUserId);
      }
    }
  });

  test("confirm route verifies token_hash with verifyOtp and rejects reused or invalid tokens (R2.5, R2.6)", async ({
    browser,
    page,
  }) => {
    const admin = adminClient();
    const user = seedUserOf("other");

    const generated = await admin.auth.admin.generateLink({
      type: "magiclink",
      email: user.email,
    });
    expect(generated.error).toBeNull();
    const hashedToken = generated.data.properties?.hashed_token;
    expect(hashedToken).toBeTruthy();

    const confirmUrl = `/auth/confirm?token_hash=${encodeURIComponent(hashedToken!)}&type=email&next=${encodeURIComponent("/targets/new")}`;
    await page.goto(confirmUrl);
    await page.waitForURL(/\/targets\/new(?:\?|$)/);
    expect(hasAuthCookie(await page.context().cookies())).toBe(true);

    // Reusing the same token_hash must fail with "This link has expired" and create no session.
    const reuseContext = await browser.newContext();
    try {
      const reusePage = await reuseContext.newPage();
      await reusePage.goto(confirmUrl);
      await reusePage.waitForURL(/\/sign-in\?error=expired/);
      await expect(reusePage.getByText("This link has expired")).toBeVisible();
      expect(hasAuthCookie(await reuseContext.cookies())).toBe(false);
    } finally {
      await reuseContext.close();
    }

    // A fabricated token_hash is also rejected with no session.
    const badContext = await browser.newContext();
    try {
      const badPage = await badContext.newPage();
      await badPage.goto("/auth/confirm?token_hash=expired-synthetic-token&type=email");
      await badPage.waitForURL(/\/sign-in\?error=expired/);
      await expect(badPage.getByText("This link has expired")).toBeVisible();
      expect(hasAuthCookie(await badContext.cookies())).toBe(false);
    } finally {
      await badContext.close();
    }
  });

  test("sign-in returns to the requested next path and rejects external redirect targets (R2.6)", async ({
    browser,
    page,
  }) => {
    const admin = adminClient();
    // Use two distinct synthetic addresses so consecutive OTP sends never hit GoTrue's per-address
    // max_frequency limit and never interfere with parallel ORCID Mailpit assertions on seeded users.
    const validNextEmail = `signin-next-${randomUUID()}@seed.example.test`;
    const externalNextEmail = `signin-safe-${randomUUID()}@seed.example.test`;
    const requestedPath = "/targets/new?query=10.5555%2Fsynthetic-return";

    try {
      await page.goto(`/sign-in?next=${encodeURIComponent(requestedPath)}`);
      await page.getByLabel("Email address").fill(validNextEmail);
      await page.getByRole("button", { name: /email link/i }).click();
      await expect(page.getByText("Check your email")).toBeVisible();

      const mail = await waitForMail(validNextEmail);
      await page.goto(linksIn(mail)[0]);
      await page.waitForURL(
        (url) =>
          url.pathname === "/targets/new" &&
          url.searchParams.get("query") === "10.5555/synthetic-return",
      );
      expect(hasAuthCookie(await page.context().cookies())).toBe(true);

      // External next targets must be ignored and fall back to /explore.
      const safeContext = await browser.newContext();
      try {
        const safePage = await safeContext.newPage();
        await safePage.goto(`/sign-in?next=${encodeURIComponent("https://evil.example/phish")}`);
        await safePage.getByLabel("Email address").fill(externalNextEmail);
        await safePage.getByRole("button", { name: /email link/i }).click();
        await expect(safePage.getByText("Check your email")).toBeVisible();

        const secondMail = await waitForMail(externalNextEmail);
        await safePage.goto(linksIn(secondMail)[0]);
        await safePage.waitForURL(/\/explore(?:\?|$)/);
        expect(new URL(safePage.url()).hostname).not.toBe("evil.example");
      } finally {
        await safeContext.close();
      }
    } finally {
      const listed = await admin.auth.admin.listUsers({ page: 1, perPage: 1000 });
      if (!listed.error) {
        for (const email of [validNextEmail, externalNextEmail]) {
          const found = listed.data.users.find((candidate) => candidate.email === email);
          if (found) {
            await admin.from("users").delete().eq("id", found.id);
            await admin.auth.admin.deleteUser(found.id);
          }
        }
      }
    }
  });

  test("callback without a valid code and ORCID error query render alerts without creating a session", async ({
    page,
  }) => {
    await page.goto("/auth/callback?error=access_denied");
    await page.waitForURL(/\/sign-in\?error=oauth_failed/);
    await expect(page.getByText("Sign-in failed")).toBeVisible();
    expect(hasAuthCookie(await page.context().cookies())).toBe(false);

    await page.goto("/sign-in?error=orcid_failed");
    await expect(page.getByText("ORCID sign-in failed")).toBeVisible();
    expect(hasAuthCookie(await page.context().cookies())).toBe(false);
  });

  test("password sign-in is collapsed by default, rejects wrong credentials neutrally, and redirects to /board by default (R2.2, R2.6)", async ({
    page,
  }) => {
    const user = seedUserOf("other");

    await page.goto("/sign-in");

    const details = page.locator("details", { hasText: "Sign in with password" });
    const summary = details.locator("summary");
    await expect(summary).toBeVisible();
    await expect(summary).toHaveText("Sign in with password");
    expect(await details.evaluate((el: HTMLDetailsElement) => el.open)).toBe(false);

    await expect(page.getByLabel("Account email")).toBeHidden();
    await expect(page.getByLabel("Password")).toBeHidden();
    await expect(page.locator("main").getByRole("alert")).toHaveCount(0);

    // Expanding reveals email and password inputs plus submit button.
    await summary.click();
    expect(await details.evaluate((el: HTMLDetailsElement) => el.open)).toBe(true);

    const emailInput = page.getByLabel("Account email");
    const passwordInput = page.getByLabel("Password");
    const submitButton = details.getByRole("button", { name: "Sign in", exact: true });
    await expect(emailInput).toBeVisible();
    await expect(passwordInput).toBeVisible();
    await expect(submitButton).toBeVisible();

    // Empty submission shows neutral error without creating a session.
    await submitButton.click();
    await expect(details.getByRole("alert")).toContainText("Invalid email or password.");
    expect(hasAuthCookie(await page.context().cookies())).toBe(false);

    // Wrong password for an existing account shows the same neutral error and creates no session.
    await emailInput.fill(user.email);
    await passwordInput.fill("wrong-synthetic-password-0000");
    await expect(details.getByRole("alert")).toHaveCount(0);
    await submitButton.click();
    await expect(details.getByRole("alert")).toContainText("Invalid email or password.");
    expect(hasAuthCookie(await page.context().cookies())).toBe(false);

    // Valid password signs in and redirects to /board by default.
    await passwordInput.fill(user.password);
    await submitButton.click();
    await page.waitForURL(/\/board(?:\?|$)/);
    expect(hasAuthCookie(await page.context().cookies())).toBe(true);
    await expect(page.getByRole("heading", { level: 1, name: "Your pulse board" })).toBeVisible();
  });

  test("password sign-in respects safe next path and rejects unsafe external next targets (R2.6)", async ({
    browser,
  }) => {
    const user = seedUserOf("other");
    const requestedPath = "/targets/new?query=10.5555%2Fpassword-return";

    const nextContext = await browser.newContext();
    try {
      const nextPage = await nextContext.newPage();
      await nextPage.goto(`/sign-in?next=${encodeURIComponent(requestedPath)}`);
      const details = nextPage.locator("details", { hasText: "Sign in with password" });
      await details.locator("summary").click();
      await nextPage.getByLabel("Account email").fill(user.email);
      await nextPage.getByLabel("Password").fill(user.password);
      await details.getByRole("button", { name: "Sign in", exact: true }).click();

      await nextPage.waitForURL(
        (url) =>
          url.pathname === "/targets/new" &&
          url.searchParams.get("query") === "10.5555/password-return",
      );
      expect(hasAuthCookie(await nextContext.cookies())).toBe(true);
    } finally {
      await nextContext.close();
    }

    const unsafeContext = await browser.newContext();
    try {
      const unsafePage = await unsafeContext.newPage();
      await unsafePage.goto(`/sign-in?next=${encodeURIComponent("https://evil.example/phish")}`);
      const details = unsafePage.locator("details", { hasText: "Sign in with password" });
      await details.locator("summary").click();
      await unsafePage.getByLabel("Account email").fill(user.email);
      await unsafePage.getByLabel("Password").fill(user.password);
      await details.getByRole("button", { name: "Sign in", exact: true }).click();

      await unsafePage.waitForURL(/\/board(?:\?|$)/);
      expect(new URL(unsafePage.url()).hostname).not.toBe("evil.example");
      expect(hasAuthCookie(await unsafeContext.cookies())).toBe(true);
    } finally {
      await unsafeContext.close();
    }
  });
});
