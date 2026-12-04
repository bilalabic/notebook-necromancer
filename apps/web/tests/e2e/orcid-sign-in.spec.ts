import { expect, test, type BrowserContext } from "@playwright/test";

import { DEFAULT_FAKE_ORCID_ID, type FakeOrcidRequest } from "./fakes/orcid-server";
import {
  adminClient,
  anonClient,
  clearMailbox,
  configureFakeOrcid,
  e2eEnv,
  mailsTo,
  resetFakeOrcid,
} from "./helpers";
import { SEED_OWNER_ORCID, seedUserOf } from "./seed";

type ParsedAuthSession = {
  access_token: string;
  user?: { id: string; email?: string };
};

/** Decode the @supabase/ssr session cookie(s) from a Playwright browser context, if present. */
async function readSessionFromCookies(context: BrowserContext): Promise<ParsedAuthSession | null> {
  const cookies = (await context.cookies()).filter((cookie) =>
    /^sb-.*-auth-token(\.\d+)?$/.test(cookie.name),
  );
  if (cookies.length === 0) return null;

  const joined = cookies
    .toSorted((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }))
    .map((cookie) => decodeURIComponent(cookie.value))
    .join("");

  const rawJson = joined.startsWith("base64-")
    ? Buffer.from(joined.slice("base64-".length), "base64url").toString("utf8")
    : joined;
  return JSON.parse(rawJson) as ParsedAuthSession;
}

async function fakeOrcidRequests(): Promise<FakeOrcidRequest[]> {
  const response = await fetch(`${e2eEnv().orcidBaseUrl}/__fake/requests`);
  if (!response.ok) throw new Error(`Reading fake ORCID requests failed: ${response.status}`);
  return (await response.json()) as FakeOrcidRequest[];
}

async function deleteAccountByOrcid(orcid: string): Promise<void> {
  const admin = adminClient();
  const { data } = await admin.from("users").select("id").eq("orcid", orcid).maybeSingle();
  if (data?.id) {
    await admin.auth.admin.deleteUser(data.id as string);
    return;
  }
  const placeholderEmail = `orcid-${orcid.toLowerCase()}@orcid.invalid`;
  const { data: listData } = await admin.auth.admin.listUsers({ page: 1, perPage: 1000 });
  const stale = listData?.users.find((user) => user.email === placeholderEmail);
  if (stale) {
    await admin.auth.admin.deleteUser(stale.id);
  }
}

test.describe("Covers web-panel R2: ORCID sign-in flow against the fake ORCID server", () => {
  test.describe.configure({ mode: "serial" });

  test.afterEach(async () => {
    await resetFakeOrcid();
  });

  test("a linked ORCID iD signs in to its existing account and returns to next (R2.3, R2.6, R2.7)", async ({
    page,
    context,
  }) => {
    const owner = seedUserOf("owner");
    await clearMailbox();
    await configureFakeOrcid({ orcid: SEED_OWNER_ORCID, name: "Synthetic Owner" });

    const seenUrls: string[] = [];
    const seenLocations: string[] = [];
    page.on("response", (response) => {
      seenUrls.push(response.url());
      const location = response.headers()["location"];
      if (location) seenLocations.push(location);
    });

    await page.goto("/auth/orcid/start?next=%2Ftargets%2Fnew");

    const finalUrl = new URL(page.url());
    expect(finalUrl.pathname).toBe("/targets/new");

    const session = await readSessionFromCookies(context);
    expect(session).not.toBeNull();
    expect(session!.access_token).not.toBe("");

    const verified = await anonClient().auth.getUser(session!.access_token);
    expect(verified.error).toBeNull();
    expect(verified.data.user?.id).toBe(owner.id);
    expect(verified.data.user?.email).toBe(owner.email);

    // State cookie is consumed and cleared after callback.
    const remainingState = (await context.cookies()).find(
      (cookie) => cookie.name === "necro_orcid_state",
    );
    expect(remainingState).toBeUndefined();

    // Existing account keeps its original sign_in_method and verified ORCID.
    const { data: userRow, error: userError } = await adminClient()
      .from("users")
      .select("id, orcid, sign_in_method")
      .eq("id", owner.id)
      .single();
    expect(userError).toBeNull();
    expect(userRow).toEqual({
      id: owner.id,
      orcid: SEED_OWNER_ORCID,
      sign_in_method: "email",
    });

    // Server-side OAuth round trip: authorize never carries client_secret; token POST does.
    const orcidRequests = await fakeOrcidRequests();
    const authorizeReq = orcidRequests.find(
      (req) => req.method === "GET" && req.path === "/oauth/authorize",
    );
    const tokenReq = orcidRequests.find(
      (req) => req.method === "POST" && req.path === "/oauth/token",
    );
    expect(authorizeReq).toBeDefined();
    expect(authorizeReq!.query.scope).toBe("/authenticate");
    expect(authorizeReq!.query.response_type).toBe("code");
    expect(authorizeReq!.query.redirect_uri).toBe(`${e2eEnv().siteUrl}/auth/orcid/callback`);
    expect(authorizeReq!.query.state).toBeTruthy();
    expect(authorizeReq!.query.client_secret).toBeUndefined();

    expect(tokenReq).toBeDefined();
    expect(tokenReq!.form.grant_type).toBe("authorization_code");
    expect(tokenReq!.form.redirect_uri).toBe(`${e2eEnv().siteUrl}/auth/orcid/callback`);
    expect(tokenReq!.form.code).toBeTruthy();
    expect(tokenReq!.form.client_secret).toBeTruthy();

    // The ORCID client secret must never appear in browser-visible URLs, redirects or cookies.
    const secret = process.env.ORCID_CLIENT_SECRET;
    if (secret && secret.length >= 6) {
      const browserStrings = [
        ...seenUrls,
        ...seenLocations,
        ...(await context.cookies()).map((cookie) => `${cookie.name}=${cookie.value}`),
      ];
      for (const value of browserStrings) {
        expect(value).not.toContain(secret);
      }
    }

    // No email is sent when issuing an ORCID session via admin generateLink + verifyOtp.
    expect(await mailsTo(owner.email)).toEqual([]);
  });

  test("an unlinked ORCID iD creates an account with verified ORCID and no email sent (R2.4, R2.7)", async ({
    browser,
    page,
    context,
  }) => {
    const newOrcid = DEFAULT_FAKE_ORCID_ID;
    const expectedEmail = `orcid-${newOrcid.toLowerCase()}@orcid.invalid`;
    await deleteAccountByOrcid(newOrcid);
    await clearMailbox();
    await configureFakeOrcid({ orcid: newOrcid, name: "Synthetic New Researcher" });

    try {
      await page.goto("/auth/orcid/start");

      const finalUrl = new URL(page.url());
      expect(finalUrl.pathname).toBe("/explore");

      const session = await readSessionFromCookies(context);
      expect(session).not.toBeNull();
      const verified = await anonClient().auth.getUser(session!.access_token);
      expect(verified.error).toBeNull();
      const createdId = verified.data.user?.id;
      expect(createdId).toBeTruthy();

      const admin = adminClient();
      const { data: userRow, error: rowError } = await admin
        .from("users")
        .select("id, orcid, sign_in_method, is_operator")
        .eq("orcid", newOrcid)
        .single();
      expect(rowError).toBeNull();
      expect(userRow).toEqual({
        id: createdId,
        orcid: newOrcid,
        sign_in_method: "orcid",
        is_operator: false,
      });

      const { data: authUser, error: authError } = await admin.auth.admin.getUserById(createdId!);
      expect(authError).toBeNull();
      expect(authUser.user?.email).toBe(expectedEmail);

      // Placeholder .invalid address never receives mail.
      expect(await mailsTo(expectedEmail)).toEqual([]);

      // Signing in again from a fresh context reuses the same account rather than duplicating it.
      const secondContext = await browser.newContext();
      try {
        const secondPage = await secondContext.newPage();
        await secondPage.goto("/auth/orcid/start");
        const secondSession = await readSessionFromCookies(secondContext);
        expect(secondSession).not.toBeNull();
        const secondVerified = await anonClient().auth.getUser(secondSession!.access_token);
        expect(secondVerified.error).toBeNull();
        expect(secondVerified.data.user?.id).toBe(createdId);
      } finally {
        await secondContext.close();
      }
    } finally {
      await deleteAccountByOrcid(newOrcid);
    }
  });

  test("start sets an HttpOnly 10-minute state cookie and ignores external next URLs (R2.7)", async ({
    page,
    context,
  }) => {
    const startResponse = await fetch(`${e2eEnv().siteUrl}/auth/orcid/start`, {
      redirect: "manual",
    });
    expect([302, 307]).toContain(startResponse.status);
    expect(startResponse.headers.get("cache-control")).toContain("no-store");

    const location = new URL(startResponse.headers.get("location") ?? "");
    expect(location.origin).toBe(new URL(e2eEnv().orcidBaseUrl).origin);
    expect(location.pathname).toBe("/oauth/authorize");
    expect(location.searchParams.get("scope")).toBe("/authenticate");
    expect(location.searchParams.get("response_type")).toBe("code");
    expect(location.searchParams.get("state")).toBeTruthy();

    const setCookie = startResponse.headers.get("set-cookie") ?? "";
    expect(setCookie).toContain("necro_orcid_state=");
    expect(setCookie.toLowerCase()).toContain("httponly");
    expect(setCookie.toLowerCase()).toContain("samesite=lax");
    expect(setCookie.toLowerCase()).toContain("max-age=600");

    // External / protocol-relative next values fall back to /explore instead of open-redirecting.
    await configureFakeOrcid({ orcid: SEED_OWNER_ORCID });
    await page.goto("/auth/orcid/start?next=%2F%2Fevil.example%2Fphish");
    const finalUrl = new URL(page.url());
    expect(finalUrl.origin).toBe(new URL(e2eEnv().siteUrl).origin);
    expect(finalUrl.pathname).toBe("/explore");
    expect(await readSessionFromCookies(context)).not.toBeNull();
  });

  test("state mismatch is refused with no session (R2.7)", async ({ page, context }) => {
    // Missing state cookie.
    await page.goto("/auth/orcid/callback?code=fake-code&state=missing-cookie-state");
    expect(new URL(page.url()).pathname).toBe("/sign-in");
    expect(new URL(page.url()).searchParams.get("error")).toBe("orcid_failed");
    await expect(page.getByText("ORCID sign-in failed")).toBeVisible();
    expect(await readSessionFromCookies(context)).toBeNull();

    // Valid state cookie present, but callback receives a different state query parameter.
    // Use `page.request` with `maxRedirects: 0` (shares context cookies) so we stop at the 307
    // redirect from `/auth/orcid/start` instead of letting Chromium follow through the fake ORCID
    // server to `/auth/orcid/callback` and consume the cookie.
    const startResponse = await page.request.get("/auth/orcid/start", { maxRedirects: 0 });
    expect([302, 307]).toContain(startResponse.status());

    const stateCookie = (await context.cookies()).find(
      (cookie) => cookie.name === "necro_orcid_state",
    );
    expect(stateCookie).toBeDefined();
    expect(stateCookie!.httpOnly).toBe(true);

    await page.goto("/auth/orcid/callback?code=fake-code&state=tampered-state");
    expect(new URL(page.url()).pathname).toBe("/sign-in");
    expect(new URL(page.url()).searchParams.get("error")).toBe("orcid_failed");
    await expect(page.getByText("ORCID sign-in failed")).toBeVisible();
    expect(await readSessionFromCookies(context)).toBeNull();

    const clearedCookie = (await context.cookies()).find(
      (cookie) => cookie.name === "necro_orcid_state",
    );
    expect(clearedCookie).toBeUndefined();

    // State mismatch must abort before exchanging any code at /oauth/token.
    const tokenRequests = (await fakeOrcidRequests()).filter((req) => req.path === "/oauth/token");
    expect(tokenRequests).toEqual([]);
  });

  test("token errors, denied authorization and malformed ORCID iDs fail cleanly with no session (R2.7)", async ({
    page,
    context,
  }) => {
    await configureFakeOrcid({ tokenError: true });
    await page.goto("/auth/orcid/start");
    expect(new URL(page.url()).pathname).toBe("/sign-in");
    expect(new URL(page.url()).searchParams.get("error")).toBe("orcid_failed");
    await expect(page.getByText("ORCID sign-in failed")).toBeVisible();
    expect(await readSessionFromCookies(context)).toBeNull();

    await configureFakeOrcid({ tokenError: false, authorizeError: "access_denied" });
    await page.goto("/auth/orcid/start");
    expect(new URL(page.url()).pathname).toBe("/sign-in");
    expect(new URL(page.url()).searchParams.get("error")).toBe("orcid_failed");
    await expect(page.getByText("ORCID sign-in failed")).toBeVisible();
    expect(await readSessionFromCookies(context)).toBeNull();

    // Bad ISO 7064 11,2 check digit from the upstream token response is rejected.
    await configureFakeOrcid({
      tokenError: false,
      authorizeError: null,
      orcid: "0000-0002-1825-0090",
    });
    await page.goto("/auth/orcid/start");
    expect(new URL(page.url()).pathname).toBe("/sign-in");
    expect(new URL(page.url()).searchParams.get("error")).toBe("orcid_failed");
    await expect(page.getByText("ORCID sign-in failed")).toBeVisible();
    expect(await readSessionFromCookies(context)).toBeNull();
  });
});
