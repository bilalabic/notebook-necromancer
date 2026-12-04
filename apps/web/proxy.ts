import { NextResponse, type NextRequest } from "next/server";

import { isValidPaperUuid } from "@/lib/badge";
import { publicEnv } from "@/lib/env";

/**
 * Request-edge guard for `/p/:paperId` (web-panel R10.4, R15.3).
 *
 * Under Next.js 16 Cache Components, a request-time check inside `page.tsx` runs after the
 * prerendered shell starts streaming (`200 OK`). Checking UUID syntax and `public.is_public_paper`
 * here ensures malformed, unknown, confidential and removed papers return a real HTTP 404 before
 * streaming starts, while `/p/[paperId]/page.tsx` keeps its own `notFound()` check as defense in
 * depth. Uses only the public anon key (R5.1).
 */

const PUBLIC_PAPER_PREFIX = "/p/";
const CHECK_TIMEOUT_MS = 3_000;

export const config = {
  matcher: ["/p/:paperId"],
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

export async function proxy(request: NextRequest): Promise<NextResponse> {
  const pathname = request.nextUrl.pathname;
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
