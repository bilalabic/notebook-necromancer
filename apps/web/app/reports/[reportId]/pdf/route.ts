// Server-checked PDF download route (web-panel design.md, Report; R12.2, R12.3, R12.4, R15.1).
// Reads the report row under the user's RLS session first so authenticated owners and journal-space
// editors work directly. When that returns null/errors (e.g. an anonymous visitor on `/p/[paperId]`),
// runs a strictly gated public fallback: requires `reports.confidential === false` and
// `public.is_public_paper(paper_id) === true` (public, non-confidential, non-removed paper) before
// checking `reports/<run_id>/` via `signPdfUrl` and redirecting with `cache-control: no-store`.
import { createClient as createSupabaseClient } from "@supabase/supabase-js";
import { NextResponse, type NextRequest } from "next/server";

import { publicEnv } from "@/lib/env";
import {
  callIsPublicPaperRpc,
  resolveReportPdfAccess,
  type AdminReportPdfRow,
  type ReportPdfRow,
} from "@/lib/report-pdf-access";
import { signPdfUrl } from "@/lib/signed-urls";
import { createAdminClient } from "@/lib/supabase/admin";
import { createClient } from "@/lib/supabase/server";

type RouteContext = {
  params: Promise<{ reportId: string }>;
};

const NO_STORE = { "cache-control": "no-store" } as const;

export async function GET(_request: NextRequest, context: RouteContext): Promise<NextResponse> {
  const { reportId } = await context.params;

  const result = await resolveReportPdfAccess(reportId, {
    readUserReport: async (id) => {
      const supabase = await createClient();
      const { data, error } = await supabase
        .from("reports")
        .select("id, run_id, pdf_state, pdf_key")
        .eq("id", id)
        .maybeSingle();
      if (error || !data) return null;
      return data as ReportPdfRow;
    },
    readAdminReport: async (id) => {
      const admin = createAdminClient();
      const { data, error } = await admin
        .from("reports")
        .select("id, run_id, paper_id, confidential, pdf_state, pdf_key")
        .eq("id", id)
        .maybeSingle();
      if (error || !data) return null;
      return data as AdminReportPdfRow;
    },
    isPublicPaper: async (paperId) => {
      const publicClient = createSupabaseClient(publicEnv.supabaseUrl, publicEnv.supabaseAnonKey, {
        auth: { persistSession: false, autoRefreshToken: false },
        global: {
          fetch: (input, init) => fetch(input, { ...init, cache: "no-store" }),
        },
      });
      return callIsPublicPaperRpc(publicClient, paperId);
    },
    signPdf: (runId, pdfKey) => signPdfUrl(runId, pdfKey),
  });

  if (result.status === 302) {
    return NextResponse.redirect(result.url, { status: 302, headers: NO_STORE });
  }

  return NextResponse.json({ error: result.error }, { status: result.status, headers: NO_STORE });
}
