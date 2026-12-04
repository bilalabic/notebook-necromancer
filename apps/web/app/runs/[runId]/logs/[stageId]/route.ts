// Server-checked stage log route (web-panel design.md, Run timeline and stage logs; R13.4, R13.6,
// R13.8). Default requests verify RLS access + key prefix via `signLogUrl` and redirect to a
// short-lived signed Storage URL; `?tail=1` fetches the last `PANEL_TIMELINE_LOG_LINES` lines
// server-side for live-updated stages without exposing the signed URL.
import { NextResponse, type NextRequest } from "next/server";

import { fetchStageLogTail, signLogUrl } from "@/lib/signed-urls";

type RouteContext = {
  params: Promise<{ runId: string; stageId: string }>;
};

const NO_STORE = { "cache-control": "no-store" } as const;

export async function GET(request: NextRequest, context: RouteContext): Promise<NextResponse> {
  const { runId, stageId } = await context.params;
  const wantsTail = request.nextUrl.searchParams.get("tail") === "1";

  if (wantsTail) {
    const tailResult = await fetchStageLogTail(runId, stageId);
    if (tailResult.status === "not_found") {
      return NextResponse.json({ error: "Not found" }, { status: 404, headers: NO_STORE });
    }
    return NextResponse.json(tailResult, { status: 200, headers: NO_STORE });
  }

  const signed = await signLogUrl(runId, stageId);
  if (signed.status === "not_found") {
    return NextResponse.json({ error: "Not found" }, { status: 404, headers: NO_STORE });
  }
  if (signed.status === "deleted") {
    return NextResponse.json({ error: "log deleted" }, { status: 404, headers: NO_STORE });
  }
  if (signed.status === "unavailable") {
    return NextResponse.json({ error: "log unavailable" }, { status: 404, headers: NO_STORE });
  }

  return NextResponse.redirect(signed.url, { status: 302, headers: NO_STORE });
}
