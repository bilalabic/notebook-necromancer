// Covers web-panel R17, R17.6, R18: enqueue wrapper arguments, every result shape,
// QueuedNotice rendering and absence of any provider key name in apps/web.
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { expect, test } from "@playwright/test";

import { QueuedNotice } from "../../components/common/QueuedNotice";
import {
  ENQUEUE_CONFIDENTIAL,
  ENQUEUE_SOURCE,
  EnqueueError,
  dailyLimitDate,
  enqueue,
  parseEnqueueResponse,
  type EnqueueKind,
  type EnqueueResult,
} from "../../lib/enqueue";

const WEB_ROOT = resolve(__dirname, "../..");
const SKIP_DIRS = new Set(["node_modules", ".next", "out", "test-results", "playwright-report"]);
const FORBIDDEN_PREFIX = "OPENAI" + "_";
const JOB_ID = "00000000-0000-4000-8000-000000000701";
const TARGET_ID = "00000000-0000-4000-8000-000000000702";
const PAPER_ID = "00000000-0000-4000-8000-000000000703";

type RpcCall = { fn: string; args: Record<string, unknown> };

function fakeRpcClient(response: {
  data?: unknown;
  error?: { code?: string; message: string } | null;
}) {
  const calls: RpcCall[] = [];
  const client = {
    rpc: async (fn: string, args?: Record<string, unknown>) => {
      calls.push({ fn, args: args ?? {} });
      return { data: response.data ?? null, error: response.error ?? null };
    },
  };
  return { client, calls };
}

function* walkFiles(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    if (SKIP_DIRS.has(name)) continue;
    const full = join(dir, name);
    const stat = statSync(full);
    if (stat.isDirectory()) yield* walkFiles(full);
    else if (stat.isFile()) yield full;
  }
}

test.describe("Covers web-panel R17, R17.6, R18: enqueue wrapper and queued notice", () => {
  test("always passes p_source='panel' and p_confidential=false with exact SQL argument names", async () => {
    const kinds: EnqueueKind[] = [
      "resolve_target",
      "institution_search",
      "link_pulse",
      "code_pulse",
      "full_replication",
    ];

    for (const kind of kinds) {
      const { client, calls } = fakeRpcClient({
        data: { job_id: JOB_ID, status: "queued", reason: null, earliest_run_at: null },
      });

      const result = await enqueue(client, {
        kind,
        target_id: kind === "institution_search" ? undefined : TARGET_ID,
        paper_id: kind === "code_pulse" ? PAPER_ID : undefined,
        level: kind === "code_pulse" ? 2 : kind === "full_replication" ? 3 : undefined,
        payload:
          kind === "institution_search"
            ? { query: "Synthetic University", ror_id: "https://ror.org/000000000" }
            : undefined,
      });

      expect(result).toEqual({
        job_id: JOB_ID,
        status: "queued",
        reason: null,
        earliest_run_at: null,
      });
      expect(calls).toHaveLength(1);
      expect(calls[0].fn).toBe("enqueue_job");
      expect(Object.keys(calls[0].args).sort()).toEqual([
        "p_confidential",
        "p_kind",
        "p_level",
        "p_paper_id",
        "p_payload",
        "p_source",
        "p_target_id",
      ]);
      expect(calls[0].args.p_kind).toBe(kind);
      expect(calls[0].args.p_source).toBe(ENQUEUE_SOURCE);
      expect(calls[0].args.p_source).toBe("panel");
      expect(calls[0].args.p_confidential).toBe(ENQUEUE_CONFIDENTIAL);
      expect(calls[0].args.p_confidential).toBe(false);

      if (kind === "institution_search") {
        // scheduler-events' enqueue_job accepts `name` and `ror_id` in p_payload.
        expect(calls[0].args.p_payload).toEqual({
          name: "Synthetic University",
          ror_id: "https://ror.org/000000000",
        });
      } else {
        expect(calls[0].args.p_payload).toEqual({});
      }
    }
  });

  test("maps every result shape returned by public.enqueue_job", async () => {
    expect(
      parseEnqueueResponse({
        job_id: JOB_ID,
        status: "queued",
        reason: null,
        earliest_run_at: null,
      }),
    ).toEqual({
      job_id: JOB_ID,
      status: "queued",
      reason: null,
      earliest_run_at: null,
    });

    // Deduplicated open jobs with status claimed or deferred normalize to queued.
    for (const openStatus of ["claimed", "deferred"] as const) {
      expect(
        parseEnqueueResponse({
          job_id: JOB_ID,
          status: openStatus,
          reason: null,
          earliest_run_at: null,
        }),
      ).toEqual({
        job_id: JOB_ID,
        status: "queued",
        reason: null,
        earliest_run_at: null,
      });
    }

    expect(
      parseEnqueueResponse({
        job_id: JOB_ID,
        status: "queued",
        reason: "daily_limit",
        earliest_run_at: "2026-12-06T00:00:00+03:00",
      }),
    ).toEqual({
      job_id: JOB_ID,
      status: "queued",
      reason: "daily_limit",
      earliest_run_at: "2026-12-06T00:00:00+03:00",
    });

    // SQL returns private_key_missing without an earliest_run_at key.
    expect(
      parseEnqueueResponse({
        job_id: null,
        status: "refused",
        reason: "private_key_missing",
      }),
    ).toEqual({
      job_id: null,
      status: "refused",
      reason: "private_key_missing",
      earliest_run_at: null,
    });

    // SQL returns {"error": "forbidden"} for unowned targets or missing JWT claims.
    expect(parseEnqueueResponse({ error: "forbidden" })).toEqual({
      job_id: null,
      status: "refused",
      reason: "forbidden",
      earliest_run_at: null,
    });

    expect(parseEnqueueResponse({ error: "validation", field: "requested_level" })).toEqual({
      error: "validation",
      field: "requested_level",
    });

    // PostgREST permission error (e.g. anon caller without EXECUTE) maps to refused/forbidden.
    const { client: deniedClient } = fakeRpcClient({
      error: { code: "42501", message: "permission denied for function enqueue_job" },
    });
    expect(await enqueue(deniedClient, { kind: "resolve_target", target_id: TARGET_ID })).toEqual({
      job_id: null,
      status: "refused",
      reason: "forbidden",
      earliest_run_at: null,
    });

    const { client: brokenClient } = fakeRpcClient({
      error: { code: "08006", message: "connection failure" },
    });
    await expect(
      enqueue(brokenClient, { kind: "resolve_target", target_id: TARGET_ID }),
    ).rejects.toThrow(EnqueueError);

    expect(() => parseEnqueueResponse(null)).toThrow(EnqueueError);
    expect(() => parseEnqueueResponse({ status: "unknown" })).toThrow(EnqueueError);
  });

  test("QueuedNotice renders daily limit, queued, refused and omits validation errors", () => {
    expect(dailyLimitDate("2026-12-06T00:00:00+03:00")).toBe("2026-12-06");
    expect(dailyLimitDate("2026-12-06T01:30:00Z")).toBe("2026-12-06");

    const dailyLimit: EnqueueResult = {
      job_id: JOB_ID,
      status: "queued",
      reason: "daily_limit",
      earliest_run_at: "2026-12-06T00:00:00+03:00",
    };
    const dailyHtml = renderToStaticMarkup(createElement(QueuedNotice, { result: dailyLimit }));
    expect(dailyHtml).toContain('role="status"');
    expect(dailyHtml).toContain("Request queued");
    expect(dailyHtml).toContain(
      "Daily run limit reached; your request is queued and will run on ",
    );
    expect(dailyHtml).toContain("<time dateTime=\"2026-12-06T00:00:00+03:00\"");
    expect(dailyHtml).toContain(">2026-12-06</time>.");
    expect(dailyHtml).not.toContain("border-rose");

    const queuedHtml = renderToStaticMarkup(
      createElement(QueuedNotice, {
        result: { job_id: JOB_ID, status: "queued", reason: null, earliest_run_at: null },
      }),
    );
    expect(queuedHtml).toContain('role="status"');
    expect(queuedHtml).toContain("Your check has been added to the queue.");

    const forbiddenHtml = renderToStaticMarkup(
      createElement(QueuedNotice, {
        result: { job_id: null, status: "refused", reason: "forbidden", earliest_run_at: null },
      }),
    );
    expect(forbiddenHtml).toContain('role="alert"');
    expect(forbiddenHtml).toContain("You can only check your own targets.");

    const keyMissingHtml = renderToStaticMarkup(
      createElement(QueuedNotice, {
        result: {
          job_id: null,
          status: "refused",
          reason: "private_key_missing",
          earliest_run_at: null,
        },
      }),
    );
    expect(keyMissingHtml).toContain('role="alert"');
    expect(keyMissingHtml).toContain(
      "Confidential checks are not available right now; nothing was queued.",
    );

    const validationHtml = renderToStaticMarkup(
      createElement(QueuedNotice, {
        result: { error: "validation", field: "target_id" },
      }),
    );
    expect(validationHtml).toBe("");
  });

  test("no file in apps/web outside node_modules contains a model provider key variable name", () => {
    const hits: string[] = [];
    for (const file of walkFiles(WEB_ROOT)) {
      const content = readFileSync(file, "latin1");
      if (content.includes(FORBIDDEN_PREFIX)) {
        hits.push(relative(WEB_ROOT, file).replaceAll("\\", "/"));
      }
    }
    expect(hits).toEqual([]);
  });
});
