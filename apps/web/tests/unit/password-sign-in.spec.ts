// Covers web-panel R2: collapsible password sign-in redirect safety (/board default, safe next
// sanitization) and neutral error handling without account enumeration.
import { expect, test } from "@playwright/test";

import {
  DEFAULT_AFTER_PASSWORD_SIGN_IN,
  DEFAULT_AFTER_SIGN_IN,
  PASSWORD_SIGN_IN_ERROR,
  neutralPasswordSignInError,
  resolvePasswordSignInNext,
  validatePasswordCredentials,
} from "../../app/sign-in/auth-redirect";

test.describe("Covers web-panel R2: password sign-in redirect and neutral error helpers", () => {
  test("defaults password sign-in to /board while keeping OAuth/email-link default at /explore", () => {
    expect(DEFAULT_AFTER_SIGN_IN).toBe("/explore");
    expect(DEFAULT_AFTER_PASSWORD_SIGN_IN).toBe("/board");
    expect(resolvePasswordSignInNext(null)).toBe("/board");
    expect(resolvePasswordSignInNext(undefined)).toBe("/board");
    expect(resolvePasswordSignInNext("")).toBe("/board");
    expect(resolvePasswordSignInNext("   ")).toBe("/board");
  });

  test("preserves safe relative next paths including query strings and hashes", () => {
    expect(resolvePasswordSignInNext("/targets/new")).toBe("/targets/new");
    expect(resolvePasswordSignInNext("/targets/new?query=10.5555%2Ftest")).toBe(
      "/targets/new?query=10.5555%2Ftest",
    );
    expect(resolvePasswordSignInNext("/board?label=reproducible#top")).toBe(
      "/board?label=reproducible#top",
    );
    expect(resolvePasswordSignInNext("  /explore  ")).toBe("/explore");
  });

  test("rejects external, protocol-relative, control-character and auth-loop next targets", () => {
    for (const unsafe of [
      "https://evil.example/phish",
      "http://evil.example/board",
      "//evil.example/board",
      "/\\evil.example/board",
      "javascript:alert(1)",
      "board",
      "targets/new",
      "/board\r\nSet-Cookie: a=1",
      "/board\nnext",
      "/board\0",
      "/sign-in",
      "/sign-in?next=/board",
      "/sign-in/extra",
      "/auth/callback",
      "/auth/confirm?token_hash=abc",
      "/auth/orcid/start",
    ]) {
      expect(resolvePasswordSignInNext(unsafe), JSON.stringify(unsafe)).toBe("/board");
    }
  });

  test("validates password sign-in credentials with a neutral error and preserves password whitespace", () => {
    expect(validatePasswordCredentials("", "")).toBe(PASSWORD_SIGN_IN_ERROR);
    expect(validatePasswordCredentials("   ", "synthetic-pass")).toBe(PASSWORD_SIGN_IN_ERROR);
    expect(validatePasswordCredentials("not-an-email", "synthetic-pass")).toBe(
      PASSWORD_SIGN_IN_ERROR,
    );
    expect(validatePasswordCredentials("researcher@example.edu", "")).toBe(PASSWORD_SIGN_IN_ERROR);

    expect(validatePasswordCredentials("researcher@example.edu", "synthetic-pass")).toBeNull();
    expect(validatePasswordCredentials("  researcher@example.edu  ", " pass with spaces ")).toBeNull();
  });

  test("neutralPasswordSignInError always returns the same non-enumerating message", () => {
    expect(neutralPasswordSignInError()).toBe("Invalid email or password.");
    expect(neutralPasswordSignInError()).toBe(PASSWORD_SIGN_IN_ERROR);
  });
});
