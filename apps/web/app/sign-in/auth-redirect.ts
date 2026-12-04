// Safe post-sign-in redirect path handling shared by /sign-in, /auth/callback and /auth/confirm.
// Rejects protocol-relative URLs, external origins, control characters and auth-route loops (R2.6).

export const NEXT_COOKIE_NAME = "necro_next";
export const DEFAULT_AFTER_SIGN_IN = "/explore";

export type SignInErrorCode = "expired" | "orcid_failed" | "oauth_failed";

export function parseSignInError(raw: string | null | undefined): SignInErrorCode | null {
  if (raw === "expired" || raw === "orcid_failed" || raw === "oauth_failed") {
    return raw;
  }
  return null;
}

/** Return a safe relative path, or null when the input is absent or unsafe. */
export function sanitizeNextPath(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || trimmed.startsWith("/\\")) {
    return null;
  }
  if (/[\r\n\0]/.test(trimmed)) {
    return null;
  }
  try {
    const parsed = new URL(trimmed, "http://localhost");
    if (parsed.origin !== "http://localhost") {
      return null;
    }
    if (
      parsed.pathname === "/sign-in" ||
      parsed.pathname.startsWith("/sign-in/") ||
      parsed.pathname.startsWith("/auth/")
    ) {
      return null;
    }
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return null;
  }
}

/** Resolve a requested next path with a safe default fallback. */
export function resolveNextPath(
  raw: string | null | undefined,
  fallback: string = DEFAULT_AFTER_SIGN_IN,
): string {
  return sanitizeNextPath(raw) ?? fallback;
}

export function decodeNextCookie(raw: string | undefined): string | null {
  if (!raw) return null;
  try {
    return sanitizeNextPath(decodeURIComponent(raw));
  } catch {
    return null;
  }
}
