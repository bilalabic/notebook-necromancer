import { createClient } from "@supabase/supabase-js";
import { NextResponse } from "next/server";

import { isValidPaperUuid, parseBadgePayload, renderBadgeSvg } from "@/lib/badge";
import { publicEnv } from "@/lib/env";

/**
 * Public badge SVG endpoint (`/badge/[paperId]`, web-panel R14.1, R14.3, R14.5).
 *
 * Calls `public.public_badge(p uuid)` with the anon key only:
 * - Public paper with badge data: SVG with badge text and check date, cached for 1 hour.
 * - Public paper with no completed check: SVG with "Necromancer: Not checked yet" and no date.
 * - Confidential, removed, unknown or malformed paper id: HTTP 404.
 */

const NO_STORE_TEXT_HEADERS = {
  "Content-Type": "text/plain; charset=utf-8",
  "Cache-Control": "no-store",
} as const;

const SVG_HEADERS = {
  "Content-Type": "image/svg+xml; charset=utf-8",
  "Cache-Control": "public, max-age=3600",
  "X-Content-Type-Options": "nosniff",
} as const;

function notFoundResponse(): NextResponse {
  return new NextResponse("Not found", { status: 404, headers: NO_STORE_TEXT_HEADERS });
}

export async function GET(
  _request: Request,
  context: { params: Promise<{ paperId: string }> },
): Promise<NextResponse> {
  const { paperId } = await context.params;
  if (!isValidPaperUuid(paperId)) {
    return notFoundResponse();
  }

  let supabase;
  try {
    supabase = createClient(publicEnv.supabaseUrl, publicEnv.supabaseAnonKey, {
      auth: { persistSession: false, autoRefreshToken: false },
    });
  } catch {
    return new NextResponse("Badge service unavailable", {
      status: 503,
      headers: NO_STORE_TEXT_HEADERS,
    });
  }

  // `web-panel/design.md` defines `public.public_badge(p uuid)`; fall back to `p_paper_id` only if
  // PostgREST reports a parameter-name mismatch in its schema cache (`PGRST202`).
  let result = await supabase.rpc("public_badge", { p: paperId });
  if (result.error?.code === "PGRST202") {
    result = await supabase.rpc("public_badge", { p_paper_id: paperId });
  }

  if (result.error) {
    if (result.error.code === "22P02") {
      return notFoundResponse();
    }
    return new NextResponse("Badge service unavailable", {
      status: 503,
      headers: NO_STORE_TEXT_HEADERS,
    });
  }

  const payload = parseBadgePayload(result.data);
  if (!payload) {
    return notFoundResponse();
  }

  const svg = renderBadgeSvg(payload);
  return new NextResponse(svg, { status: 200, headers: SVG_HEADERS });
}
