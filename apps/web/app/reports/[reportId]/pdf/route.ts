// Server-checked PDF download route (web-panel design.md, Report; R12.2, R12.3, R12.4).
// Reads the report row under the user's RLS session first (403 when unreadable), verifies the
// key sits under `reports/<run_id>/`, then redirects to a short-lived signed Storage URL.
import { NextResponse, type NextRequest } from "next/server";

import { isUuid, signPdfUrl } from "@/lib/signed-urls";
import { createClient } from "@/lib/supabase/server";

type RouteContext = {
  params: Promise<{ reportId: string }>;
};

type ReportPdfRow = {
  id: string;
  run_id: string;
  pdf_state: string;
  pdf_key: string | null;
};

const NO_STORE = { "cache-control": "no-store" } as const;

export async function GET(_request: NextRequest, context: RouteContext): Promise<NextResponse> {
  const { reportId } = await context.params;
  if (!isUuid(reportId)) {
    return NextResponse.json({ error: "Forbidden" }, { status: 403, headers: NO_STORE });
  }

  const supabase = await createClient();
  const { data, error } = await supabase
    .from("reports")
    .select("id, run_id, pdf_state, pdf_key")
    .eq("id", reportId)
    .maybeSingle();

  if (error || !data) {
    return NextResponse.json({ error: "Forbidden" }, { status: 403, headers: NO_STORE });
  }

  const report = data as ReportPdfRow;
  if (report.pdf_state !== "done" || !report.pdf_key) {
    return NextResponse.json({ error: "PDF not available" }, { status: 404, headers: NO_STORE });
  }

  const signed = await signPdfUrl(report.run_id, report.pdf_key);
  if (!signed.ok) {
    return NextResponse.json({ error: "PDF not available" }, { status: 404, headers: NO_STORE });
  }

  return NextResponse.redirect(signed.url, { status: 302, headers: NO_STORE });
}
