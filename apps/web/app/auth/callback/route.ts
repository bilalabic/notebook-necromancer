// OAuth callback for GitHub and Google sign-in (web-panel design.md, Sign-in; R2.2, R2.6).
// Exchanges the authorization code for a Supabase session and returns to the stored `next` path.
import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import {
  decodeNextCookie,
  NEXT_COOKIE_NAME,
  resolveNextPath,
  sanitizeNextPath,
} from "@/app/sign-in/auth-redirect";
import { createClient } from "@/lib/supabase/server";

function signInErrorUrl(origin: string, nextPath: string | null): URL {
  const url = new URL("/sign-in", origin);
  url.searchParams.set("error", "oauth_failed");
  if (nextPath) url.searchParams.set("next", nextPath);
  return url;
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const requestUrl = new URL(request.url);
  const cookieStore = await cookies();
  const storedNext =
    sanitizeNextPath(requestUrl.searchParams.get("next")) ??
    decodeNextCookie(cookieStore.get(NEXT_COOKIE_NAME)?.value);

  const oauthError = requestUrl.searchParams.get("error");
  const code = requestUrl.searchParams.get("code");
  if (oauthError || !code) {
    return NextResponse.redirect(signInErrorUrl(requestUrl.origin, storedNext));
  }

  const supabase = await createClient();
  const { error } = await supabase.auth.exchangeCodeForSession(code);
  if (error) {
    return NextResponse.redirect(signInErrorUrl(requestUrl.origin, storedNext));
  }

  cookieStore.set(NEXT_COOKIE_NAME, "", { path: "/", maxAge: 0, sameSite: "lax" });
  const destination = resolveNextPath(storedNext);
  return NextResponse.redirect(new URL(destination, requestUrl.origin));
}
