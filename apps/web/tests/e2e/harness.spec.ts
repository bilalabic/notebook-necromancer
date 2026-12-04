import { expect, test } from "@playwright/test";

import {
  adminClient,
  anonClient,
  clearMailbox,
  configureFakeOrcid,
  e2eEnv,
  linksIn,
  mailpitVersion,
  resetFakeOrcid,
  sessionCookies,
  signInAs,
  waitForMail,
} from "./helpers";
import { SEED_USER_KEYS, seedUserOf } from "./seed";
import { DEFAULT_FAKE_ORCID_ID } from "./fakes/orcid-server";

const REDIRECT_URI = "http://localhost:3000/auth/orcid/callback";

async function authorize(state: string): Promise<URL> {
  const query = new URLSearchParams({
    client_id: "APP-FAKE-E2E",
    response_type: "code",
    scope: "/authenticate",
    redirect_uri: REDIRECT_URI,
    state,
  });
  const response = await fetch(`${e2eEnv().orcidBaseUrl}/oauth/authorize?${query}`, {
    redirect: "manual",
  });
  expect(response.status).toBe(302);
  return new URL(response.headers.get("location") ?? "");
}

async function exchange(code: string): Promise<Response> {
  return fetch(`${e2eEnv().orcidBaseUrl}/oauth/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: "APP-FAKE-E2E",
      client_secret: "fake-e2e-secret",
      grant_type: "authorization_code",
      code,
      redirect_uri: REDIRECT_URI,
    }),
  });
}

test.describe("Covers web-panel R2: e2e harness, seeded users", () => {
  for (const key of SEED_USER_KEYS) {
    test(`the seeded ${key} signs in with a password`, async () => {
      const user = seedUserOf(key);
      const { client, session } = await signInAs(user);
      expect(session.user.id).toBe(user.id);
      expect(session.user.email).toBe(user.email);
      expect(session.user.user_metadata.seed_role).toBe(user.role);
      const { data } = await client.auth.getUser();
      expect(data.user?.id).toBe(user.id);
    });
  }

  test("a wrong password is refused and the anon client has no session", async () => {
    const user = seedUserOf("owner");
    await expect(signInAs({ email: user.email, password: `${user.password}-wrong` })).rejects.toThrow(
      /Sign-in failed/,
    );
    const { data } = await anonClient().auth.getSession();
    expect(data.session).toBeNull();
  });

  test("the admin client sees every seeded user", async () => {
    const admin = adminClient();
    for (const key of SEED_USER_KEYS) {
      const user = seedUserOf(key);
      const { data, error } = await admin.auth.admin.getUserById(user.id);
      expect(error).toBeNull();
      expect(data.user?.email).toBe(user.email);
    }
  });

  test("a seeded session becomes cookies in the format the panel reads", async () => {
    const cookies = await sessionCookies(seedUserOf("owner"));
    expect(cookies.length).toBeGreaterThan(0);
    for (const { name } of cookies) expect(name).toMatch(/^sb-.*-auth-token(\.\d+)?$/);
    // Chunks join in order; the value is "base64-" plus the base64url of the session JSON.
    const joined = cookies
      .toSorted((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }))
      .map((cookie) => cookie.value)
      .join("");
    expect(joined.startsWith("base64-")).toBe(true);
    const session = JSON.parse(
      Buffer.from(joined.slice("base64-".length), "base64url").toString("utf8"),
    ) as { access_token: string; user: { id: string } };
    expect(session.user.id).toBe(seedUserOf("owner").id);
    expect(session.access_token).not.toBe("");
  });
});

test.describe("Covers web-panel R2: e2e harness, fake ORCID server", () => {
  test.afterEach(async () => {
    await resetFakeOrcid();
  });

  test("authorize redirects back with a code and the state, and the token carries the iD", async () => {
    const location = await authorize("state-1");
    expect(location.origin + location.pathname).toBe(REDIRECT_URI);
    expect(location.searchParams.get("state")).toBe("state-1");
    const code = location.searchParams.get("code");
    expect(code).toBeTruthy();

    const response = await exchange(code ?? "");
    expect(response.status).toBe(200);
    const token = (await response.json()) as { orcid: string; name: string; scope: string };
    expect(token.orcid).toBe(DEFAULT_FAKE_ORCID_ID);
    expect(token.scope).toBe("/authenticate");
    expect(token.name).not.toBe("");
  });

  test("the configured iD is the one returned, and a code works once", async () => {
    await configureFakeOrcid({ orcid: "0000-0001-7777-0001", name: "Other Researcher" });
    const code = (await authorize("state-2")).searchParams.get("code") ?? "";
    const first = (await (await exchange(code)).json()) as { orcid: string };
    expect(first.orcid).toBe("0000-0001-7777-0001");
    const again = await exchange(code);
    expect(again.status).toBe(400);
    expect(((await again.json()) as { error: string }).error).toBe("invalid_grant");
  });

  test("the error paths answer like ORCID: token error and denied authorization", async () => {
    await configureFakeOrcid({ tokenError: true });
    const code = (await authorize("state-3")).searchParams.get("code") ?? "";
    expect((await exchange(code)).status).toBe(401);

    await configureFakeOrcid({ tokenError: false, authorizeError: "access_denied" });
    const denied = await authorize("state-4");
    expect(denied.searchParams.get("error")).toBe("access_denied");
    expect(denied.searchParams.get("code")).toBeNull();
    expect(denied.searchParams.get("state")).toBe("state-4");
  });

  test("a bad redirect target is rejected", async () => {
    const response = await fetch(
      `${e2eEnv().orcidBaseUrl}/oauth/authorize?response_type=code&redirect_uri=not-a-url`,
      { redirect: "manual" },
    );
    expect(response.status).toBe(400);
  });
});

test.describe("Covers web-panel R2: e2e harness, Mailpit", () => {
  test("Mailpit answers and receives the sign-in mail of a seeded user", async () => {
    expect((await mailpitVersion()).length).toBeGreaterThan(0);
    const user = seedUserOf("other");
    await clearMailbox();

    const { error } = await anonClient().auth.signInWithOtp({
      email: user.email,
      options: { shouldCreateUser: false },
    });
    expect(error).toBeNull();

    const mail = await waitForMail(user.email);
    expect(mail.To.map((to) => to.Address)).toContain(user.email);
    expect(linksIn(mail).length).toBeGreaterThan(0);
  });
});
