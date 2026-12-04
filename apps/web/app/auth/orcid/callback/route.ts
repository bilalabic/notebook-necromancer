// Completes the server-side ORCID OAuth flow (web-panel design.md, Sign-in; R2.3, R2.4, R2.7, R3).
// Checks the HttpOnly state cookie, exchanges the code on the server (client secret never reaches
// the browser), then either signs in / creates the ORCID account or links the iD to the active user.
import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import { siteUrl } from "@/lib/env";
import {
  DEFAULT_SIGN_IN_NEXT,
  NEXT_PATH_COOKIE,
  ORCID_STATE_COOKIE,
  OrcidError,
  exchangeOrcidCode,
  findOrCreateOrcidAccount,
  issueSupabaseSession,
  linkOrcidToUser,
  orcidStateCookieOptions,
  parseOrcidStateCookie,
  verifyOrcidState,
  type OrcidFlowMode,
} from "@/lib/orcid";
import { createClient } from "@/lib/supabase/server";

function noStoreRedirect(url: URL): NextResponse {
  const response = NextResponse.redirect(url);
  response.headers.set("cache-control", "no-store");
  return response;
}

function errorRedirect(
  mode: OrcidFlowMode,
  next: string,
  errorCode: "orcid_failed" | "orcid_conflict",
): NextResponse {
  const basePath = mode === "link" ? next : "/sign-in";
  const target = new URL(basePath, siteUrl());
  target.searchParams.set("error", errorCode);
  return noStoreRedirect(target);
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const cookieStore = await cookies();
  const rawStateCookie = cookieStore.get(ORCID_STATE_COOKIE)?.value;
  // Consume the state cookie unconditionally so it can never be replayed.
  cookieStore.set(ORCID_STATE_COOKIE, "", orcidStateCookieOptions(0));

  const statePayload = parseOrcidStateCookie(rawStateCookie);
  const queryState = request.nextUrl.searchParams.get("state");
  if (!verifyOrcidState(statePayload, queryState)) {
    return errorRedirect("sign-in", DEFAULT_SIGN_IN_NEXT, "orcid_failed");
  }

  const oauthError = request.nextUrl.searchParams.get("error");
  const code = request.nextUrl.searchParams.get("code");
  if (oauthError || !code || code.trim() === "") {
    return errorRedirect(statePayload.mode, statePayload.next, "orcid_failed");
  }

  try {
    const token = await exchangeOrcidCode(code);
    const supabase = await createClient();

    if (statePayload.mode === "link") {
      const {
        data: { user },
        error: userError,
      } = await supabase.auth.getUser();
      if (userError || !user) {
        const signInUrl = new URL("/sign-in", siteUrl());
        signInUrl.searchParams.set("next", statePayload.next);
        return noStoreRedirect(signInUrl);
      }

      await linkOrcidToUser(user.id, token.orcid);
      return noStoreRedirect(new URL(statePayload.next, siteUrl()));
    }

    const account = await findOrCreateOrcidAccount(token.orcid, token.name);
    await issueSupabaseSession(supabase, account.userId, account.email);
    cookieStore.delete(NEXT_PATH_COOKIE);
    return noStoreRedirect(new URL(statePayload.next, siteUrl()));
  } catch (error) {
    if (error instanceof OrcidError && error.code === "orcid_conflict") {
      return errorRedirect(statePayload.mode, statePayload.next, "orcid_conflict");
    }
    const detail = error instanceof Error ? error.message : "unknown error";
    console.error("ORCID callback failed:", detail);
    return errorRedirect(statePayload.mode, statePayload.next, "orcid_failed");
  }
}
