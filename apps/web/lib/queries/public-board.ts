// Typed reads of public.public_board() and public.public_counters() (web-panel design.md,
// Public functions and Boards; R1.6, R1.8, R10.1, R10.2, R10.11).
// Anonymous reads go ONLY through these security-definer RPCs, never base tables.
// Labels are displayed verbatim from stored data and never computed in the panel.
import { createClient, type SupabaseClient } from "@supabase/supabase-js";

import { publicEnv } from "@/lib/env";
import type { ClassifiedInput } from "@/lib/inputs";
import { DEFAULT_BOARD_PULSE_POINTS, parsePulsePoints, toIsoDate } from "@/lib/queries/pulse";
import type { BoardRow, VerificationLevel } from "@/lib/types";

const RPC_TIMEOUT_MS = 4_000;

export interface PublicCounters {
  publicPapers: number;
  notebooksRerunWeek: number;
  testedFixes: number;
}

export const EMPTY_PUBLIC_COUNTERS: PublicCounters = {
  publicPapers: 0,
  notebooksRerunWeek: 0,
  testedFixes: 0,
};

/** Raw row shape returned by `public.public_board()`. */
export interface PublicBoardRpcRow {
  paper_id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  public_label: string;
  reason_code: string | null;
  checked_at: string | null;
  last_check_failed_at: string | null;
  badge_text: string;
  pulse_points: unknown;
  publication_date?: string | null;
  venue?: string | null;
  achieved_level?: number | null;
  running?: boolean | null;
  repository_name?: string | null;
  notebook_count?: number | null;
  notebook_url?: string | null;
}

export interface PublicPaperRef {
  paperId: string;
  doi: string | null;
  arxivId: string | null;
  notebookUrl: string | null;
}

function asNonNegativeInt(value: unknown): number {
  const num = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  if (!Number.isFinite(num) || num < 0) return 0;
  return Math.floor(num);
}

/** Parse the JSONB object returned by `public.public_counters()`. Always non-negative integers. */
export function parsePublicCounters(data: unknown): PublicCounters {
  const rec = Array.isArray(data) ? data[0] : data;
  if (rec === null || typeof rec !== "object") {
    return { ...EMPTY_PUBLIC_COUNTERS };
  }
  const obj = rec as Record<string, unknown>;
  return {
    publicPapers: asNonNegativeInt(obj.public_papers),
    notebooksRerunWeek: asNonNegativeInt(obj.notebooks_rerun_week),
    testedFixes: asNonNegativeInt(obj.tested_fixes),
  };
}

function parseLevel(value: unknown): VerificationLevel | null {
  return value === 0 || value === 1 || value === 2 || value === 3 ? value : null;
}

/** Map one `public.public_board()` row into the `BoardRow` shape expected by `BoardTable`. */
export function mapPublicBoardRow(
  row: PublicBoardRpcRow,
  pulseLimit: number = DEFAULT_BOARD_PULSE_POINTS,
): BoardRow {
  return {
    paperId: row.paper_id,
    title: row.title,
    venue: typeof row.venue === "string" ? row.venue : "",
    publishedOn: toIsoDate(row.publication_date) ?? "",
    doi: row.doi ?? row.arxiv_id ?? "",
    label: row.public_label,
    reasonCode: row.reason_code ?? null,
    checkedAt: toIsoDate(row.checked_at),
    lastCheckFailedAt: toIsoDate(row.last_check_failed_at),
    badgeText: row.badge_text,
    pulse: parsePulsePoints(row.pulse_points, pulseLimit),
    levelReached: parseLevel(row.achieved_level),
    running: row.running === true,
    repositoryName: typeof row.repository_name === "string" ? row.repository_name : "",
    notebookCount: asNonNegativeInt(row.notebook_count),
    dataKind: "demo",
  };
}

function normalizeDoi(value: string): string {
  return value
    .trim()
    .replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/i, "")
    .toLowerCase();
}

function normalizeArxiv(value: string): string {
  return value
    .trim()
    .replace(/^(?:arxiv:\s*|https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\/)/i, "")
    .replace(/\.pdf$/i, "")
    .replace(/v\d+$/i, "")
    .toLowerCase();
}

function normalizeUrl(value: string): string {
  return value.trim().replace(/\/+$/, "").toLowerCase();
}

/** Check whether a classified input matches one of the public papers from `public_board()`. */
export function findMatchingPublicPaper(
  papers: readonly PublicPaperRef[],
  classified: ClassifiedInput,
): string | null {
  if (classified.kind === "doi") {
    const target = normalizeDoi(classified.value);
    for (const paper of papers) {
      if (paper.doi && normalizeDoi(paper.doi) === target) return paper.paperId;
    }
    return null;
  }
  if (classified.kind === "arxiv") {
    const target = normalizeArxiv(classified.value);
    for (const paper of papers) {
      if (paper.arxivId && normalizeArxiv(paper.arxivId) === target) return paper.paperId;
    }
    return null;
  }
  if (classified.kind === "notebook") {
    const target = normalizeUrl(classified.url);
    for (const paper of papers) {
      if (paper.notebookUrl && normalizeUrl(paper.notebookUrl) === target) return paper.paperId;
    }
    return null;
  }
  return null;
}

export function extractPaperRefs(rows: readonly PublicBoardRpcRow[]): PublicPaperRef[] {
  return rows.map((row) => ({
    paperId: row.paper_id,
    doi: row.doi ?? null,
    arxivId: row.arxiv_id ?? null,
    notebookUrl: row.notebook_url ?? null,
  }));
}

function readPublicSupabaseConfig(): { url: string; anonKey: string } | null {
  try {
    return {
      url: publicEnv.supabaseUrl,
      anonKey: publicEnv.supabaseAnonKey,
    };
  } catch {
    return null;
  }
}

function createAnonServerClient(): SupabaseClient | null {
  const config = readPublicSupabaseConfig();
  if (!config) return null;
  return createClient(config.url, config.anonKey, {
    auth: { persistSession: false, autoRefreshToken: false },
    global: {
      fetch: (input, init) =>
        fetch(input, {
          ...init,
          cache: "no-store",
          signal: init?.signal ?? AbortSignal.timeout(RPC_TIMEOUT_MS),
        }),
    },
  });
}

/** Read `public.public_board()` on the server via the anon role; returns empty when offline/pre-t08. */
export async function fetchPublicBoard(options?: {
  pulseLimit?: number;
}): Promise<{ rows: BoardRow[]; refs: PublicPaperRef[] }> {
  const supabase = createAnonServerClient();
  if (!supabase) return { rows: [], refs: [] };

  try {
    const { data, error } = await supabase.rpc("public_board");
    if (error || !Array.isArray(data)) return { rows: [], refs: [] };
    const rpcRows = data as PublicBoardRpcRow[];
    const limit = options?.pulseLimit ?? DEFAULT_BOARD_PULSE_POINTS;
    return {
      rows: rpcRows.map((row) => mapPublicBoardRow(row, limit)),
      refs: extractPaperRefs(rpcRows),
    };
  } catch {
    return { rows: [], refs: [] };
  }
}

/** Read `public.public_counters()` on the server via the anon role; returns zeros when empty/offline. */
export async function fetchPublicCounters(): Promise<PublicCounters> {
  const supabase = createAnonServerClient();
  if (!supabase) return { ...EMPTY_PUBLIC_COUNTERS };

  try {
    const { data, error } = await supabase.rpc("public_counters");
    if (error) return { ...EMPTY_PUBLIC_COUNTERS };
    return parsePublicCounters(data);
  } catch {
    return { ...EMPTY_PUBLIC_COUNTERS };
  }
}

/** Read `public.public_counters()` from a browser Supabase client (for live counter refreshes). */
export async function fetchPublicCountersWithClient(
  client: SupabaseClient,
): Promise<PublicCounters> {
  const { data, error } = await client.rpc("public_counters");
  if (error) throw new Error(`public_counters failed: ${error.message}`);
  return parsePublicCounters(data);
}

/** Read public paper refs from a browser Supabase client (for LinkBox lookup). */
export async function fetchPublicPaperRefsWithClient(
  client: SupabaseClient,
): Promise<PublicPaperRef[]> {
  const { data, error } = await client.rpc("public_board");
  if (error || !Array.isArray(data)) return [];
  return extractPaperRefs(data as PublicBoardRpcRow[]);
}
