// Pure server-side access-control decision logic for `GET /reports/[reportId]/pdf`
// (web-panel R12.2, R12.3, R12.4, R15.1, R15.3, R16.4).
// Kept free of `createAdminClient` and `server-only` imports so the Playwright unit project can
// exercise every authorization and fail-closed branch directly, while
// `app/reports/[reportId]/pdf/route.ts` wires it to the real `server-only` admin and signing code.
import { isUuid } from "./signed-url-keys";

export type ReportPdfRow = {
  id: string;
  run_id: string;
  pdf_state: string;
  pdf_key: string | null;
};

export type AdminReportPdfRow = ReportPdfRow & {
  paper_id: string | null;
  confidential: boolean | null;
};

export type RpcErrorLike = {
  code?: string;
  message?: string;
};

export type IsPublicPaperRpcClient = {
  rpc(
    fn: string,
    args?: Record<string, unknown>,
  ): PromiseLike<{ data: unknown; error: RpcErrorLike | null }>;
};

export type PdfSignResult =
  | { ok: true; url: string }
  | { ok: false; reason: string };

export type ReportPdfAccessResult =
  | { status: 302; url: string }
  | { status: 403; error: "Forbidden" }
  | { status: 404; error: "PDF not available" };

export type ReportPdfAccessDeps = {
  /** Read `reports (id, run_id, pdf_state, pdf_key)` under the caller's RLS session. */
  readUserReport(reportId: string): Promise<ReportPdfRow | null>;
  /** Server-only admin read `reports (id, run_id, paper_id, confidential, pdf_state, pdf_key)`. */
  readAdminReport(reportId: string): Promise<AdminReportPdfRow | null>;
  /** Verify `public.is_public_paper` RPC returns strictly `true` for `paperId`. */
  isPublicPaper(paperId: string): Promise<boolean>;
  /** Prefix-checked short-lived signed Storage URL generator (`signPdfUrl`). */
  signPdf(runId: string, pdfKey: string): Promise<PdfSignResult>;
};

/**
 * Call `public.is_public_paper(p uuid)` (falling back to `p_paper_id` only on PostgREST
 * schema-cache parameter mismatch `PGRST202`). Fails closed (`false`) on any error, invalid UUID
 * or non-`true` response.
 */
export async function callIsPublicPaperRpc(
  client: IsPublicPaperRpcClient,
  paperId: string,
): Promise<boolean> {
  if (!isUuid(paperId)) {
    return false;
  }

  try {
    let result = await client.rpc("is_public_paper", { p: paperId });
    if (result.error?.code === "PGRST202") {
      result = await client.rpc("is_public_paper", { p_paper_id: paperId });
    }
    return !result.error && result.data === true;
  } catch {
    return false;
  }
}

/**
 * Resolve PDF download authorization and signed redirect URL for `reportId`:
 * 1. Reject non-UUID `reportId` immediately with HTTP 403.
 * 2. Read through the caller's user-session RLS client first so authenticated target owners and
 *    journal-space editors work identically without invoking the public fallback.
 * 3. When the user-session RLS read fails or returns null (e.g. anonymous visitor on
 *    `/p/[paperId]`), run the strictly gated public fallback:
 *    - Require a matching report row with `confidential === false` and a valid UUID `paper_id`.
 *    - Require `public.is_public_paper(paper_id) === true` (public, non-confidential, not removed).
 *    - Otherwise fail closed with HTTP 403.
 * 4. Once authorized, require `pdf_state === "done"` and a non-empty `pdf_key`, then delegate to
 *    `signPdf(run_id, pdf_key)` (which enforces the exact `reports/<run_id>/` prefix check).
 */
export async function resolveReportPdfAccess(
  reportId: string,
  deps: ReportPdfAccessDeps,
): Promise<ReportPdfAccessResult> {
  if (!isUuid(reportId)) {
    return { status: 403, error: "Forbidden" };
  }

  let report: ReportPdfRow | null = null;
  try {
    report = await deps.readUserReport(reportId);
  } catch {
    report = null;
  }

  if (!report) {
    let adminReport: AdminReportPdfRow | null = null;
    try {
      adminReport = await deps.readAdminReport(reportId);
    } catch {
      return { status: 403, error: "Forbidden" };
    }

    if (!adminReport || adminReport.confidential !== false || !isUuid(adminReport.paper_id)) {
      return { status: 403, error: "Forbidden" };
    }

    let publicAllowed = false;
    try {
      publicAllowed = (await deps.isPublicPaper(adminReport.paper_id)) === true;
    } catch {
      publicAllowed = false;
    }

    if (!publicAllowed) {
      return { status: 403, error: "Forbidden" };
    }

    report = {
      id: adminReport.id,
      run_id: adminReport.run_id,
      pdf_state: adminReport.pdf_state,
      pdf_key: adminReport.pdf_key,
    };
  }

  if (report.pdf_state !== "done" || !report.pdf_key) {
    return { status: 404, error: "PDF not available" };
  }

  const signed = await deps.signPdf(report.run_id, report.pdf_key);
  if (!signed.ok) {
    return { status: 404, error: "PDF not available" };
  }

  return { status: 302, url: signed.url };
}
