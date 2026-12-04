import { cache } from "react";
import { createClient } from "@supabase/supabase-js";
import { connection } from "next/server";

import { DEFAULT_BADGE_TEXT, isValidPaperUuid } from "@/lib/badge";
import { publicEnv } from "@/lib/env";
import { accessionNumber } from "@/lib/format";
import { STAGES } from "@/lib/labels";
import type {
  CheckOutcome,
  ClaimRow,
  ClaimVerdict,
  CurrentVersionInfo,
  DiffLine,
  EnvironmentEntry,
  Evidence,
  FinalState,
  Finding,
  FixInfo,
  FixStatus,
  LinkGroups,
  LinkItem,
  PulseCheck,
  RunningCheck,
  StageId,
  StageState,
  TimelineStage,
  VerificationLevel,
} from "@/lib/types";

/**
 * Typed query and parser over `public.public_paper(p uuid)` (web-panel R14.2, R15).
 *
 * Calls the security-definer function with the anon key only so confidential, removed and unknown
 * papers always return `null` (which the page turns into a real HTTP 404). Labels come verbatim
 * from stored data and are never computed here.
 */

const PUBLIC_PAPER_TIMEOUT_MS = 5_000;

export interface PublicRepository {
  url: string;
  display: string;
  license: string | null;
  lastPush: string | null;
  notebookCount: number;
}

export interface CurrentVersionResult {
  status: string;
  summary: string | null;
  checkedAt: string | null;
  ref: string | null;
}

export interface ClaimVerdictCount {
  verdict: ClaimVerdict;
  count: number;
}

export interface PublicReport {
  id: string;
  checkNumber: number | null;
  checkedAt: string;
  finalState: FinalState | null;
  label: string;
  reasonCode: string | null;
  levelReached: VerificationLevel | null;
  achievedLevelLabel: string | null;
  findings: Finding[];
  claims: ClaimRow[];
  claimSummary: ClaimVerdictCount[];
  claimsNote: string;
  environment: EnvironmentEntry[];
  links: LinkGroups;
  codeLinkNotFound: boolean;
  stages: TimelineStage[];
  currentVersion: CurrentVersionInfo | null;
  currentVersionResult: CurrentVersionResult | null;
  badgeText: string;
  badgeDate: string | null;
  pdfAvailable: boolean;
  resurrectionSpecId: string | null;
}

export interface PublicPaperData {
  id: string;
  title: string;
  doi: string | null;
  doiUrl: string | null;
  arxivId: string | null;
  arxivUrl: string | null;
  notebookUrl: string | null;
  paperUrl: string | null;
  venue: string | null;
  publishedOn: string | null;
  publicationDateSource: string | null;
  accession: string;
  accessionPending: boolean;
  repository: PublicRepository | null;
  notebook: string | null;
  codeLinkNotFound: boolean;
  /** Verbatim public status label from `paper_status` or the latest report. */
  label: string;
  reasonCode: string | null;
  levelReached: VerificationLevel | null;
  checkedAt: string | null;
  lastCheckFailedAt: string | null;
  badgeText: string;
  badgeDate: string | null;
  checks: PulseCheck[];
  running: RunningCheck | null;
  historySummary: string;
  asOf: string;
  report: PublicReport | null;
}

const FORBIDDEN_DATA_MISSING_LABELS = new Set([
  "Replicated on critical cells",
  "Fully replicated",
  "Reproducible",
  "Reproducible with a tested fix",
]);

const FORBIDDEN_DATA_MISSING_VERDICTS = new Set<ClaimVerdict>(["replicated", "partial"]);

const VALID_STAGE_IDS = new Set<string>(STAGES.map((s) => s.id));
const STAGE_LABELS = new Map<string, string>(STAGES.map((s) => [s.id, s.label]));

const VALID_VERDICTS = new Set<ClaimVerdict>([
  "replicated",
  "partial",
  "not replicated",
  "could not be checked",
  "not compared yet",
]);

type UnknownRecord = Record<string, unknown>;

function asRecord(value: unknown): UnknownRecord | null {
  if (value === null || value === undefined || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  return value as UnknownRecord;
}

function asString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asIsoDate(value: unknown): string | null {
  const text = asString(value);
  if (!text) return null;
  const match = /^(\d{4}-\d{2}-\d{2})/.exec(text);
  return match ? match[1] : null;
}

function asLevel(value: unknown): VerificationLevel | null {
  if (value === 0 || value === 1 || value === 2 || value === 3) return value;
  return null;
}

function asFinalState(value: unknown): FinalState | null {
  const text = asString(value);
  if (!text) return null;
  if (text === "working") return "working";
  if (text === "repaired" || text === "repairable") return "repaired";
  if (text === "unrepairable") return "unrepairable";
  if (text === "data_missing") return "data_missing";
  return null;
}

/** Human-readable date source matching web-panel R11.12 and R15.4. */
export function formatDateSource(source: string | null): string | null {
  if (!source) return null;
  const normalized = source.trim().toLowerCase();
  if (normalized === "journal") return "journal date";
  if (normalized === "preprint") return "preprint date";
  if (normalized === "notebook_commit") return "notebook commit date";
  if (normalized === "notebook_version") return "notebook version date";
  return source.trim();
}

function parseDiffLines(before: string | null, after: string | null, rawDiff: unknown): DiffLine[] {
  if (Array.isArray(rawDiff)) {
    const parsed: DiffLine[] = [];
    for (const item of rawDiff) {
      const rec = asRecord(item);
      if (!rec) continue;
      const kind = rec.kind;
      const text = typeof rec.text === "string" ? rec.text : null;
      if ((kind === "add" || kind === "del" || kind === "ctx") && text !== null) {
        parsed.push({ kind, text });
      }
    }
    if (parsed.length > 0) return parsed;
  }

  const lines: DiffLine[] = [];
  if (before) {
    for (const line of before.split("\n")) {
      lines.push({ kind: "del", text: line });
    }
  }
  if (after) {
    for (const line of after.split("\n")) {
      lines.push({ kind: "add", text: line });
    }
  }
  return lines;
}

function mapFixStatus(rawStatus: string | null, rawStatusText: string | null): {
  status: FixStatus;
  statusText: string;
} {
  if (rawStatus === "works_in_sandbox" || rawStatus === "tried_works") {
    return { status: "tried_works", statusText: "tried in sandbox, works" };
  }
  if (rawStatus === "failed_in_sandbox" || rawStatus === "tried_no_effect") {
    return {
      status: "tried_no_effect",
      statusText: rawStatusText && rawStatusText !== "tried in sandbox, works"
        ? rawStatusText
        : "tried in sandbox, did not resolve the error",
    };
  }
  if (rawStatus === "rejected_scientific_cell") {
    return {
      status: "not_tried",
      statusText: "rejected: touches a scientific cell",
    };
  }
  if (rawStatus === "rejected_target_constant") {
    return {
      status: "not_tried",
      statusText: "rejected: contains a constant matching a paper value",
    };
  }
  const safeText =
    rawStatusText && rawStatusText !== "tried in sandbox, works"
      ? rawStatusText
      : "not tried in sandbox";
  return { status: "not_tried", statusText: safeText };
}

function parseEvidence(raw: unknown): Evidence | null {
  const rec = asRecord(raw);
  if (!rec) return null;

  if (Array.isArray(rec.rows) && Array.isArray(rec.head) && rec.head.length >= 2) {
    const rows = rec.rows
      .map((row) => asRecord(row))
      .filter((row): row is UnknownRecord => row !== null)
      .map((row) => ({
        key: asString(row.key) ?? "",
        value: asString(row.value) ?? "",
      }))
      .filter((row) => row.key !== "" || row.value !== "");
    if (rows.length > 0) {
      return {
        caption: asString(rec.caption) ?? "Recorded evidence.",
        head: [asString(rec.head[0]) ?? "Field", asString(rec.head[1]) ?? "Detail"],
        rows,
      };
    }
  }

  const excerpt = asString(rec.excerpt);
  const logLocation = asString(rec.log_location);
  const rows: { key: string; value: string }[] = [];
  if (excerpt) rows.push({ key: "excerpt", value: excerpt });
  if (logLocation) rows.push({ key: "log", value: logLocation });
  if (rows.length === 0) return null;
  return {
    caption: "Recorded output from the run.",
    head: ["Source", "Evidence"],
    rows,
  };
}

function parseFindings(rawFindings: unknown): Finding[] {
  if (!Array.isArray(rawFindings)) return [];
  const results: Finding[] = [];

  for (let index = 0; index < rawFindings.length; index++) {
    const rec = asRecord(rawFindings[index]);
    if (!rec) continue;

    const kindRaw = asString(rec.class) ?? asString(rec.kind);
    const kind: "plumbing" | "scientific" = kindRaw === "scientific" ? "scientific" : "plumbing";
    const priority = asString(rec.priority);
    const title = asString(rec.title) ?? asString(rec.what_broke) ?? `Finding ${index + 1}`;
    const why = asString(rec.why);
    const whatBrokeArr = Array.isArray(rec.whatBroke)
      ? rec.whatBroke.map(asString).filter((s): s is string => s !== null)
      : [asString(rec.what_broke), why].filter(
          (s, idx, arr): s is string => s !== null && arr.indexOf(s) === idx,
        );

    const cellId = asString(rec.cell_id);
    const notebookPath = asString(rec.notebook_path);
    const locationBits = [notebookPath, cellId ? `cell ${cellId}` : null].filter(Boolean);
    const priorityNote = priority ? ` Priority: ${priority}.` : "";
    const defaultClassNote =
      kind === "scientific"
        ? `Class: scientific. Needs the author's attention.${priorityNote}${locationBits.length > 0 ? ` Location: ${locationBits.join(", ")}.` : ""}`
        : `Class: plumbing.${priorityNote}${locationBits.length > 0 ? ` Location: ${locationBits.join(", ")}.` : ""}`;

    let fix: FixInfo | null = null;
    if (kind !== "scientific") {
      const nestedFix = asRecord(rec.fix);
      const fixStatusRaw = asString(nestedFix?.status) ?? asString(rec.fix_status);
      const beforeSnippet = asString(rec.before_snippet) ?? asString(rec.before);
      const afterSnippet = asString(rec.after_snippet) ?? asString(rec.after);
      const diff = parseDiffLines(beforeSnippet, afterSnippet, nestedFix?.diff);
      if (fixStatusRaw || diff.length > 0) {
        const mapped = mapFixStatus(
          fixStatusRaw,
          asString(nestedFix?.statusText) ?? asString(rec.status_text),
        );
        fix = {
          description:
            asString(nestedFix?.description) ??
            why ??
            "Proposed plumbing adjustment recorded during the check.",
          target: asString(nestedFix?.target) ?? notebookPath ?? "Notebook environment",
          diff,
          status: mapped.status,
          statusText: mapped.statusText,
          footnote:
            asString(nestedFix?.footnote) ??
            "Not applied to the authors' repository. The decision stays with the authors.",
        };
      }
    }

    results.push({
      id: asString(rec.id) ?? asString(rec.finding_key) ?? `finding-${index + 1}`,
      title,
      kind,
      whatBroke: whatBrokeArr.length > 0 ? whatBrokeArr : [title],
      classNote: asString(rec.classNote) ?? defaultClassNote,
      evidence: parseEvidence(rec.evidence),
      fix,
      needsAuthorAttention: kind === "scientific" || Boolean(rec.needsAuthorAttention),
    });
  }

  return results;
}

function normalizeVerdict(raw: unknown, reason: string | null, isDataMissing: boolean): ClaimVerdict {
  if (reason === "budget_exceeded") return "could not be checked";
  const text = (asString(raw) ?? "").toLowerCase().replaceAll("_", " ");
  let verdict: ClaimVerdict = "not compared yet";
  if (VALID_VERDICTS.has(text as ClaimVerdict)) {
    verdict = text as ClaimVerdict;
  } else if (text === "not checked" || text === "data missing") {
    verdict = "could not be checked";
  }
  if (isDataMissing && FORBIDDEN_DATA_MISSING_VERDICTS.has(verdict)) {
    return "could not be checked";
  }
  return verdict;
}

function parseClaims(
  rawSection: unknown,
  isDataMissing: boolean,
): { claims: ClaimRow[]; summary: ClaimVerdictCount[]; emptyNote: string } {
  const sectionObj = asRecord(rawSection);
  const rawList = Array.isArray(rawSection)
    ? rawSection
    : Array.isArray(sectionObj?.claims)
      ? sectionObj.claims
      : Array.isArray(sectionObj?.results)
        ? sectionObj.results
        : [];

  const claims: ClaimRow[] = [];
  for (let index = 0; index < rawList.length; index++) {
    const rec = asRecord(rawList[index]);
    if (!rec) continue;
    const rawReason = asString(rec.reason);
    const verdict = normalizeVerdict(rec.verdict, rawReason, isDataMissing);
    const rawKind = (asString(rec.kind) ?? "").toLowerCase();
    const isQualitative =
      rawKind === "qualitative" ||
      asString(rec.confidence_label)?.toLowerCase().includes("llm assessment") === true;
    const isFigure =
      rawKind === "figure" ||
      asString(rec.confidence_label)?.toLowerCase() === "low confidence";

    const claimText = asString(rec.text) ?? asString(rec.claim) ?? `Claim ${index + 1}`;
    const tableFigure = asString(rec.table_figure);
    const fullText = tableFigure ? `${claimText} (${tableFigure})` : claimText;

    const reasonParts: string[] = [];
    if (rawReason === "budget_exceeded") {
      reasonParts.push("level 2 exceeded its time or download budget");
    } else if (rawReason) {
      reasonParts.push(rawReason);
    }
    if (isFigure && !isQualitative) {
      reasonParts.push("low confidence");
    }
    const partialFactor = asNumber(rec.partial_factor);
    if (verdict === "partial" && partialFactor !== null) {
      reasonParts.push(`within ${partialFactor}x tolerance`);
    }

    claims.push({
      id: asString(rec.id) ?? `claim-${index + 1}`,
      text: fullText,
      kind: isQualitative ? "qualitative" : "quantitative",
      verdict,
      reason: reasonParts.length > 0 ? reasonParts.join("; ") : undefined,
    });
  }

  const order: ClaimVerdict[] = [
    "replicated",
    "partial",
    "not replicated",
    "could not be checked",
    "not compared yet",
  ];
  const counts = new Map<ClaimVerdict, number>();
  for (const claim of claims) {
    counts.set(claim.verdict, (counts.get(claim.verdict) ?? 0) + 1);
  }
  const summary: ClaimVerdictCount[] = order
    .map((verdict) => ({ verdict, count: counts.get(verdict) ?? 0 }))
    .filter((item) => item.count > 0);

  const emptyNote =
    asString(sectionObj?.empty_note) ??
    asString(sectionObj?.note) ??
    "No claims were compared in this check.";

  return { claims, summary, emptyNote };
}

function parseLinkItem(raw: unknown, fallbackLabel: string): LinkItem | null {
  const rec = asRecord(raw);
  if (!rec) return null;
  const url = asString(rec.url) ?? asString(rec.original_url) ?? undefined;
  const label = asString(rec.label) ?? asString(rec.kind) ?? url ?? fallbackLabel;
  const note =
    asString(rec.note) ??
    asString(rec.detail) ??
    asString(rec.reason) ??
    (asString(rec.outage_service)
      ? `${asString(rec.outage_service)} could not be reached.`
      : "Checked during this run.");
  return {
    label,
    url,
    note,
    recoveredUrl: asString(rec.recoveredUrl) ?? asString(rec.new_url) ?? asString(rec.recovered_url) ?? undefined,
    recoveredSource:
      asString(rec.recoveredSource) ?? asString(rec.recovery_source) ?? asString(rec.source) ?? undefined,
  };
}

function parseLinks(rawLinks: unknown): { groups: LinkGroups; codeLinkNotFound: boolean } {
  const groups: LinkGroups = {
    dead: [],
    couldNotCheck: [],
    recovered: [],
    works: [],
    outages: [],
  };
  let codeLinkNotFound = false;

  const pushArray = (items: unknown, target: LinkItem[], fallback: string) => {
    if (!Array.isArray(items)) return;
    for (const entry of items) {
      const parsed = parseLinkItem(entry, fallback);
      if (parsed) target.push(parsed);
    }
  };

  if (Array.isArray(rawLinks)) {
    for (const entry of rawLinks) {
      const rec = asRecord(entry);
      if (!rec) continue;
      const state = (asString(rec.state) ?? "").toLowerCase();
      const item = parseLinkItem(rec, "Artifact link");
      if (!item) continue;
      if (state === "dead") groups.dead.push(item);
      else if (state === "could_not_check") {
        groups.couldNotCheck.push(item);
        const svc = asString(rec.outage_service);
        const at = asString(rec.outage_at) ?? asString(rec.checked_at);
        if (svc && at) groups.outages.push({ service: svc, at });
      } else if (state === "recovered") groups.recovered.push(item);
      else if (state === "alive" || state === "works") groups.works.push(item);
    }
    return { groups, codeLinkNotFound };
  }

  const rec = asRecord(rawLinks);
  if (!rec) return { groups, codeLinkNotFound };

  codeLinkNotFound = Boolean(rec.code_link_not_found);
  pushArray(rec.dead, groups.dead, "Dead link");
  pushArray(rec.could_not_check ?? rec.couldNotCheck, groups.couldNotCheck, "Unchecked link");
  pushArray(rec.recovered, groups.recovered, "Recovered link");
  pushArray(rec.alive ?? rec.works, groups.works, "Working link");

  if (Array.isArray(rec.items)) {
    const flat = parseLinks(rec.items);
    groups.dead.push(...flat.groups.dead);
    groups.couldNotCheck.push(...flat.groups.couldNotCheck);
    groups.recovered.push(...flat.groups.recovered);
    groups.works.push(...flat.groups.works);
    groups.outages.push(...flat.groups.outages);
  }

  if (Array.isArray(rec.outages)) {
    for (const entry of rec.outages) {
      const o = asRecord(entry);
      if (!o) continue;
      const service = asString(o.service);
      const at = asString(o.at) ?? asString(o.checked_at);
      if (service && at) {
        const exists = groups.outages.some((x) => x.service === service && x.at === at);
        if (!exists) groups.outages.push({ service, at });
      }
    }
  }

  return { groups, codeLinkNotFound };
}

function parseEnvironment(rawEnv: unknown): EnvironmentEntry[] {
  if (Array.isArray(rawEnv)) {
    return rawEnv
      .map((item) => asRecord(item))
      .filter((item): item is UnknownRecord => item !== null)
      .map((item) => ({
        term: asString(item.term) ?? "",
        detail: asString(item.detail) ?? "",
      }))
      .filter((item) => item.term !== "" && item.detail !== "");
  }

  const rec = asRecord(rawEnv);
  if (!rec) return [];

  const entries: EnvironmentEntry[] = [];
  const status = asString(rec.status);
  const pythonVersion = asString(rec.python_version) ?? asString(rec.python);
  const installPath = asString(rec.install_path);
  const packagesText = asString(rec.packages_text);
  const packagesList = Array.isArray(rec.packages)
    ? rec.packages.map(asString).filter((s): s is string => s !== null)
    : [];

  if (status === "no verified environment" || rec.verified === false) {
    entries.push({ term: "Environment", detail: "no verified environment" });
    return entries;
  }

  if (pythonVersion) entries.push({ term: "Python", detail: pythonVersion });
  if (installPath) entries.push({ term: "Install path", detail: installPath });
  if (packagesText) {
    entries.push({ term: "Packages", detail: packagesText });
  } else if (packagesList.length > 0) {
    entries.push({ term: "Packages", detail: packagesList.join("\n") });
  }
  return entries;
}

function parseStages(rawStages: unknown): TimelineStage[] {
  if (!Array.isArray(rawStages)) return [];
  const byId = new Map<StageId, TimelineStage>();

  for (const entry of rawStages) {
    const rec = asRecord(entry);
    if (!rec) continue;
    const id = asString(rec.stage) ?? asString(rec.id);
    if (!id || !VALID_STAGE_IDS.has(id)) continue;
    const rawState = asString(rec.state) ?? asString(rec.outcome);
    let state: StageState = "waiting";
    if (rawState === "done" || rawState === "completed" || rawState === "ok") state = "done";
    else if (rawState === "running" || rawState === "started") state = "running";
    else if (rawState === "skipped") state = "skipped";
    byId.set(id as StageId, {
      id: id as StageId,
      label: asString(rec.label) ?? STAGE_LABELS.get(id) ?? id,
      state,
      note: asString(rec.note) ?? undefined,
    });
  }

  return STAGES.map((s) => byId.get(s.id)).filter((s): s is TimelineStage => s !== undefined);
}

function parseCurrentVersionResult(raw: unknown): CurrentVersionResult | null {
  const rec = asRecord(raw);
  if (!rec) return null;
  const status =
    asString(rec.status) ??
    asString(rec.outcome) ??
    asString(rec.label) ??
    asString(rec.result);
  if (!status) return null;
  return {
    status,
    summary: asString(rec.summary) ?? asString(rec.note),
    checkedAt: asIsoDate(rec.checked_at),
    ref: asString(rec.ref) ?? asString(rec.revision) ?? asString(rec.branch),
  };
}

function outcomeFromPoint(rec: UnknownRecord): CheckOutcome {
  const direct = asString(rec.outcome);
  if (direct === "beat" || direct === "flat" || direct === "lift") return direct;
  if (asString(rec.closed_reason) === "check_failed" || asString(rec.status) === "check_failed") {
    return "lift";
  }
  const label = asString(rec.public_label) ?? asString(rec.label);
  if (label === "Reproducible" || label === "Reproducible with a tested fix") return "beat";
  const state = asString(rec.overall_status) ?? asString(rec.paper_state) ?? direct;
  if (state === "working" || state === "repaired" || state === "repairable") return "beat";
  return "flat";
}

function parseChecks(
  raw: UnknownRecord,
  latestReport: PublicReport | null,
  lastCheckFailedAt: string | null,
): PulseCheck[] {
  const rawList = Array.isArray(raw.checks)
    ? raw.checks
    : Array.isArray(raw.pulse_points)
      ? raw.pulse_points
      : Array.isArray(raw.history)
        ? raw.history
        : [];

  const parsed: PulseCheck[] = [];
  for (let index = 0; index < rawList.length; index++) {
    const rec = asRecord(rawList[index]);
    if (!rec) continue;
    const date =
      asIsoDate(rec.date) ??
      asIsoDate(rec.checked_at) ??
      asIsoDate(rec.failed_at) ??
      asIsoDate(rec.ended_at);
    if (!date) continue;
    const outcome = outcomeFromPoint(rec);
    const label = asString(rec.public_label) ?? asString(rec.label);
    const fixed =
      Boolean(rec.fixed) ||
      label === "Reproducible with a tested fix" ||
      asString(rec.overall_status) === "repairable" ||
      asString(rec.outcome) === "repaired";
    const defaultNote =
      outcome === "lift"
        ? "The check did not finish."
        : label
          ? `${label}.`
          : outcome === "beat"
            ? "The notebook ran."
            : "The notebook did not run.";
    parsed.push({
      id: asString(rec.id) ?? `check-${index + 1}`,
      n: asNumber(rec.n) ?? index + 1,
      date,
      outcome,
      note: asString(rec.note) ?? defaultNote,
      level: asLevel(rec.level ?? rec.achieved_level) ?? undefined,
      fixed,
    });
  }

  if (parsed.length === 0 && latestReport && latestReport.checkedAt) {
    const outcome: CheckOutcome =
      latestReport.finalState === "working" ||
      latestReport.finalState === "repaired" ||
      latestReport.label === "Reproducible" ||
      latestReport.label === "Reproducible with a tested fix"
        ? "beat"
        : "flat";
    parsed.push({
      id: latestReport.id,
      n: latestReport.checkNumber ?? 1,
      date: latestReport.checkedAt,
      outcome,
      note: `${latestReport.label}.`,
      level: latestReport.levelReached ?? undefined,
      fixed:
        latestReport.finalState === "repaired" ||
        latestReport.label === "Reproducible with a tested fix",
    });
  }

  if (
    lastCheckFailedAt &&
    !parsed.some((c) => c.outcome === "lift" && c.date === lastCheckFailedAt)
  ) {
    parsed.push({
      id: `failed-${lastCheckFailedAt}`,
      n: parsed.length + 1,
      date: lastCheckFailedAt,
      outcome: "lift",
      note: `Last check failed on ${lastCheckFailedAt}. The label is unchanged.`,
    });
  }

  parsed.sort((a, b) => a.date.localeCompare(b.date));
  return parsed.map((c, idx) => ({ ...c, n: idx + 1 }));
}

function parseRunning(raw: unknown, checkCount: number): RunningCheck | null {
  const rec = asRecord(raw);
  if (!rec) return null;
  const startedAt = asString(rec.started_at) ?? asString(rec.startedAt);
  const rawStage = asString(rec.stage) ?? asString(rec.stageId) ?? "queued";
  const stageId: StageId = VALID_STAGE_IDS.has(rawStage) ? (rawStage as StageId) : "queued";
  if (!startedAt) return null;
  return {
    n: asNumber(rec.n) ?? checkCount + 1,
    startedAt,
    stageId,
    stageLabel: asString(rec.stageLabel) ?? STAGE_LABELS.get(stageId) ?? stageId,
  };
}

function parseReport(
  rawReportContainer: unknown,
  paperLabel: string,
  paperReasonCode: string | null,
  paperPublishedOn: string | null,
  paperDateSource: string | null,
  paperBadgeText: string,
  paperBadgeDate: string | null,
): PublicReport | null {
  const container = asRecord(rawReportContainer);
  if (!container) return null;

  // Accept either a reports table row `{ id, report: { summary, ... }, checked_at, ... }` or
  // the report JSON directly `{ summary, findings, links, ... }`.
  const doc = asRecord(container.report) ?? container;
  const summary = asRecord(doc.summary) ?? {};
  const docPaper = asRecord(doc.paper) ?? {};

  const checkedAt =
    asIsoDate(container.checked_at) ??
    asIsoDate(doc.checked_at) ??
    asIsoDate(summary.checked_at) ??
    paperBadgeDate;
  if (!checkedAt) return null;

  const finalState =
    asFinalState(container.overall_status) ??
    asFinalState(summary.overall_status) ??
    asFinalState(container.finalState);
  const isDataMissing = finalState === "data_missing";

  const rawLabel =
    asString(container.public_label) ??
    asString(summary.public_label) ??
    asString(container.label) ??
    paperLabel;
  const label =
    isDataMissing && FORBIDDEN_DATA_MISSING_LABELS.has(rawLabel)
      ? "Code or data unavailable"
      : rawLabel;

  const levelReached =
    asLevel(container.achieved_level) ??
    asLevel(summary.achieved_level) ??
    asLevel(container.levelReached);

  const rawAchievedLabel =
    asString(summary.achieved_level_label) ??
    asString(summary.level_label) ??
    asString(container.achieved_level_label);
  const achievedLevelLabel =
    isDataMissing && rawAchievedLabel && FORBIDDEN_DATA_MISSING_LABELS.has(rawAchievedLabel)
      ? null
      : rawAchievedLabel;

  const reasonCode =
    asString(container.reason_code) ?? asString(summary.reason_code) ?? paperReasonCode;

  const findings = parseFindings(doc.findings ?? container.findings);
  const claimsParsed = parseClaims(
    doc.result_comparison ?? doc.claims ?? container.claims,
    isDataMissing,
  );
  const linksParsed = parseLinks(doc.links ?? container.links);
  const environment = parseEnvironment(doc.environment ?? container.environment);
  const stages = parseStages(container.stages ?? doc.stages);

  const publishedOn =
    asIsoDate(summary.publication_date) ??
    asIsoDate(docPaper.publication_date) ??
    paperPublishedOn;
  const dateSource = formatDateSource(
    asString(summary.publication_date_source) ??
      asString(docPaper.publication_date_source) ??
      paperDateSource,
  );
  const revisionNote =
    asString(summary.revision_note) ??
    asString(summary.revision_reason) ??
    asString(summary.revision) ??
    asString(asRecord(summary.revision)?.note) ??
    asString(asRecord(summary.revision)?.reason);

  const currentVersion: CurrentVersionInfo | null =
    publishedOn || revisionNote
      ? {
          publishedOn: publishedOn ?? "Unknown",
          dateSource: dateSource ?? "recorded metadata",
          revisionNote:
            revisionNote ?? "Last commit on or before the recorded publication date.",
        }
      : null;

  const currentVersionResult = parseCurrentVersionResult(
    summary.current_version ?? doc.current_version ?? container.current_version,
  );

  const pdfState = asString(container.pdf_state);
  const pdfAvailable = pdfState === "done" || Boolean(container.pdfAvailable);

  return {
    id: asString(container.id) ?? asString(doc.id) ?? "latest-report",
    checkNumber: asNumber(container.check_number ?? container.checkNumber),
    checkedAt,
    finalState,
    label,
    reasonCode,
    levelReached,
    achievedLevelLabel,
    findings,
    claims: claimsParsed.claims,
    claimSummary: claimsParsed.summary,
    claimsNote: claimsParsed.emptyNote,
    environment,
    links: linksParsed.groups,
    codeLinkNotFound: linksParsed.codeLinkNotFound,
    stages,
    currentVersion,
    currentVersionResult,
    badgeText: paperBadgeText,
    badgeDate: paperBadgeDate ?? checkedAt,
    pdfAvailable,
    resurrectionSpecId: asString(doc.resurrection_spec_id) ?? asString(container.resurrection_spec_id),
  };
}

function parseArtifacts(
  rawArtifacts: unknown,
  notebookUrl: string | null,
): { repository: PublicRepository | null; notebook: string | null } {
  const list = Array.isArray(rawArtifacts)
    ? rawArtifacts.map(asRecord).filter((r): r is UnknownRecord => r !== null)
    : [];

  const codeArtifact = list.find((a) => asString(a.kind) === "code");
  const notebookArtifacts = list.filter((a) => asString(a.kind) === "notebook");
  const primaryNotebook = notebookArtifacts[0] ?? null;

  const repoUrl = asString(codeArtifact?.url) ?? asString(primaryNotebook?.url) ?? notebookUrl;
  const repository: PublicRepository | null = repoUrl
    ? {
        url: repoUrl,
        display: repoUrl.replace(/^https?:\/\//, ""),
        license: asString(codeArtifact?.license),
        lastPush: asIsoDate(codeArtifact?.last_push),
        notebookCount: notebookArtifacts.length,
      }
    : null;

  const notebook =
    asString(primaryNotebook?.repo_path) ??
    asString(primaryNotebook?.url)?.replace(/^https?:\/\//, "") ??
    notebookUrl?.replace(/^https?:\/\//, "") ??
    null;

  return { repository, notebook };
}

/**
 * Parse the jsonb payload returned by `public.public_paper(p uuid)` into the typed view model
 * for `/p/[paperId]`. Returns `null` when the payload is absent (non-public or unknown paper).
 */
export function parsePublicPaper(
  raw: unknown,
  fallbackPaperId: string,
  todayIso?: string,
): PublicPaperData | null {
  const root = asRecord(raw);
  if (!root) return null;

  const paperObj = asRecord(root.paper) ?? root;
  const statusObj = asRecord(root.status) ?? asRecord(root.paper_status) ?? root;
  const badgeObj = asRecord(root.badge) ?? {};

  const title = asString(paperObj.title) ?? asString(root.title);
  if (!title) return null;

  const id = asString(paperObj.id) ?? asString(root.paper_id) ?? asString(root.id) ?? fallbackPaperId;
  const doi = asString(paperObj.doi) ?? asString(root.doi);
  const arxivId = asString(paperObj.arxiv_id) ?? asString(root.arxiv_id);
  const notebookUrl = asString(paperObj.notebook_url) ?? asString(root.notebook_url);
  const venue = asString(paperObj.venue) ?? asString(root.venue);

  const publishedOn =
    asIsoDate(paperObj.publication_date) ?? asIsoDate(root.publication_date);
  const rawDateSource =
    asString(paperObj.publication_date_source) ?? asString(root.publication_date_source);
  const publicationDateSource = formatDateSource(rawDateSource);

  const doiUrl = doi ? `https://doi.org/${doi}` : null;
  const arxivUrl = arxivId ? `https://arxiv.org/abs/${arxivId}` : null;
  const paperUrl = doiUrl ?? arxivUrl ?? notebookUrl;

  const hasAccession = Boolean(publishedOn && doi && doi.includes("/"));
  const accession = hasAccession
    ? accessionNumber(publishedOn!, doi!)
    : "No accession number yet (requires publication date and DOI).";

  const label = asString(statusObj.public_label) ?? asString(root.public_label) ?? "Not checked yet";
  const reasonCode = asString(statusObj.reason_code) ?? asString(root.reason_code);
  const levelReached = asLevel(statusObj.achieved_level ?? root.achieved_level);
  const checkedAt =
    asIsoDate(statusObj.checked_at) ??
    asIsoDate(root.checked_at) ??
    asIsoDate(badgeObj.checked_at);
  const lastCheckFailedAt =
    asIsoDate(statusObj.last_check_failed_at) ?? asIsoDate(root.last_check_failed_at);

  const badgeText =
    asString(badgeObj.badge_text) ??
    asString(root.badge_text) ??
    (checkedAt ? `Necromancer: ${label}` : DEFAULT_BADGE_TEXT);
  const badgeDate = asIsoDate(badgeObj.checked_at) ?? asIsoDate(root.badge_checked_at) ?? checkedAt;

  const { repository, notebook } = parseArtifacts(root.artifacts, notebookUrl);
  const paperCodeLinkNotFound =
    asString(paperObj.code_link_status) === "not_found" ||
    asString(root.code_link_status) === "not_found";

  const rawLatestReport = root.latest_report ?? root.report ?? null;
  const report = parseReport(
    rawLatestReport,
    label,
    reasonCode,
    publishedOn,
    rawDateSource,
    badgeText,
    badgeDate,
  );

  const checks = parseChecks(root, report, lastCheckFailedAt);
  const running = parseRunning(root.running, checks.length);
  const asOf = todayIso ?? new Date().toISOString().slice(0, 10);

  const historySummary =
    checks.length === 0
      ? "No check has finished for this paper yet."
      : `Latest recorded status: ${label}${checkedAt ? ` on ${checkedAt}` : ""}.`;

  return {
    id,
    title,
    doi,
    doiUrl,
    arxivId,
    arxivUrl,
    notebookUrl,
    paperUrl,
    venue,
    publishedOn,
    publicationDateSource,
    accession,
    accessionPending: !hasAccession,
    repository,
    notebook,
    codeLinkNotFound: paperCodeLinkNotFound || Boolean(report?.codeLinkNotFound),
    label,
    reasonCode,
    levelReached: levelReached ?? report?.levelReached ?? null,
    checkedAt,
    lastCheckFailedAt,
    badgeText,
    badgeDate,
    checks,
    running,
    historySummary,
    asOf,
    report,
  };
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

/**
 * Fetch one public paper through `public.public_paper(p uuid)` for the current request.
 * Memoized with React `cache` so `generateMetadata` and `PaperPage` share one round-trip.
 */
export const getPublicPaper = cache(async (paperId: string): Promise<PublicPaperData | null> => {
  await connection();

  if (!isValidPaperUuid(paperId)) {
    return null;
  }

  const config = readPublicSupabaseConfig();
  if (!config) return null;

  const supabase = createClient(config.url, config.anonKey, {
    auth: { persistSession: false, autoRefreshToken: false },
    global: {
      fetch: (input, init) =>
        fetch(input, {
          ...init,
          cache: "no-store",
          signal: init?.signal ?? AbortSignal.timeout(PUBLIC_PAPER_TIMEOUT_MS),
        }),
    },
  });

  // `web-panel/design.md` defines `public.public_paper(p uuid)`; fall back to `p_paper_id` only
  // on PostgREST parameter-name mismatch (`PGRST202`).
  let result = await supabase.rpc("public_paper", { p: paperId });
  if (result.error?.code === "PGRST202") {
    result = await supabase.rpc("public_paper", { p_paper_id: paperId });
  }

  if (result.error) {
    return null;
  }

  return parsePublicPaper(result.data, paperId);
});
