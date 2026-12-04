// Covers web-panel R11, R12, R13, R16.2: route matching, runtime guard decisions and security
// boundaries for request-edge HTTP 404 guards in apps/web/proxy.ts.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test } from "@playwright/test";
import { NextRequest } from "next/server";

import { classifyProxyRoute, config, proxy } from "../../proxy";

const PROXY_SOURCE = readFileSync(resolve(__dirname, "../../proxy.ts"), "utf8");
const SAMPLE_UUID = "11111111-2222-4333-8444-555555555555";
const STAGE_UUID = "66666666-7777-4888-8999-aaaaaaaaaaaa";
const ORIGIN = "http://localhost:3000";

function withSyntheticPublicEnv<T>(fn: () => Promise<T>): Promise<T> {
  const prevUrl = process.env.NEXT_PUBLIC_SUPABASE_URL;
  const prevAnon = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
  process.env.NEXT_PUBLIC_SUPABASE_URL = "http://127.0.0.1:54321";
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = "synthetic-anon-key-for-proxy-unit-tests";

  return fn().finally(() => {
    if (prevUrl === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_URL;
    else process.env.NEXT_PUBLIC_SUPABASE_URL = prevUrl;
    if (prevAnon === undefined) delete process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY;
    else process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = prevAnon;
  });
}

test.describe("Covers web-panel R11, R12, R13, R16.2: proxy 404 route classification", () => {
  test("classifies every guarded dynamic route and handles trailing slashes", () => {
    expect(classifyProxyRoute(`/p/${SAMPLE_UUID}`)).toEqual({
      kind: "public_paper",
      id: SAMPLE_UUID,
    });
    expect(classifyProxyRoute(`/p/${SAMPLE_UUID}/`)).toEqual({
      kind: "public_paper",
      id: SAMPLE_UUID,
    });

    expect(classifyProxyRoute("/operator/removals")).toEqual({
      kind: "operator_removals",
    });
    expect(classifyProxyRoute("/operator/removals/")).toEqual({
      kind: "operator_removals",
    });

    expect(classifyProxyRoute(`/reports/${SAMPLE_UUID}`)).toEqual({
      kind: "report",
      id: SAMPLE_UUID,
    });
    expect(classifyProxyRoute(`/reports/${SAMPLE_UUID}/`)).toEqual({
      kind: "report",
      id: SAMPLE_UUID,
    });

    expect(classifyProxyRoute(`/reports/${SAMPLE_UUID}/spec`)).toEqual({
      kind: "report_spec",
      id: SAMPLE_UUID,
    });
    expect(classifyProxyRoute(`/reports/${SAMPLE_UUID}/spec/`)).toEqual({
      kind: "report_spec",
      id: SAMPLE_UUID,
    });

    expect(classifyProxyRoute(`/papers/${SAMPLE_UUID}/reports`)).toEqual({
      kind: "paper_reports",
      id: SAMPLE_UUID,
    });
    expect(classifyProxyRoute(`/papers/${SAMPLE_UUID}/reports/`)).toEqual({
      kind: "paper_reports",
      id: SAMPLE_UUID,
    });

    expect(classifyProxyRoute(`/runs/${SAMPLE_UUID}`)).toEqual({
      kind: "run",
      id: SAMPLE_UUID,
    });
    expect(classifyProxyRoute(`/runs/${SAMPLE_UUID}/`)).toEqual({
      kind: "run",
      id: SAMPLE_UUID,
    });

    expect(classifyProxyRoute(`/spaces/${SAMPLE_UUID}`)).toEqual({
      kind: "space",
      id: SAMPLE_UUID,
    });
    expect(classifyProxyRoute(`/spaces/${SAMPLE_UUID}/`)).toEqual({
      kind: "space",
      id: SAMPLE_UUID,
    });

    expect(classifyProxyRoute(`/targets/${SAMPLE_UUID}`)).toEqual({
      kind: "target",
      id: SAMPLE_UUID,
      nextPath: `/targets/${SAMPLE_UUID}`,
    });
    expect(classifyProxyRoute(`/targets/${SAMPLE_UUID}/`)).toEqual({
      kind: "target",
      id: SAMPLE_UUID,
      nextPath: `/targets/${SAMPLE_UUID}`,
    });

    expect(classifyProxyRoute(`/targets/${SAMPLE_UUID}/approval`)).toEqual({
      kind: "target_approval",
      id: SAMPLE_UUID,
      nextPath: `/targets/${SAMPLE_UUID}/approval`,
    });
    expect(classifyProxyRoute(`/targets/${SAMPLE_UUID}/approval/`)).toEqual({
      kind: "target_approval",
      id: SAMPLE_UUID,
      nextPath: `/targets/${SAMPLE_UUID}/approval`,
    });
  });

  test("preserves malformed ids and bad percent-encoding so guarded routes fail closed", () => {
    expect(classifyProxyRoute("/reports/not-a-uuid")).toEqual({
      kind: "report",
      id: "not-a-uuid",
    });
    expect(classifyProxyRoute("/reports/%ZZ")).toEqual({
      kind: "report",
      id: null,
    });
    expect(classifyProxyRoute("/p/%E0%A4%A")).toEqual({
      kind: "public_paper",
      id: null,
    });
    expect(classifyProxyRoute("/spaces/bad-id")).toEqual({
      kind: "space",
      id: "bad-id",
    });
    expect(classifyProxyRoute("/targets/not-a-uuid")).toEqual({
      kind: "target",
      id: "not-a-uuid",
      nextPath: "/targets/not-a-uuid",
    });
    expect(classifyProxyRoute("/targets/new/approval")).toEqual({
      kind: "target_approval",
      id: "new",
      nextPath: "/targets/new/approval",
    });
  });

  test("does not intercept static routes, index routes or Route Handlers", () => {
    const passThroughPaths = [
      "/",
      "/explore",
      "/board",
      "/sign-in",
      "/targets",
      "/targets/new",
      "/targets/new/",
      "/spaces",
      "/spaces/",
      `/reports/${SAMPLE_UUID}/pdf`,
      `/reports/${SAMPLE_UUID}/pdf/`,
      `/runs/${SAMPLE_UUID}/logs/${STAGE_UUID}`,
      `/runs/${SAMPLE_UUID}/logs/${STAGE_UUID}/`,
      `/badge/${SAMPLE_UUID}`,
      "/badge/criteria",
      "/auth/callback",
      "/auth/confirm",
      "/auth/orcid/start",
      "/auth/orcid/callback",
      "/operator",
      "/operator/removals/extra",
      `/p/${SAMPLE_UUID}/extra`,
      `/papers/${SAMPLE_UUID}`,
      `/papers/${SAMPLE_UUID}/other`,
      `/reports/${SAMPLE_UUID}/other`,
      `/targets/${SAMPLE_UUID}/other`,
      `/reports//${SAMPLE_UUID}`,
    ];

    for (const pathname of passThroughPaths) {
      expect(classifyProxyRoute(pathname), `expected pass-through for ${pathname}`).toBeNull();
    }
  });
});

test.describe("Covers web-panel R11, R12, R13, R16.2: proxy runtime decisions", () => {
  test("passes through unguarded routes and Route Handlers untouched", async () => {
    const paths = [
      "/targets/new",
      `/reports/${SAMPLE_UUID}/pdf`,
      `/runs/${SAMPLE_UUID}/logs/${STAGE_UUID}`,
      "/spaces",
    ];

    for (const path of paths) {
      const res = await proxy(new NextRequest(`${ORIGIN}${path}`));
      expect(res.status, path).toBe(200);
      expect(res.headers.get("x-middleware-rewrite"), path).toBeNull();
      expect(res.headers.get("location"), path).toBeNull();
      expect(res.headers.get("x-middleware-next"), path).toBe("1");
    }
  });

  test("rewrites malformed UUIDs and signed-out protected routes to HTTP 404", async () => {
    await withSyntheticPublicEnv(async () => {
      const notFoundPaths = [
        "/p/not-a-uuid",
        "/operator/removals",
        "/reports/not-a-uuid",
        `/reports/${SAMPLE_UUID}`,
        "/reports/not-a-uuid/spec",
        `/reports/${SAMPLE_UUID}/spec`,
        "/papers/not-a-uuid/reports",
        `/papers/${SAMPLE_UUID}/reports`,
        "/runs/not-a-uuid",
        `/runs/${SAMPLE_UUID}`,
        "/spaces/not-a-uuid",
        `/spaces/${SAMPLE_UUID}`,
      ];

      for (const path of notFoundPaths) {
        const res = await proxy(new NextRequest(`${ORIGIN}${path}`));
        expect(res.status, path).toBe(404);
        expect(res.headers.get("x-middleware-rewrite"), path).toBe(`${ORIGIN}/_not-found`);
      }
    });
  });

  test("redirects signed-out GET/HEAD target routes to sign-in and passes non-GET through", async () => {
    await withSyntheticPublicEnv(async () => {
      const targetPath = `/targets/${SAMPLE_UUID}`;
      const approvalPath = `/targets/${SAMPLE_UUID}/approval`;

      const targetRes = await proxy(new NextRequest(`${ORIGIN}${targetPath}`));
      expect(targetRes.status).toBe(307);
      expect(targetRes.headers.get("location")).toBe(
        `${ORIGIN}/sign-in?next=${encodeURIComponent(targetPath)}`,
      );

      const headRes = await proxy(new NextRequest(`${ORIGIN}${targetPath}`, { method: "HEAD" }));
      expect(headRes.status).toBe(307);
      expect(headRes.headers.get("location")).toBe(
        `${ORIGIN}/sign-in?next=${encodeURIComponent(targetPath)}`,
      );

      const approvalRes = await proxy(new NextRequest(`${ORIGIN}${approvalPath}`));
      expect(approvalRes.status).toBe(307);
      expect(approvalRes.headers.get("location")).toBe(
        `${ORIGIN}/sign-in?next=${encodeURIComponent(approvalPath)}`,
      );

      const postRes = await proxy(new NextRequest(`${ORIGIN}${targetPath}`, { method: "POST" }));
      expect(postRes.status).toBe(200);
      expect(postRes.headers.get("x-middleware-next")).toBe("1");
      expect(postRes.headers.get("location")).toBeNull();
    });
  });
});

test.describe("Covers web-panel R11, R12, R13, R16.2: proxy matcher and security boundaries", () => {
  test("matcher covers all guarded dynamic routes and excludes Route Handlers", () => {
    expect(config.matcher).toEqual([
      "/p/:paperId",
      "/operator/removals",
      "/reports/:reportId",
      "/reports/:reportId/spec",
      "/papers/:paperId/reports",
      "/runs/:runId",
      "/spaces/:spaceId",
      "/targets/:id",
      "/targets/:id/approval",
    ]);

    expect(config.matcher).not.toContain("/reports/:reportId/pdf");
    expect(config.matcher).not.toContain("/runs/:runId/logs/:stageId");
    expect(config.matcher).not.toContain("/spaces");
    expect(config.matcher).not.toContain("/targets");
    expect(config.matcher).not.toContain("/badge/:paperId");
    expect(config.matcher).not.toContain("/auth/:path*");
  });

  test("proxy uses only the public Supabase anon config and never touches admin or engine code", () => {
    expect(PROXY_SOURCE).not.toContain("SUPABASE_SERVICE_ROLE_KEY");
    expect(PROXY_SOURCE).not.toContain("supabase/admin");
    expect(PROXY_SOURCE).not.toMatch(/from\s+["'](?:\.\.\/)*(?:services|packages|scripts)\//);
    expect(PROXY_SOURCE).toContain("publicEnv");
    expect(PROXY_SOURCE).toContain("@supabase/ssr");
  });
});
