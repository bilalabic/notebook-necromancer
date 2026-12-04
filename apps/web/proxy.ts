import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";

import { publicEnv } from "@/lib/env";
import { isUuid } from "@/lib/signed-url-keys";

/**
 * Request-edge HTTP 404 guards for dynamic routes under Next.js 16 Cache Components
 * (web-panel R4.2, R10.4, R10.7, R11, R12, R13, R15.3, R16.2):
 *
 * - `/p/:paperId`: UUID syntax + anon `public.is_public_paper` RPC -> 404.
 * - `/operator/removals`: signed-in session + `users.is_operator = true` under RLS -> 404.
 * - `/reports/:reportId`: UUID + signed-in RLS `reports` select -> 404 (skips `/reports/:id/pdf`).
 * - `/reports/:reportId/spec`: UUID + signed-in RLS `reports` and `resurrection_specs` -> 404.
 * - `/papers/:paperId/reports`: UUID + signed-in RLS `papers` select -> 404.
 * - `/runs/:runId`: UUID + signed-in RLS `runs` select -> 404 (skips `/runs/:id/logs/:stageId`).
 * - `/spaces/:spaceId`: UUID + signed-in RLS `journal_spaces` select -> 404 (skips `/spaces`).
 * - `/targets/:id` (skipping literal `"new"`): signed-out GET/HEAD redirects to `/sign-in?next=...`
 *   (R2.6); signed-in checks UUID + RLS `targets` select -> 404.
 * - `/targets/:id/approval`: signed-out GET/HEAD redirects to `/sign-in?next=...` (R2.6);
 *   signed-in checks UUID + RLS `targets` select (`owner_id = user.id`, `type = 'sub_unit'`) -> 404.
 *
 * Uses only `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` (R5.1); never touches
 * the service role key. Every guarded page keeps its own server-side auth and `notFound()` checks
 * as defense in depth.
 */

const CHECK_TIMEOUT_MS = 3_000;

export const config = {
  matcher: [
    "/p/:paperId",
    "/operator/removals",
    "/reports/:reportId",
    "/reports/:reportId/spec",
    "/papers/:paperId/reports",
    "/runs/:runId",
    "/spaces/:spaceId",
    "/targets/:id",
    "/targets/:id/approval",
  ],
};

export type GuardedRoute =
  | { kind: "public_paper"; id: string | null }
  | { kind: "operator_removals" }
  | { kind: "report"; id: string | null }
  | { kind: "report_spec"; id: string | null }
  | { kind: "paper_reports"; id: string | null }
  | { kind: "run"; id: string | null }
  | { kind: "space"; id: string | null }
  | { kind: "target"; id: string | null; nextPath: string }
  | { kind: "target_approval"; id: string | null; nextPath: string };

interface PublicSupabaseConfig {
  url: string;
  anonKey: string;
}

function decodeSegment(raw: string): string | null {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

/**
 * Pure pathname classifier for guarded dynamic routes.
 * Returns `null` for routes the proxy must not intercept (such as `/targets/new`, `/spaces`,
 * `/reports/:reportId/pdf`, `/runs/:runId/logs/:stageId`, `/badge/:paperId` and `/auth/*`).
 */
export function classifyProxyRoute(pathname: string): GuardedRoute | null {
  const normalized = pathname.replace(/\/+$/, "") || "/";
  if (normalized === "/") return null;

  const segments = normalized.slice(1).split("/");
  if (segments.some((segment) => segment.length === 0)) {
    return null;
  }

  if (segments.length === 2) {
    const [head, second] = segments;
    if (head === "p") {
      return { kind: "public_paper", id: decodeSegment(second) };
    }
    if (head === "operator" && second === "removals") {
      return { kind: "operator_removals" };
    }
    if (head === "reports") {
      return { kind: "report", id: decodeSegment(second) };
    }
    if (head === "runs") {
      return { kind: "run", id: decodeSegment(second) };
    }
    if (head === "spaces") {
      return { kind: "space", id: decodeSegment(second) };
    }
    if (head === "targets" && second !== "new") {
      return { kind: "target", id: decodeSegment(second), nextPath: normalized };
    }
    return null;
  }

  if (segments.length === 3) {
    const [head, middle, tail] = segments;
    if (head === "reports" && tail === "spec") {
      return { kind: "report_spec", id: decodeSegment(middle) };
    }
    if (head === "papers" && tail === "reports") {
      return { kind: "paper_reports", id: decodeSegment(middle) };
    }
    if (head === "targets" && tail === "approval") {
      return { kind: "target_approval", id: decodeSegment(middle), nextPath: normalized };
    }
    return null;
  }

  return null;
}

function readPublicConfig(): PublicSupabaseConfig | null {
  try {
    return {
      url: publicEnv.supabaseUrl.replace(/\/+$/, ""),
      anonKey: publicEnv.supabaseAnonKey,
    };
  } catch {
    return null;
  }
}

function notFoundRewrite(request: NextRequest): NextResponse {
  return NextResponse.rewrite(new URL("/_not-found", request.url), { status: 404 });
}

function signInRedirect(request: NextRequest, nextPath: string): NextResponse {
  return NextResponse.redirect(
    new URL(`/sign-in?next=${encodeURIComponent(nextPath)}`, request.url),
  );
}

function isReadNavigationMethod(method: string): boolean {
  return method === "GET" || method === "HEAD";
}

function createProxySupabase(request: NextRequest, cfg: PublicSupabaseConfig) {
  let response = NextResponse.next({ request });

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

  return {
    supabase,
    getResponse: () => response,
  };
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

async function guardPublicPaper(
  request: NextRequest,
  id: string | null,
): Promise<NextResponse> {
  if (!isUuid(id)) return notFoundRewrite(request);
  const allowed = await isPublicPaper(id);
  return allowed ? NextResponse.next() : notFoundRewrite(request);
}

async function guardAuthenticatedRoute(
  request: NextRequest,
  route: Exclude<GuardedRoute, { kind: "public_paper" }>,
): Promise<NextResponse> {
  const cfg = readPublicConfig();
  if (!cfg) return notFoundRewrite(request);

  // Reject invalid UUIDs early on routes that always 404 signed-out callers as well.
  if (
    (route.kind === "report" ||
      route.kind === "report_spec" ||
      route.kind === "paper_reports" ||
      route.kind === "run" ||
      route.kind === "space") &&
    !isUuid(route.id)
  ) {
    return notFoundRewrite(request);
  }

  const { supabase, getResponse } = createProxySupabase(request, cfg);

  try {
    const {
      data: { user },
      error: authError,
    } = await supabase.auth.getUser();

    if (authError || !user) {
      if (route.kind === "target" || route.kind === "target_approval") {
        // Signed-out GET/HEAD visitors go to /sign-in?next=... (R2.6); non-GET requests (such as
        // stale Server Action POSTs) pass through so the action returns its structured auth error.
        return isReadNavigationMethod(request.method)
          ? signInRedirect(request, route.nextPath)
          : NextResponse.next();
      }
      return notFoundRewrite(request);
    }

    switch (route.kind) {
      case "operator_removals": {
        const { data: profile, error } = await supabase
          .from("users")
          .select("is_operator")
          .eq("id", user.id)
          .maybeSingle<{ is_operator: boolean }>();
        return !error && profile?.is_operator ? getResponse() : notFoundRewrite(request);
      }

      case "report": {
        if (!isUuid(route.id)) return notFoundRewrite(request);
        const { data, error } = await supabase
          .from("reports")
          .select("id")
          .eq("id", route.id)
          .maybeSingle<{ id: string }>();
        return !error && data ? getResponse() : notFoundRewrite(request);
      }

      case "report_spec": {
        if (!isUuid(route.id)) return notFoundRewrite(request);
        const { data: report, error: reportError } = await supabase
          .from("reports")
          .select("id, run_id")
          .eq("id", route.id)
          .maybeSingle<{ id: string; run_id: string }>();
        if (reportError || !report?.run_id) {
          return notFoundRewrite(request);
        }
        const { data: spec, error: specError } = await supabase
          .from("resurrection_specs")
          .select("run_id")
          .eq("run_id", report.run_id)
          .maybeSingle<{ run_id: string }>();
        return !specError && spec ? getResponse() : notFoundRewrite(request);
      }

      case "paper_reports": {
        if (!isUuid(route.id)) return notFoundRewrite(request);
        const { data, error } = await supabase
          .from("papers")
          .select("id")
          .eq("id", route.id)
          .maybeSingle<{ id: string }>();
        return !error && data ? getResponse() : notFoundRewrite(request);
      }

      case "run": {
        if (!isUuid(route.id)) return notFoundRewrite(request);
        const { data, error } = await supabase
          .from("runs")
          .select("id")
          .eq("id", route.id)
          .maybeSingle<{ id: string }>();
        return !error && data ? getResponse() : notFoundRewrite(request);
      }

      case "space": {
        if (!isUuid(route.id)) return notFoundRewrite(request);
        const { data, error } = await supabase
          .from("journal_spaces")
          .select("id")
          .eq("id", route.id)
          .maybeSingle<{ id: string }>();
        return !error && data ? getResponse() : notFoundRewrite(request);
      }

      case "target": {
        if (!isUuid(route.id)) return notFoundRewrite(request);
        const { data, error } = await supabase
          .from("targets")
          .select("id")
          .eq("id", route.id)
          .maybeSingle<{ id: string }>();
        return !error && data ? getResponse() : notFoundRewrite(request);
      }

      case "target_approval": {
        if (!isUuid(route.id)) return notFoundRewrite(request);
        const { data, error } = await supabase
          .from("targets")
          .select("id")
          .eq("id", route.id)
          .eq("owner_id", user.id)
          .eq("type", "sub_unit")
          .maybeSingle<{ id: string }>();
        return !error && data ? getResponse() : notFoundRewrite(request);
      }
    }
  } catch {
    return notFoundRewrite(request);
  }
}

export async function proxy(request: NextRequest): Promise<NextResponse> {
  const route = classifyProxyRoute(request.nextUrl.pathname);
  if (!route) {
    return NextResponse.next();
  }

  if (route.kind === "public_paper") {
    return guardPublicPaper(request, route.id);
  }

  return guardAuthenticatedRoute(request, route);
}
