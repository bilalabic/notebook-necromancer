// Covers web-panel R12, R15: server-checked PDF download route access control, public fallback
// gating via `public.is_public_paper`, prefix validation and fail-closed invariants.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test } from "@playwright/test";

import {
  callIsPublicPaperRpc,
  resolveReportPdfAccess,
  type AdminReportPdfRow,
  type IsPublicPaperRpcClient,
  type PdfSignResult,
  type ReportPdfAccessDeps,
  type ReportPdfRow,
} from "../../lib/report-pdf-access";
import { checkPdfKey } from "../../lib/signed-url-keys";

const REPORT_ID = "11111111-2222-4333-8444-555555555555";
const RUN_ID = "22222222-3333-4444-8555-666666666666";
const OTHER_RUN_ID = "99999999-8888-4777-8666-555555555555";
const PAPER_ID = "33333333-4444-4555-8666-777777777777";
const SIGNED_URL = "https://storage.example.test/storage/v1/object/sign/reports/signed-token";

type CallLog = {
  userReads: string[];
  adminReads: string[];
  publicChecks: string[];
  signCalls: { runId: string; pdfKey: string }[];
};

function makeDeps(overrides: Partial<ReportPdfAccessDeps> = {}): {
  deps: ReportPdfAccessDeps;
  calls: CallLog;
} {
  const calls: CallLog = {
    userReads: [],
    adminReads: [],
    publicChecks: [],
    signCalls: [],
  };

  const defaultSign = async (runId: string, pdfKey: string): Promise<PdfSignResult> => {
    calls.signCalls.push({ runId, pdfKey });
    const checked = checkPdfKey(runId, pdfKey);
    if (!checked.ok) return checked;
    return { ok: true, url: SIGNED_URL };
  };

  const deps: ReportPdfAccessDeps = {
    readUserReport: async (id) => {
      calls.userReads.push(id);
      return overrides.readUserReport ? overrides.readUserReport(id) : null;
    },
    readAdminReport: async (id) => {
      calls.adminReads.push(id);
      return overrides.readAdminReport ? overrides.readAdminReport(id) : null;
    },
    isPublicPaper: async (paperId) => {
      calls.publicChecks.push(paperId);
      return overrides.isPublicPaper ? overrides.isPublicPaper(paperId) : false;
    },
    signPdf: async (runId, pdfKey) => {
      if (overrides.signPdf) {
        calls.signCalls.push({ runId, pdfKey });
        return overrides.signPdf(runId, pdfKey);
      }
      return defaultSign(runId, pdfKey);
    },
  };

  return { deps, calls };
}

function sampleUserRow(overrides: Partial<ReportPdfRow> = {}): ReportPdfRow {
  return {
    id: REPORT_ID,
    run_id: RUN_ID,
    pdf_state: "done",
    pdf_key: `reports/${RUN_ID}/report.pdf`,
    ...overrides,
  };
}

function sampleAdminRow(overrides: Partial<AdminReportPdfRow> = {}): AdminReportPdfRow {
  return {
    id: REPORT_ID,
    run_id: RUN_ID,
    paper_id: PAPER_ID,
    confidential: false,
    pdf_state: "done",
    pdf_key: `reports/${RUN_ID}/report.pdf`,
    ...overrides,
  };
}

test.describe("Covers web-panel R12, R15: report PDF download access control", () => {
  test("rejects malformed report ids with 403 before touching RLS, admin or signing", async () => {
    for (const badId of ["", "not-a-uuid", "../etc/passwd", `${REPORT_ID}/extra`]) {
      const { deps, calls } = makeDeps();
      const result = await resolveReportPdfAccess(badId, deps);
      expect(result, `badId=${badId}`).toEqual({ status: 403, error: "Forbidden" });
      expect(calls.userReads).toEqual([]);
      expect(calls.adminReads).toEqual([]);
      expect(calls.publicChecks).toEqual([]);
      expect(calls.signCalls).toEqual([]);
    }
  });

  test("serves authorized user-session RLS reads directly without invoking admin fallback", async () => {
    const { deps, calls } = makeDeps({
      readUserReport: async () => sampleUserRow(),
    });

    const result = await resolveReportPdfAccess(REPORT_ID, deps);
    expect(result).toEqual({ status: 302, url: SIGNED_URL });
    expect(calls.userReads).toEqual([REPORT_ID]);
    expect(calls.adminReads).toEqual([]);
    expect(calls.publicChecks).toEqual([]);
    expect(calls.signCalls).toEqual([{ runId: RUN_ID, pdfKey: `reports/${RUN_ID}/report.pdf` }]);
  });

  test("returns 404 for authorized RLS reads when PDF is pending, missing key or fails prefix check", async () => {
    for (const row of [
      sampleUserRow({ pdf_state: "pending", pdf_key: null }),
      sampleUserRow({ pdf_state: "failed", pdf_key: `reports/${RUN_ID}/report.pdf` }),
      sampleUserRow({ pdf_state: "done", pdf_key: null }),
      sampleUserRow({ pdf_state: "done", pdf_key: "" }),
      sampleUserRow({ pdf_state: "done", pdf_key: `reports/${OTHER_RUN_ID}/report.pdf` }),
      sampleUserRow({
        pdf_state: "done",
        pdf_key: `reports/${RUN_ID}/../${OTHER_RUN_ID}/report.pdf`,
      }),
    ]) {
      const { deps, calls } = makeDeps({
        readUserReport: async () => row,
      });

      const result = await resolveReportPdfAccess(REPORT_ID, deps);
      expect(result).toEqual({ status: 404, error: "PDF not available" });
      expect(calls.adminReads).toEqual([]);
      expect(calls.publicChecks).toEqual([]);
    }
  });

  test("allows anonymous fallback download (302) for public, non-confidential, non-removed papers", async () => {
    const { deps, calls } = makeDeps({
      readUserReport: async () => null,
      readAdminReport: async () => sampleAdminRow({ confidential: false }),
      isPublicPaper: async (paperId) => paperId === PAPER_ID,
    });

    const result = await resolveReportPdfAccess(REPORT_ID, deps);
    expect(result).toEqual({ status: 302, url: SIGNED_URL });
    expect(calls.userReads).toEqual([REPORT_ID]);
    expect(calls.adminReads).toEqual([REPORT_ID]);
    expect(calls.publicChecks).toEqual([PAPER_ID]);
    expect(calls.signCalls).toEqual([{ runId: RUN_ID, pdfKey: `reports/${RUN_ID}/report.pdf` }]);
  });

  test("returns 404 on public fallback when PDF is not done, key is missing or prefix check fails", async () => {
    const cases = [
      sampleAdminRow({ pdf_state: "pending", pdf_key: null }),
      sampleAdminRow({ pdf_state: "failed", pdf_key: `reports/${RUN_ID}/report.pdf` }),
      sampleAdminRow({ pdf_state: "done", pdf_key: null }),
      sampleAdminRow({ pdf_state: "done", pdf_key: `reports/${OTHER_RUN_ID}/report.pdf` }),
      sampleAdminRow({
        pdf_state: "done",
        pdf_key: `reports/${RUN_ID}/../${OTHER_RUN_ID}/report.pdf`,
      }),
      sampleAdminRow({ pdf_state: "done", pdf_key: `logs/${RUN_ID}/running.log` }),
    ];

    for (const row of cases) {
      const { deps } = makeDeps({
        readUserReport: async () => null,
        readAdminReport: async () => row,
        isPublicPaper: async () => true,
      });

      const result = await resolveReportPdfAccess(REPORT_ID, deps);
      expect(result).toEqual({ status: 404, error: "PDF not available" });
    }
  });

  test("returns 403 for confidential reports without checking is_public_paper or signing", async () => {
    for (const confidential of [true, null] as const) {
      const { deps, calls } = makeDeps({
        readUserReport: async () => null,
        readAdminReport: async () => sampleAdminRow({ confidential }),
        isPublicPaper: async () => true,
      });

      const result = await resolveReportPdfAccess(REPORT_ID, deps);
      expect(result, `confidential=${String(confidential)}`).toEqual({
        status: 403,
        error: "Forbidden",
      });
      expect(calls.publicChecks).toEqual([]);
      expect(calls.signCalls).toEqual([]);
    }
  });

  test("returns 403 for removed or private non-public papers even when report.confidential is false", async () => {
    const { deps, calls } = makeDeps({
      readUserReport: async () => null,
      readAdminReport: async () => sampleAdminRow({ confidential: false }),
      isPublicPaper: async () => false,
    });

    const result = await resolveReportPdfAccess(REPORT_ID, deps);
    expect(result).toEqual({ status: 403, error: "Forbidden" });
    expect(calls.publicChecks).toEqual([PAPER_ID]);
    expect(calls.signCalls).toEqual([]);
  });

  test("returns 403 for missing reports, malformed paper_id or fallback errors (fail closed)", async () => {
    const missing = makeDeps({
      readUserReport: async () => null,
      readAdminReport: async () => null,
      isPublicPaper: async () => true,
    });
    expect(await resolveReportPdfAccess(REPORT_ID, missing.deps)).toEqual({
      status: 403,
      error: "Forbidden",
    });
    expect(missing.calls.publicChecks).toEqual([]);
    expect(missing.calls.signCalls).toEqual([]);

    for (const badPaperId of [null, "", "not-a-uuid"]) {
      const invalidPaper = makeDeps({
        readUserReport: async () => null,
        readAdminReport: async () => sampleAdminRow({ paper_id: badPaperId }),
        isPublicPaper: async () => true,
      });
      expect(await resolveReportPdfAccess(REPORT_ID, invalidPaper.deps)).toEqual({
        status: 403,
        error: "Forbidden",
      });
      expect(invalidPaper.calls.publicChecks).toEqual([]);
      expect(invalidPaper.calls.signCalls).toEqual([]);
    }

    const adminThrows = makeDeps({
      readUserReport: async () => null,
      readAdminReport: async () => {
        throw new Error("admin unavailable");
      },
      isPublicPaper: async () => true,
    });
    expect(await resolveReportPdfAccess(REPORT_ID, adminThrows.deps)).toEqual({
      status: 403,
      error: "Forbidden",
    });

    const rpcThrows = makeDeps({
      readUserReport: async () => null,
      readAdminReport: async () => sampleAdminRow(),
      isPublicPaper: async () => {
        throw new Error("rpc timeout");
      },
    });
    expect(await resolveReportPdfAccess(REPORT_ID, rpcThrows.deps)).toEqual({
      status: 403,
      error: "Forbidden",
    });
    expect(rpcThrows.calls.signCalls).toEqual([]);
  });

  test("recovers into the gated public fallback if the user-session read throws", async () => {
    const publicCase = makeDeps({
      readUserReport: async () => {
        throw new Error("missing cookies");
      },
      readAdminReport: async () => sampleAdminRow({ confidential: false }),
      isPublicPaper: async () => true,
    });
    expect(await resolveReportPdfAccess(REPORT_ID, publicCase.deps)).toEqual({
      status: 302,
      url: SIGNED_URL,
    });

    const confidentialCase = makeDeps({
      readUserReport: async () => {
        throw new Error("missing cookies");
      },
      readAdminReport: async () => sampleAdminRow({ confidential: true }),
      isPublicPaper: async () => true,
    });
    expect(await resolveReportPdfAccess(REPORT_ID, confidentialCase.deps)).toEqual({
      status: 403,
      error: "Forbidden",
    });
  });

  test("callIsPublicPaperRpc handles p -> p_paper_id PGRST202 fallback and fails closed", async () => {
    // 1. Primary signature `is_public_paper(p uuid)` returns true.
    const primaryCalls: { fn: string; args: Record<string, unknown> | undefined }[] = [];
    const primaryClient: IsPublicPaperRpcClient = {
      rpc: async (fn, args) => {
        primaryCalls.push({ fn, args });
        return { data: true, error: null };
      },
    };
    expect(await callIsPublicPaperRpc(primaryClient, PAPER_ID)).toBe(true);
    expect(primaryCalls).toEqual([{ fn: "is_public_paper", args: { p: PAPER_ID } }]);

    // 2. PostgREST PGRST202 retries with `{ p_paper_id: paperId }`.
    const fallbackCalls: { fn: string; args: Record<string, unknown> | undefined }[] = [];
    const fallbackClient: IsPublicPaperRpcClient = {
      rpc: async (fn, args) => {
        fallbackCalls.push({ fn, args });
        if (args && "p" in args) {
          return { data: null, error: { code: "PGRST202", message: "function not found" } };
        }
        return { data: true, error: null };
      },
    };
    expect(await callIsPublicPaperRpc(fallbackClient, PAPER_ID)).toBe(true);
    expect(fallbackCalls).toEqual([
      { fn: "is_public_paper", args: { p: PAPER_ID } },
      { fn: "is_public_paper", args: { p_paper_id: PAPER_ID } },
    ]);

    // 3. Non-PGRST202 error does not retry and fails closed.
    const errorCalls: Record<string, unknown>[] = [];
    const errorClient: IsPublicPaperRpcClient = {
      rpc: async (_fn, args) => {
        errorCalls.push(args ?? {});
        return { data: true, error: { code: "42501", message: "permission denied" } };
      },
    };
    expect(await callIsPublicPaperRpc(errorClient, PAPER_ID)).toBe(false);
    expect(errorCalls).toHaveLength(1);

    // 4. Non-boolean truthy payloads and false/null fail closed.
    for (const payload of [false, null, undefined, "true", 1, {}]) {
      const client: IsPublicPaperRpcClient = {
        rpc: async () => ({ data: payload, error: null }),
      };
      expect(await callIsPublicPaperRpc(client, PAPER_ID), `payload=${String(payload)}`).toBe(
        false,
      );
    }

    // 5. Malformed paperId skips RPC and fails closed; thrown RPC fails closed.
    let called = false;
    const guardClient: IsPublicPaperRpcClient = {
      rpc: async () => {
        called = true;
        return { data: true, error: null };
      },
    };
    expect(await callIsPublicPaperRpc(guardClient, "not-a-uuid")).toBe(false);
    expect(called).toBe(false);

    const throwingClient: IsPublicPaperRpcClient = {
      rpc: async () => {
        throw new Error("network error");
      },
    };
    expect(await callIsPublicPaperRpc(throwingClient, PAPER_ID)).toBe(false);
  });

  test("route handler preserves RLS-first read, gated admin fallback, no-store headers and signPdfUrl", () => {
    const routeSource = readFileSync(
      resolve(__dirname, "../../app/reports/[reportId]/pdf/route.ts"),
      "utf8",
    );
    expect(routeSource).toContain("resolveReportPdfAccess");
    expect(routeSource).toContain("callIsPublicPaperRpc");
    expect(routeSource).toContain("createClient");
    expect(routeSource).toContain("createAdminClient");
    expect(routeSource).toContain("signPdfUrl");
    expect(routeSource).toContain('"id, run_id, pdf_state, pdf_key"');
    expect(routeSource).toContain('"id, run_id, paper_id, confidential, pdf_state, pdf_key"');
    expect(routeSource).toContain('"cache-control": "no-store"');
    expect(routeSource).not.toMatch(/from\s+["'](?:\.\.\/)*(?:services|packages|scripts)\//);
  });
});
