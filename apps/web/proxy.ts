import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";

import { isValidPaperUuid } from "@/lib/badge";
import { publicEnv } from "@/lib/env";

/**
 * Request-edge 404 guards for dynamic routes that must return a real HTTP 404 under Next.js 16
 * Cache Components (web-panel R10.4, R10.7, R15.3):
 * - `/p/:paperId`: checks UUID syntax and anon `public.is_public_paper` RPC.
 * - `/operator/removals`: checks signed-in session and `users.is_operator = true` under RLS.
 *
 * Uses only `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` (R5.1); never touches
 * the service role key. Both pages keep their own server-side `notFound()` checks as defense in
 * depth.
 */

const PUBLIC_PAPER_PREFIX = "/p/";
const OPERATOR_REMOVALS_PATH = "/operator/removals";
const CHECK_TIMEOUT_MS = 3_000;

export const config = {
  matcher: ["/p/:paperId", "/operator/removals"],
};

function readPublicConfig(): { url: string; anonKey: string } | null {
  try {
    return {
      url: publicEnv.supabaseUrl.replace(/\/+$/, ""),
      anonKey: publicEnv.supabaseAnonKey,
    };
  } catch {
    return null;
  }
}

async function callIsPublicPaper(
  url: string,
  anonKey: string,
  body: Record<string, string>,
): Promise<{ ok: boolean; value: boolean; retryAltParam: boolean }> {
  const response = await fetch(`${url}/rest/v1/rpc/is_public_paper`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      apikey: anonKey,
      Authorization: `Bearer ${anonKey}`,
    },
    body: JSON.stringify(body),
    cache: "no-store",
    signal: AbortSignal.timeout(CHECK_TIMEOUT_MS),
  });

  if (response.ok) {
    const data: unknown = await response.json();
    return { ok: true, value: data === true, retryAltParam: false };
  }

  let code: string | null = null;
  try {
    const errBody = (await response.json()) as { code?: unknown };
    if (typeof errBody?.code === "string") code = errBody.code;
  } catch {
    // Ignore non-JSON error bodies and fail closed.
  }

  return { ok: false, value: false, retryAltParam: code === "PGRST202" };
}

async function isPublicPaper(paperId: string): Promise<boolean> {
  const cfg = readPublicConfig();
  if (!cfg) return false;

  try {
    const first = await callIsPublicPaper(cfg.url, cfg.anonKey, { p: paperId });
    if (first.ok) return first.value;
    if (first.retryAltParam) {
      const second = await callIsPublicPaper(cfg.url, cfg.anonKey, { p_paper_id: paperId });
      return second.ok && second.value;
    }
    return false;
  } catch {
    return false;
  }
}

function notFoundRewrite(request: NextRequest): NextResponse {
  return NextResponse.rewrite(new URL("/_not-found", request.url), { status: 404 });
}

async function guardOperatorRemovals(request: NextRequest): Promise<NextResponse> {
  const cfg = readPublicConfig();
  if (!cfg) return notFoundRewrite(request);

  let response = NextResponse.next({ request });

  try {
    const supabase = createServerClient(cfg.url, cfg.anonKey, {
      cookies: {
        getAll() {
          return request.cookies.getAll();
        },
        setAll(cookiesToSet) {
          for (const { name, value } of cookiesToSet) {
            request.cookies.set(name, value);
          }
          response = NextResponse.next({ request });
          for (const { name, value, options } of cookiesToSet) {
            response.cookies.set(name, value, options);
          }
        },
      },
      global: {
        fetch: (input, init) =>
          fetch(input, {
            ...init,
            cache: "no-store",
            signal: init?.signal ?? AbortSignal.timeout(CHECK_TIMEOUT_MS),
          }),
      },
    });

    const {
      data: { user },
      error: authError,
    } = await supabase.auth.getUser();
    if (authError || !user) {
      return notFoundRewrite(request);
    }

    const { data: profile, error: profileError } = await supabase
      .from("users")
      .select("is_operator")
      .eq("id", user.id)
      .maybeSingle<{ is_operator: boolean }>();

    if (profileError || !profile?.is_operator) {
      return notFoundRewrite(request);
    }

    return response;
  } catch {
    return notFoundRewrite(request);
  }
}

export async function proxy(request: NextRequest): Promise<NextResponse> {
  const pathname = request.nextUrl.pathname;

  if (pathname === OPERATOR_REMOVALS_PATH || pathname === `${OPERATOR_REMOVALS_PATH}/`) {
    return guardOperatorRemovals(request);
  }

  if (!pathname.startsWith(PUBLIC_PAPER_PREFIX)) {
    return NextResponse.next();
  }

  const rawSegment = pathname.slice(PUBLIC_PAPER_PREFIX.length);
  if (rawSegment.includes("/")) {
    return NextResponse.next();
  }

  let paperId: string;
  try {
    paperId = decodeURIComponent(rawSegment);
  } catch {
    return notFoundRewrite(request);
  }

  if (!isValidPaperUuid(paperId)) {
    return notFoundRewrite(request);
  }

  const allowed = await isPublicPaper(paperId);
  if (!allowed) {
    return notFoundRewrite(request);
  }

  return NextResponse.next();
}
