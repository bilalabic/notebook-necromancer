// One-time email link confirmation (web-panel design.md, Sign-in; R2.2, R2.5, R2.6).
// Verifies a token_hash via verifyOtp (or exchanges a PKCE code when redirected from GoTrue's
// /auth/v1/verify) and returns to the stored `next` path. Expired or already-used tokens create
// no session and redirect to /sign-in?error=expired, which renders "This link has expired".
import type { EmailOtpType } from "@supabase/supabase-js";
import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import {
  decodeNextCookie,
  NEXT_COOKIE_NAME,
  resolveNextPath,
  sanitizeNextPath,
} from "@/app/sign-in/auth-redirect";
import { createClient } from "@/lib/supabase/server";

const ALLOWED_OTP_TYPES = new Set<EmailOtpType>([
  "email",
  "magiclink",
  "signup",
  "invite",
  "recovery",
  "email_change",
]);

function parseOtpType(raw: string | null): EmailOtpType {
  if (raw && ALLOWED_OTP_TYPES.has(raw as EmailOtpType)) {
    return raw as EmailOtpType;
  }
  return "email";
}

function expiredUrl(origin: string, nextPath: string | null): URL {
  const url = new URL("/sign-in", origin);
  url.searchParams.set("error", "expired");
  if (nextPath) url.searchParams.set("next", nextPath);
  return url;
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const requestUrl = new URL(request.url);
  const cookieStore = await cookies();
  const storedNext =
    sanitizeNextPath(requestUrl.searchParams.get("next")) ??
    decodeNextCookie(cookieStore.get(NEXT_COOKIE_NAME)?.value);

  if (requestUrl.searchParams.get("error") || requestUrl.searchParams.get("error_code")) {
    return NextResponse.redirect(expiredUrl(requestUrl.origin, storedNext));
  }

  const tokenHash = requestUrl.searchParams.get("token_hash");
  const code = requestUrl.searchParams.get("code");
  const supabase = await createClient();

  if (tokenHash) {
    const type = parseOtpType(requestUrl.searchParams.get("type"));
    const { error } = await supabase.auth.verifyOtp({ token_hash: tokenHash, type });
    if (error) {
      return NextResponse.redirect(expiredUrl(requestUrl.origin, storedNext));
    }
  } else if (code) {
    const { error } = await supabase.auth.exchangeCodeForSession(code);
    if (error) {
      return NextResponse.redirect(expiredUrl(requestUrl.origin, storedNext));
    }
  } else {
    return NextResponse.redirect(expiredUrl(requestUrl.origin, storedNext));
  }

  cookieStore.set(NEXT_COOKIE_NAME, "", { path: "/", maxAge: 0, sameSite: "lax" });
  const destination = resolveNextPath(storedNext);
  return NextResponse.redirect(new URL(destination, requestUrl.origin));
}
