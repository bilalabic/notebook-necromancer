// Starts the server-side ORCID OAuth round trip (web-panel design.md, Sign-in; R2.7, R3.1).
// Sets a random HttpOnly state cookie (10 min) and redirects to `${ORCID_BASE_URL}/oauth/authorize`.
import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import { siteUrl } from "@/lib/env";
import {
  DEFAULT_LINK_NEXT,
  DEFAULT_SIGN_IN_NEXT,
  NEXT_PATH_COOKIE,
  ORCID_STATE_COOKIE,
  buildOrcidAuthorizeUrl,
  createOrcidState,
  orcidStateCookieOptions,
  parseOrcidMode,
  sanitizeNextPath,
} from "@/lib/orcid";
import { createClient } from "@/lib/supabase/server";

function noStoreRedirect(url: URL): NextResponse {
  const response = NextResponse.redirect(url);
  response.headers.set("cache-control", "no-store");
  return response;
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const mode = parseOrcidMode(request.nextUrl.searchParams.get("mode"));
  const cookieStore = await cookies();

  if (mode === "link") {
    const next = sanitizeNextPath(request.nextUrl.searchParams.get("next"), DEFAULT_LINK_NEXT);
    const supabase = await createClient();
    const {
      data: { user },
      error,
    } = await supabase.auth.getUser();
    if (error || !user) {
      const signInUrl = new URL("/sign-in", siteUrl());
      signInUrl.searchParams.set("next", next);
      return noStoreRedirect(signInUrl);
    }

    const { state, cookieValue } = createOrcidState("link", next);
    let authorizeUrl: URL;
    try {
      authorizeUrl = new URL(buildOrcidAuthorizeUrl(state));
    } catch (configError) {
      console.error("ORCID start failed:", configError instanceof Error ? configError.message : "config error");
      const fallbackUrl = new URL(next, siteUrl());
      fallbackUrl.searchParams.set("error", "orcid_failed");
      return noStoreRedirect(fallbackUrl);
    }

    cookieStore.set(ORCID_STATE_COOKIE, cookieValue, orcidStateCookieOptions());
    return noStoreRedirect(authorizeUrl);
  }

  const rawNext =
    request.nextUrl.searchParams.get("next") ?? cookieStore.get(NEXT_PATH_COOKIE)?.value;
  const next = sanitizeNextPath(rawNext, DEFAULT_SIGN_IN_NEXT);
  const { state, cookieValue } = createOrcidState("sign-in", next);

  let authorizeUrl: URL;
  try {
    authorizeUrl = new URL(buildOrcidAuthorizeUrl(state));
  } catch (configError) {
    console.error("ORCID start failed:", configError instanceof Error ? configError.message : "config error");
    const signInUrl = new URL("/sign-in", siteUrl());
    signInUrl.searchParams.set("error", "orcid_failed");
    return noStoreRedirect(signInUrl);
  }

  cookieStore.set(ORCID_STATE_COOKIE, cookieValue, orcidStateCookieOptions());
  return noStoreRedirect(authorizeUrl);
}
