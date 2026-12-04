// Typed server-side reads and pure mappers for the report page (web-panel R11, R12, R16).
// Reads go through the signed-in user's Supabase client so RLS enforces paper and journal-space
// visibility; claims and claim_results are never queried here (R4.5).
import { cache } from "react";

import { serverEnv, publicEnv } from "@/lib/env";
import { levelText } from "@/lib/labels";
import { createClient } from "@/lib/supabase/server";
import type {
  CheckOutcome,
  ClaimRow,
  ClaimVerdict,
  CurrentVersionInfo,
  DiffLine,
  EnvironmentEntry,
  Evidence,
  EvidenceRow,
  Finding,
  FixInfo,
  FixStatus,
  LinkGroups,
  LinkItem,
  PulsePoint,
  VerificationLevel,
} from "@/lib/types";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type ReportRunType = "link_pulse" | "code_pulse" | "full_replication";
export type OverallStatus = "working" | "repairable" | "unrepairable" | "data_missing";
export type ReportFixStatus =
  | "works_in_sandbox"
  | "failed_in_sandbox"
  | "rejected_scientific_cell"
  | "rejected_target_constant";
export type ReportFindingPriority = "high" | "medium" | "low";
export type ReportFindingStage = "link_check" | "repairing" | "verifying" | "reported";

export interface ReportEnvironmentData {
  verified: boolean;
  entries: EnvironmentEntry[];
  /** Raw `name==version` lines (empty when unverified or no packages are recorded). */
  packagesText: string;
}

export interface ReportLinksData {
  groups: LinkGroups;
  hasAny: boolean;
  codeLinkNotFound: boolean;
  codeLinkNote: string | null;
}

export interface CurrentVersionResult {
  commit: string | null;
  status: string | null;
  note: string;
  checkedAt: string | null;
}

export interface ReportPageData {
  id: string;
  runId: string;
  paperId: string;
  runType: ReportRunType;
  confidential: boolean;
  paperTitle: string;
  doi: string | null;
  arxivId: string | null;
  checkedAt: string;
  checkedDate: string;
  overallStatus: OverallStatus | null;
  /** Verbatim public label from stored data; null for confidential reports (reports R17.2). */
  publicLabel: string | null;
  reasonCode: string | null;
  requestedLevel: VerificationLevel | null;
  achievedLevel: VerificationLevel | null;
  /** Verbatim achieved-level label from the report JSON summary (reports R2.2). */
  levelLabel: string | null;
  changesSincePrevious: string | null;
  repairableNote: string | null;
  lastCheckFailedDate: string | null;
  pulsePoints: PulsePoint[];
  findings: Finding[];
  claims: ClaimRow[];
  claimsEmptyNote: string;
  environment: ReportEnvironmentData;
  links: ReportLinksData;
  /** Separate "Current version" result block (web-panel R11.11); null when absent. */
  currentVersionResult: CurrentVersionResult | null;
  /** Publication date with source and revision note (web-panel R11.12); null when absent. */
  versionUsed: CurrentVersionInfo | null;
  /** Non-null when report JSON holds `resurrection_spec_id` (web-panel R11.9). */
  resurrectionSpecId: string | null;
  pdfAvailable: boolean;
  /** Validated raw report JSON object preserved for section mappers. */
  rawReport: Record<string, unknown>;
}

export type ReportQueryResult =
  | { status: "ok"; data: ReportPageData }
  | { status: "not_found" }
  | { status: "invalid"; reportId: string };

type RawReportRow = {
  id: string;
  run_id: string;
  paper_id: string;
  run_type: string;
  schema_version: number;
  report: unknown;
  overall_status: string | null;
  reason_code: string | null;
  public_label: string | null;
  achieved_level: number | null;
  confidential: boolean;
  checked_at: string;
  pdf_state: string;
  pdf_key: string | null;
};

type RawPaperRow = {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  publication_date: string | null;
  publication_date_source: string | null;
};

type RawPaperStatusRow = {
  paper_id: string;
  public_label: string | null;
  reason_code: string | null;
  last_check_failed_at: string | null;
};

type RawPulseReportRow = {
  overall_status: string | null;
  public_label: string | null;
  checked_at: string;
};

type RawFailedRunRow = {
  failed_at: string | null;
};

const PRIORITY_RANK: Record<ReportFindingPriority, number> = {
  high: 0,
  medium: 1,
  low: 2,
};

const STAGE_LABEL: Record<ReportFindingStage, string> = {
  link_check: "link check",
  repairing: "repair",
  verifying: "verification",
  reported: "report",
};

const DATA_MISSING_FORBIDDEN_LABELS = new Set<string>([
  "Replicated on critical cells",
  "Fully replicated",
  "Reproducible",
  "Reproducible with a tested fix",
]);

const DATA_MISSING_FORBIDDEN_WORDS_RE = /\b(replicated|partial)\b/i;

const INSTALL_PATH_LABEL: Record<string, string> = {
  pinned_to_publication_date: "Pinned to publication date",
  unpinned: "Unpinned",
  repaired: "Repaired",
};

const RECOVERY_SOURCE_LABEL: Record<string, string> = {
  wayback: "Wayback Machine",
  zenodo: "Zenodo",
  figshare: "Figshare",
  software_heritage: "Software Heritage",
};

const DEFAULT_CURRENT_VERSION_NOTE =
  "Current version of the code, shown for reference. It does not change the status of this report.";

const BUDGET_EXCEEDED_NOTE = "level 2 exceeded its time or download budget";

const FIX_FOOTNOTE =
  "Not applied to the authors' repository. The decision stays with the authors.";

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

function asString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function asVerificationLevel(value: unknown): VerificationLevel | null {
  if (value === 0 || value === 1 || value === 2 || value === 3) return value;
  return null;
}

function asOverallStatus(value: unknown): OverallStatus | null {
  if (
    value === "working" ||
    value === "repairable" ||
    value === "unrepairable" ||
    value === "data_missing"
  ) {
    return value;
  }
  return null;
}

function asRunType(value: unknown): ReportRunType {
  if (value === "link_pulse" || value === "full_replication") return value;
  return "code_pulse";
}

function asPriority(value: unknown): ReportFindingPriority {
  if (value === "high" || value === "medium" || value === "low") return value;
  return "low";
}

function asStage(value: unknown): ReportFindingStage {
  if (
    value === "link_check" ||
    value === "repairing" ||
    value === "verifying" ||
    value === "reported"
  ) {
    return value;
  }
  return "reported";
}

function asReportFixStatus(value: unknown): ReportFixStatus | null {
  if (
    value === "works_in_sandbox" ||
    value === "failed_in_sandbox" ||
    value === "rejected_scientific_cell" ||
    value === "rejected_target_constant"
  ) {
    return value;
  }
  return null;
}

function isoDate(iso: string): string {
  return iso.slice(0, 10);
}

function asIsoDate(value: unknown): string | null {
  const text = asNonEmptyString(value);
  if (!text) return null;
  const match = /^(\d{4}-\d{2}-\d{2})/.exec(text);
  return match ? match[1] : null;
}

function asFiniteNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

function formatClaimValue(value: unknown): string | null {
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return asNonEmptyString(value);
}

function capitalize(value: string): string {
  return value.length > 0 ? value[0].toUpperCase() + value.slice(1) : value;
}

/** Human-readable date source wording (web-panel R11.12). */
export function formatPublicationDateSource(source: string | null): string | null {
  if (!source) return null;
  const normalized = source.trim().toLowerCase();
  if (normalized === "journal") return "journal date";
  if (normalized === "preprint") return "preprint date";
  if (normalized === "notebook_commit") return "notebook commit date";
  if (normalized === "notebook_version") return "notebook version date";
  return source.trim();
}

function mapFixStatus(status: ReportFixStatus): { uiStatus: FixStatus; text: string } {
  switch (status) {
    case "works_in_sandbox":
      return { uiStatus: "tried_works", text: "tried in sandbox, works" };
    case "failed_in_sandbox":
      return { uiStatus: "tried_no_effect", text: "tried in sandbox, failed" };
    case "rejected_scientific_cell":
      return {
        uiStatus: "not_tried",
        text: "not tried, the fix would change a scientific cell",
      };
    case "rejected_target_constant":
      return {
        uiStatus: "not_tried",
        text: "not tried, the fix would hard-code a target value",
      };
  }
}

/** Build line-level diff entries from before/after snippets using LCS when bounded. */
export function buildDiffLines(before: string | null, after: string | null): DiffLine[] {
  const beforeLines =
    before !== null && before !== "" ? before.replace(/\r\n/g, "\n").split("\n") : [];
  const afterLines =
    after !== null && after !== "" ? after.replace(/\r\n/g, "\n").split("\n") : [];

  if (beforeLines.length === 0 && afterLines.length === 0) return [];
  if (beforeLines.length === 0) {
    return afterLines.map((text) => ({ kind: "add", text }));
  }
  if (afterLines.length === 0) {
    return beforeLines.map((text) => ({ kind: "del", text }));
  }

  const m = beforeLines.length;
  const n = afterLines.length;
  if (m * n > 250_000) {
    return [
      ...beforeLines.map((text): DiffLine => ({ kind: "del", text })),
      ...afterLines.map((text): DiffLine => ({ kind: "add", text })),
    ];
  }

  const dp: Int32Array[] = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
  for (let i = m - 1; i >= 0; i -= 1) {
    for (let j = n - 1; j >= 0; j -= 1) {
      dp[i][j] =
        beforeLines[i] === afterLines[j]
          ? dp[i + 1][j + 1] + 1
          : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }

  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (beforeLines[i] === afterLines[j]) {
      out.push({ kind: "ctx", text: beforeLines[i] });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      out.push({ kind: "del", text: beforeLines[i] });
      i += 1;
    } else {
      out.push({ kind: "add", text: afterLines[j] });
      j += 1;
    }
  }
  while (i < m) {
    out.push({ kind: "del", text: beforeLines[i] });
    i += 1;
  }
  while (j < n) {
    out.push({ kind: "add", text: afterLines[j] });
    j += 1;
  }
  return out;
}

function splitParagraphs(text: string | null, fallback: string): string[] {
  if (!text) return [fallback];
  const seen = new Set<string>();
  const paragraphs: string[] = [];
  for (const part of text.replace(/\r\n/g, "\n").split(/\n{2,}/)) {
    const cleaned = part.trim();
    if (cleaned !== "" && !seen.has(cleaned)) {
      seen.add(cleaned);
      paragraphs.push(cleaned);
    }
  }
  return paragraphs.length > 0 ? paragraphs : [fallback];
}

function mapFindingCard(raw: Record<string, unknown>, index: number): Finding | null {
  const whatBroke = asNonEmptyString(raw.what_broke);
  if (!whatBroke) return null;

  const why = asNonEmptyString(raw.why);
  const kind: "plumbing" | "scientific" = raw.class === "scientific" ? "scientific" : "plumbing";
  const priority = asPriority(raw.priority);
  const stage = asStage(raw.stage);
  const fixStatus = asReportFixStatus(raw.fix_status);
  const beforeSnippet = asString(raw.before_snippet);
  // Scientific cards never carry an after snippet (reports R5.2).
  const afterSnippet = kind === "scientific" ? null : asString(raw.after_snippet);

  const notebookPath = asNonEmptyString(raw.notebook_path);
  const cellId = asNonEmptyString(raw.cell_id);
  const file = asNonEmptyString(raw.file);
  const line = typeof raw.line === "number" && Number.isInteger(raw.line) ? raw.line : null;
  const url = asNonEmptyString(raw.url);

  const rawEvidence = isRecord(raw.evidence) ? raw.evidence : null;
  const excerpt = rawEvidence ? asNonEmptyString(rawEvidence.excerpt) : null;
  const logLocation = rawEvidence ? asNonEmptyString(rawEvidence.log_location) : null;

  const diffLines = buildDiffLines(beforeSnippet, afterSnippet);
  const mappedFixStatus = fixStatus ? mapFixStatus(fixStatus) : null;
  // Render a fix block when a sandbox fix worked, or when a plumbing card carries a diff or fix
  // status with snippets; scientific cards with no after snippet keep their status in classNote.
  const hasFixBlock =
    fixStatus === "works_in_sandbox" ||
    (kind !== "scientific" && mappedFixStatus !== null && diffLines.length > 0) ||
    (kind !== "scientific" && diffLines.length > 0);

  const evidenceRows: EvidenceRow[] = [];
  if (notebookPath) evidenceRows.push({ key: "notebook", value: notebookPath });
  if (cellId) evidenceRows.push({ key: "cell", value: cellId });
  if (file) evidenceRows.push({ key: "file", value: line !== null ? `${file}:${line}` : file });
  if (url) evidenceRows.push({ key: "url", value: url });
  if (logLocation) evidenceRows.push({ key: "log_location", value: logLocation });
  if (excerpt) evidenceRows.push({ key: "excerpt", value: excerpt });
  if (!hasFixBlock && beforeSnippet && beforeSnippet.trim() !== "") {
    evidenceRows.push({ key: "before_snippet", value: beforeSnippet });
  }

  const evidence: Evidence | null =
    evidenceRows.length > 0
      ? {
          caption: `Recorded by the ${STAGE_LABEL[stage]} stage.`,
          head: ["Field", "Value"],
          rows: evidenceRows,
        }
      : null;

  const classParts: string[] = [`Class: ${kind}.`, `Priority: ${priority}.`];
  if (kind === "scientific") {
    classParts.push("needs the author's attention.");
  }
  if (!hasFixBlock && mappedFixStatus) {
    classParts.push(`Fix status: ${mappedFixStatus.text}.`);
  }

  let fix: FixInfo | null = null;
  if (hasFixBlock) {
    const status = mappedFixStatus ?? { uiStatus: "not_tried" as const, text: "no fix recorded" };
    fix = {
      description:
        fixStatus === "works_in_sandbox"
          ? "Plumbing fix verified in the sandbox."
          : "Recorded change from the repair stage.",
      target: notebookPath ?? file ?? url ?? STAGE_LABEL[stage],
      diff: diffLines.length > 0 ? diffLines : [{ kind: "ctx", text: "(no diff lines recorded)" }],
      status: status.uiStatus,
      statusText: status.text,
      footnote: FIX_FOOTNOTE,
    };
  }

  const findingKey = asNonEmptyString(raw.finding_key);
  return {
    id: findingKey ? `${findingKey}-${index}` : `finding-${index + 1}`,
    title: whatBroke,
    kind,
    whatBroke: splitParagraphs(why, whatBroke),
    classNote: classParts.join(" "),
    evidence,
    fix,
    needsAuthorAttention: kind === "scientific",
  };
}

/** Map stored report JSON findings into FindingCard props, stably ordered high -> medium -> low. */
export function mapReportFindings(rawFindings: unknown): Finding[] {
  if (!Array.isArray(rawFindings)) return [];
  const indexed: { priority: ReportFindingPriority; index: number; finding: Finding }[] = [];
  rawFindings.forEach((item, index) => {
    if (!isRecord(item)) return;
    const finding = mapFindingCard(item, index);
    if (!finding) return;
    indexed.push({ priority: asPriority(item.priority), index, finding });
  });
  indexed.sort((a, b) => PRIORITY_RANK[a.priority] - PRIORITY_RANK[b.priority] || a.index - b.index);
  return indexed.map((entry) => entry.finding);
}

function mapClaimVerdict(
  rawVerdict: string | null,
  rawReason: string | null,
  isDataMissing: boolean,
): ClaimVerdict {
  const normalizedReason = (rawReason ?? "").toLowerCase();
  const normalizedVerdict = (rawVerdict ?? "").toLowerCase().replaceAll("_", " ").trim();

  if (normalizedReason === "budget_exceeded" || normalizedVerdict === "budget exceeded") {
    return "could not be checked";
  }

  let verdict: ClaimVerdict;
  if (normalizedVerdict === "replicated") {
    verdict = "replicated";
  } else if (normalizedVerdict === "partial") {
    verdict = "partial";
  } else if (normalizedVerdict === "not replicated") {
    verdict = "not replicated";
  } else if (
    normalizedVerdict === "not checked" ||
    normalizedVerdict === "could not be checked" ||
    normalizedVerdict === "data missing"
  ) {
    verdict = "could not be checked";
  } else if (normalizedVerdict === "not compared yet") {
    verdict = "not compared yet";
  } else {
    verdict = "could not be checked";
  }

  // Enforce R11.8: a data_missing report never displays replicated or partial verdicts.
  if (
    isDataMissing &&
    (verdict === "replicated" || verdict === "partial" || verdict === "not replicated")
  ) {
    return "could not be checked";
  }
  return verdict;
}

/** Map stored report JSON `result_comparison` into ClaimTable rows and empty-state copy (R11.5, R11.8). */
export function mapReportClaims(
  rawResultComparison: unknown,
  overallStatus: OverallStatus | null,
  achievedLevel: VerificationLevel | null,
): { claims: ClaimRow[]; emptyNote: string } {
  const isDataMissing = overallStatus === "data_missing";
  const section = isRecord(rawResultComparison) ? rawResultComparison : null;
  const rawList = Array.isArray(rawResultComparison)
    ? rawResultComparison
    : Array.isArray(section?.claims)
      ? section.claims
      : Array.isArray(section?.results)
        ? section.results
        : [];

  const claims: ClaimRow[] = [];
  rawList.forEach((item, index) => {
    if (!isRecord(item)) return;
    const baseText = asNonEmptyString(item.claim) ?? asNonEmptyString(item.text);
    if (!baseText) return;

    const tableFigure = asNonEmptyString(item.table_figure);
    const fullText = tableFigure ? `${baseText} (${tableFigure})` : baseText;

    const rawVerdict = asNonEmptyString(item.verdict);
    const rawReason = asNonEmptyString(item.reason);
    const verdict = mapClaimVerdict(rawVerdict, rawReason, isDataMissing);

    const rawKind = (asNonEmptyString(item.kind) ?? "").toLowerCase();
    const confidenceLabel = asNonEmptyString(item.confidence_label);
    const isQualitative =
      rawKind === "qualitative" ||
      (confidenceLabel?.toLowerCase().includes("llm assessment") ?? false);

    const isBudgetExceeded =
      (rawReason ?? "").toLowerCase() === "budget_exceeded" ||
      (rawVerdict ?? "").toLowerCase() === "budget_exceeded";

    const reasonParts: string[] = [];
    const pushPart = (part: string | null) => {
      if (!part) return;
      if (isDataMissing && DATA_MISSING_FORBIDDEN_WORDS_RE.test(part)) return;
      if (!reasonParts.some((existing) => existing.toLowerCase() === part.toLowerCase())) {
        reasonParts.push(part);
      }
    };

    if (!isQualitative) {
      if (confidenceLabel) {
        pushPart(confidenceLabel);
      } else if (rawKind === "figure") {
        pushPart("low confidence");
      }
    }

    const paperValue = formatClaimValue(item.paper_value);
    const isMeasuredVerdict =
      verdict === "replicated" || verdict === "partial" || verdict === "not replicated";
    const producedValue = isMeasuredVerdict ? formatClaimValue(item.produced_value) : null;
    const tolerance = asFiniteNumber(item.tolerance);
    const partialFactor = asFiniteNumber(item.partial_factor);

    if (paperValue !== null && producedValue !== null) {
      pushPart(`paper ${paperValue}, produced ${producedValue}`);
    } else if (paperValue !== null) {
      pushPart(`paper ${paperValue}`);
    }
    if (tolerance !== null) {
      pushPart(`tolerance ${tolerance}`);
    }
    if (!isDataMissing && partialFactor !== null) {
      pushPart(`partial factor ${partialFactor}x`);
    }

    const rawNote = asNonEmptyString(item.note);
    if (isBudgetExceeded) {
      const cleanedNote = rawNote?.replace(/^could not be checked:\s*/i, "").trim() ?? null;
      if (cleanedNote && cleanedNote.toLowerCase().includes("budget")) {
        pushPart(cleanedNote);
      } else {
        pushPart(BUDGET_EXCEEDED_NOTE);
        if (cleanedNote) pushPart(cleanedNote);
      }
    } else {
      const normalizedVerdict = (rawVerdict ?? "").toLowerCase().replaceAll("_", " ").trim();
      if (normalizedVerdict === "data missing" && (!rawNote || !/data/i.test(rawNote))) {
        pushPart("data missing");
      }
      if (rawReason && rawReason !== rawNote) {
        pushPart(rawReason);
      }
      if (rawNote) {
        const redundantQualitativeNote =
          isQualitative && rawNote.toLowerCase() === "a human makes the final call.";
        if (!redundantQualitativeNote) {
          const cleanedNote =
            verdict === "could not be checked"
              ? rawNote.replace(/^could not be checked:\s*/i, "").trim()
              : rawNote;
          pushPart(cleanedNote);
        }
      }
    }

    claims.push({
      id: asNonEmptyString(item.id) ?? `claim-${index + 1}`,
      text: fullText,
      kind: isQualitative ? "qualitative" : "quantitative",
      verdict,
      reason: reasonParts.length > 0 ? reasonParts.join("; ") : undefined,
    });
  });

  const explicitEmptyNote =
    asNonEmptyString(section?.empty_note) ?? asNonEmptyString(section?.note);

  let emptyNote: string;
  if (isDataMissing) {
    emptyNote =
      explicitEmptyNote && !DATA_MISSING_FORBIDDEN_WORDS_RE.test(explicitEmptyNote)
        ? explicitEmptyNote
        : "No claims were compared because the paper's code or data is unavailable.";
  } else if (explicitEmptyNote) {
    emptyNote = explicitEmptyNote;
  } else if (achievedLevel !== null && achievedLevel < 2) {
    emptyNote = `No claims were compared in this check. Claims are compared at level 2, and this check reached level ${achievedLevel}.`;
  } else {
    emptyNote = "No claims were compared in this check.";
  }

  return { claims, emptyNote };
}

function extractPackagesText(rawEnv: Record<string, unknown>): string {
  const direct = asNonEmptyString(rawEnv.packages_text);
  if (direct) {
    return direct.replace(/\r\n/g, "\n");
  }
  if (!Array.isArray(rawEnv.packages)) return "";
  const lines: string[] = [];
  for (const item of rawEnv.packages) {
    if (typeof item === "string") {
      const cleaned = item.trim();
      if (cleaned !== "") lines.push(cleaned);
    } else if (isRecord(item)) {
      const name = asNonEmptyString(item.name);
      const version = asNonEmptyString(item.version);
      if (name && version) {
        lines.push(`${name}==${version}`);
      } else if (name) {
        lines.push(name);
      }
    }
  }
  return lines.join("\n");
}

/** Map stored report JSON `environment` into EnvironmentList entries and raw `name==version` lines (R11.6). */
export function mapReportEnvironment(
  rawEnv: unknown,
  achievedLevel: VerificationLevel | null,
): ReportEnvironmentData {
  if (Array.isArray(rawEnv)) {
    const entries: EnvironmentEntry[] = [];
    const seenTerms = new Set<string>();
    let packagesText = "";
    for (const item of rawEnv) {
      if (!isRecord(item)) continue;
      const term = asNonEmptyString(item.term);
      const detail = asNonEmptyString(item.detail);
      if (!term || !detail || seenTerms.has(term)) continue;
      seenTerms.add(term);
      entries.push({ term, detail });
      if (term.toLowerCase() === "packages") {
        packagesText = detail.replace(/\r\n/g, "\n");
      }
    }
    if (entries.length > 0) {
      return { verified: true, entries, packagesText };
    }
  }

  const env = isRecord(rawEnv) ? rawEnv : null;
  const note = env ? asNonEmptyString(env.note) : null;
  const explicitlyUnverified =
    !env ||
    env.verified === false ||
    (note !== null && note.toLowerCase() === "no verified environment") ||
    (achievedLevel !== null && achievedLevel < 1);

  if (explicitlyUnverified) {
    return {
      verified: false,
      entries: [{ term: "Status", detail: note ?? "no verified environment" }],
      packagesText: "",
    };
  }

  const pythonVersion = asNonEmptyString(env.python_version) ?? asNonEmptyString(env.python);
  const installPath = asNonEmptyString(env.install_path);
  const packagesText = extractPackagesText(env);

  const entries: EnvironmentEntry[] = [];
  if (pythonVersion) {
    entries.push({ term: "Python", detail: pythonVersion });
  }
  if (installPath) {
    entries.push({
      term: "Install path",
      detail: INSTALL_PATH_LABEL[installPath] ?? installPath,
    });
  }
  if (packagesText) {
    entries.push({ term: "Packages", detail: packagesText });
  }
  if (note) {
    entries.push({ term: "Note", detail: note });
  }

  if (entries.length === 0) {
    return {
      verified: false,
      entries: [{ term: "Status", detail: "no verified environment" }],
      packagesText: "",
    };
  }

  return { verified: true, entries, packagesText };
}

/** Map stored report JSON `links` into LinksSection groups, keeping dead and could_not_check apart (R11.7). */
export function mapReportLinks(rawLinks: unknown, fallbackTimestamp: string): ReportLinksData {
  const groups: LinkGroups = {
    dead: [],
    couldNotCheck: [],
    recovered: [],
    works: [],
    outages: [],
  };
  let codeLinkNotFound = false;
  let codeLinkNote: string | null = null;

  const outageKeys = new Set<string>();
  const addOutage = (service: string, at: string) => {
    const key = `${service}\0${at}`;
    if (!outageKeys.has(key)) {
      outageKeys.add(key);
      groups.outages.push({ service, at });
    }
  };

  const pushEntry = (rawEntry: unknown, forcedState?: string) => {
    if (!isRecord(rawEntry)) return;
    const state = (forcedState ?? asNonEmptyString(rawEntry.state) ?? "").toLowerCase();
    const url = asNonEmptyString(rawEntry.url) ?? asNonEmptyString(rawEntry.original_url) ?? undefined;
    const kind = asNonEmptyString(rawEntry.kind);
    const label =
      asNonEmptyString(rawEntry.label) ??
      (kind ? `${capitalize(kind)} link` : null) ??
      url ??
      "Artifact link";

    const outageService = asNonEmptyString(rawEntry.outage_service);
    const outageTime =
      asNonEmptyString(rawEntry.outage_time) ??
      asNonEmptyString(rawEntry.outage_at) ??
      asNonEmptyString(rawEntry.checked_at);

    const recoveredUrl =
      asNonEmptyString(rawEntry.recovered_address) ??
      asNonEmptyString(rawEntry.recovered_url) ??
      asNonEmptyString(rawEntry.recoveredUrl) ??
      asNonEmptyString(rawEntry.new_url) ??
      undefined;
    const rawRecoverySource =
      asNonEmptyString(rawEntry.recovery_source) ??
      asNonEmptyString(rawEntry.recoveredSource) ??
      asNonEmptyString(rawEntry.source);
    const recoveredSource = rawRecoverySource
      ? (RECOVERY_SOURCE_LABEL[rawRecoverySource.toLowerCase()] ?? rawRecoverySource)
      : undefined;

    const explicitNote =
      asNonEmptyString(rawEntry.note) ??
      asNonEmptyString(rawEntry.detail) ??
      asNonEmptyString(rawEntry.reason);

    let defaultNote = "Checked during this run.";
    if (state === "dead") {
      defaultNote = kind
        ? `${capitalize(kind)} link is no longer available.`
        : "Link is no longer available.";
    } else if (state === "could_not_check") {
      defaultNote = outageService
        ? `${outageService} was not reachable during this check.`
        : kind
          ? `${capitalize(kind)} link could not be checked.`
          : "Could not be checked during this run.";
    } else if (state === "recovered") {
      defaultNote = kind
        ? `${capitalize(kind)} link recovered from an archive.`
        : "Recovered from an archive.";
    } else if (state === "alive" || state === "works") {
      defaultNote = kind
        ? `${capitalize(kind)} link responded during this check.`
        : "Link responded during this check.";
    }

    const item: LinkItem = {
      label,
      url,
      note: explicitNote ?? defaultNote,
      recoveredUrl,
      recoveredSource,
    };

    if (state === "dead") {
      groups.dead.push(item);
    } else if (state === "could_not_check") {
      groups.couldNotCheck.push(item);
      if (outageService) {
        addOutage(outageService, outageTime ?? fallbackTimestamp);
      }
    } else if (state === "recovered") {
      groups.recovered.push(item);
    } else if (state === "alive" || state === "works") {
      groups.works.push(item);
    }
  };

  if (Array.isArray(rawLinks)) {
    for (const entry of rawLinks) {
      pushEntry(entry);
    }
  } else if (isRecord(rawLinks)) {
    codeLinkNotFound = Boolean(rawLinks.code_link_not_found);
    codeLinkNote = asNonEmptyString(rawLinks.code_link_note);

    if (Array.isArray(rawLinks.checked) && rawLinks.checked.length > 0) {
      for (const entry of rawLinks.checked) {
        pushEntry(entry);
      }
    } else if (isRecord(rawLinks.groups)) {
      const g = rawLinks.groups;
      if (Array.isArray(g.dead)) g.dead.forEach((entry) => pushEntry(entry, "dead"));
      if (Array.isArray(g.could_not_check)) {
        g.could_not_check.forEach((entry) => pushEntry(entry, "could_not_check"));
      }
      if (Array.isArray(g.recovered)) g.recovered.forEach((entry) => pushEntry(entry, "recovered"));
      if (Array.isArray(g.alive)) g.alive.forEach((entry) => pushEntry(entry, "alive"));
      if (Array.isArray(g.works)) g.works.forEach((entry) => pushEntry(entry, "works"));
    } else {
      if (Array.isArray(rawLinks.dead)) rawLinks.dead.forEach((entry) => pushEntry(entry, "dead"));
      const unchecked = rawLinks.could_not_check ?? rawLinks.couldNotCheck;
      if (Array.isArray(unchecked)) {
        unchecked.forEach((entry) => pushEntry(entry, "could_not_check"));
      }
      if (Array.isArray(rawLinks.recovered)) {
        rawLinks.recovered.forEach((entry) => pushEntry(entry, "recovered"));
      }
      const alive = rawLinks.alive ?? rawLinks.works;
      if (Array.isArray(alive)) alive.forEach((entry) => pushEntry(entry, "alive"));
      if (Array.isArray(rawLinks.items)) {
        rawLinks.items.forEach((entry) => pushEntry(entry));
      }
    }

    if (Array.isArray(rawLinks.outages)) {
      for (const entry of rawLinks.outages) {
        if (!isRecord(entry)) continue;
        const service = asNonEmptyString(entry.service);
        const at =
          asNonEmptyString(entry.at) ??
          asNonEmptyString(entry.outage_time) ??
          asNonEmptyString(entry.checked_at);
        if (service && at) {
          addOutage(service, at);
        }
      }
    }
  }

  const hasAny =
    groups.dead.length > 0 ||
    groups.couldNotCheck.length > 0 ||
    groups.recovered.length > 0 ||
    groups.works.length > 0 ||
    groups.outages.length > 0;

  return { groups, hasAny, codeLinkNotFound, codeLinkNote };
}

/** Map `summary.current_version` (or `run.current_version`) for the separate "Current version" block (R11.11). */
export function mapCurrentVersionResult(
  summary: Record<string, unknown>,
  reportRun: Record<string, unknown> | null,
  overallStatus: OverallStatus | null,
): CurrentVersionResult | null {
  const raw = summary.current_version ?? reportRun?.current_version;
  if (raw === null || raw === undefined) return null;

  if (typeof raw === "string") {
    const commit = asNonEmptyString(raw);
    if (!commit) return null;
    return {
      commit,
      status: null,
      note: DEFAULT_CURRENT_VERSION_NOTE,
      checkedAt: null,
    };
  }

  if (!isRecord(raw)) return null;
  const commit =
    asNonEmptyString(raw.commit) ??
    asNonEmptyString(raw.ref) ??
    asNonEmptyString(raw.revision) ??
    asNonEmptyString(raw.branch);
  let status =
    asNonEmptyString(raw.status) ??
    asNonEmptyString(raw.outcome) ??
    asNonEmptyString(raw.label) ??
    asNonEmptyString(raw.result);
  if (overallStatus === "data_missing" && status && DATA_MISSING_FORBIDDEN_LABELS.has(status)) {
    status = null;
  }
  const explicitNote = asNonEmptyString(raw.note) ?? asNonEmptyString(raw.summary);
  const checkedAt = asNonEmptyString(raw.checked_at);

  if (!commit && !status && !explicitNote) return null;

  return {
    commit,
    status,
    note: explicitNote ?? DEFAULT_CURRENT_VERSION_NOTE,
    checkedAt,
  };
}

/** Map publication date, date source ("journal date"/"preprint date") and revision note (R11.12). */
export function mapVersionUsed(
  summary: Record<string, unknown>,
  reportPaper: Record<string, unknown> | null,
  reportRun: Record<string, unknown> | null,
  paper: RawPaperRow | null,
): CurrentVersionInfo | null {
  const publishedOn =
    asIsoDate(summary.publication_date) ??
    asIsoDate(reportPaper?.publication_date) ??
    asIsoDate(paper?.publication_date);

  const rawDateSource =
    asNonEmptyString(summary.publication_date_source) ??
    asNonEmptyString(reportPaper?.publication_date_source) ??
    asNonEmptyString(paper?.publication_date_source);
  const dateSource = formatPublicationDateSource(rawDateSource);

  const revision = asNonEmptyString(summary.revision) ?? asNonEmptyString(reportRun?.revision);
  const revisionReason =
    asNonEmptyString(summary.revision_reason) ?? asNonEmptyString(summary.revision_note);

  if (!publishedOn && !revision && !revisionReason) return null;

  let revisionNote: string;
  if (revision && revisionReason) {
    revisionNote = `${revision} (${revisionReason})`;
  } else if (revisionReason) {
    revisionNote = revisionReason;
  } else if (revision) {
    revisionNote = revision;
  } else {
    revisionNote = "Not recorded";
  }

  return {
    publishedOn: publishedOn ?? "Not recorded",
    dateSource: dateSource ?? "recorded metadata",
    revisionNote,
  };
}

function outcomeFromReport(row: RawPulseReportRow): CheckOutcome {
  if (
    row.overall_status === "working" ||
    row.overall_status === "repairable" ||
    row.public_label === "Reproducible" ||
    row.public_label === "Reproducible with a tested fix"
  ) {
    return "beat";
  }
  return "flat";
}

/** Combine completed code-pulse/full-replication reports and check_failed runs into PulsePoints. */
export function buildReportPulsePoints(
  reports: readonly RawPulseReportRow[],
  failedRuns: readonly RawFailedRunRow[],
  maxPoints: number,
): PulsePoint[] {
  const events: { ts: string; outcome: CheckOutcome }[] = [];
  for (const row of reports) {
    if (row.checked_at) {
      events.push({ ts: row.checked_at, outcome: outcomeFromReport(row) });
    }
  }
  for (const run of failedRuns) {
    if (run.failed_at) {
      events.push({ ts: run.failed_at, outcome: "lift" });
    }
  }
  events.sort((a, b) => a.ts.localeCompare(b.ts));
  return events.slice(-maxPoints).map((event) => ({
    date: isoDate(event.ts),
    outcome: event.outcome,
  }));
}

function readBoardPulsePointsLimit(): number {
  try {
    return serverEnv().boardPulsePoints;
  } catch {
    return 12;
  }
}

/** Parse a readable `public.reports` row plus paper context into ReportPageData. */
export function mapReportRowToPageData(
  row: RawReportRow,
  paper: RawPaperRow | null,
  paperStatus: RawPaperStatusRow | null,
  pulsePoints: PulsePoint[],
): ReportPageData | null {
  if (!isRecord(row.report)) return null;
  const rawReport = row.report;
  const summary = isRecord(rawReport.summary) ? rawReport.summary : null;
  if (!summary) return null;

  const reportPaper = isRecord(rawReport.paper) ? rawReport.paper : null;
  const reportRun = isRecord(rawReport.run) ? rawReport.run : null;
  const codePulseSummary = isRecord(summary.code_pulse) ? summary.code_pulse : null;

  const overallStatus =
    asOverallStatus(summary.overall_status) ?? asOverallStatus(row.overall_status);
  const runType = asRunType(row.run_type);

  const requestedLevel =
    asVerificationLevel(summary.requested_level) ?? asVerificationLevel(reportRun?.requested_level);
  const achievedLevel =
    asVerificationLevel(summary.achieved_level) ??
    asVerificationLevel(row.achieved_level) ??
    asVerificationLevel(reportRun?.achieved_level);

  let publicLabel: string | null = row.confidential
    ? null
    : (asNonEmptyString(row.public_label) ??
      asNonEmptyString(summary.public_label) ??
      asNonEmptyString(codePulseSummary?.public_label) ??
      asNonEmptyString(paperStatus?.public_label));

  const reasonCode =
    asNonEmptyString(summary.reason_code) ??
    asNonEmptyString(row.reason_code) ??
    asNonEmptyString(codePulseSummary?.reason_code);

  let levelLabel = asNonEmptyString(summary.level_label);
  if (!levelLabel && achievedLevel !== null) {
    if (!(overallStatus === "data_missing" && achievedLevel >= 2)) {
      levelLabel = levelText(achievedLevel);
    }
  }

  // Enforce R11.8: a data_missing report never displays a forbidden label.
  if (overallStatus === "data_missing") {
    if (publicLabel && DATA_MISSING_FORBIDDEN_LABELS.has(publicLabel)) {
      publicLabel = null;
    }
    if (levelLabel && DATA_MISSING_FORBIDDEN_LABELS.has(levelLabel)) {
      levelLabel = null;
    }
  }

  const paperTitle =
    asNonEmptyString(paper?.title) ??
    asNonEmptyString(reportPaper?.title) ??
    "Untitled paper";

  const doi = asNonEmptyString(paper?.doi) ?? asNonEmptyString(reportPaper?.doi);
  const arxivId = asNonEmptyString(paper?.arxiv_id) ?? asNonEmptyString(reportPaper?.arxiv_id);

  const lastCheckFailedDate = paperStatus?.last_check_failed_at
    ? isoDate(paperStatus.last_check_failed_at)
    : null;

  const claimsResult = mapReportClaims(
    rawReport.result_comparison ?? rawReport.claims,
    overallStatus,
    achievedLevel,
  );
  const environment = mapReportEnvironment(rawReport.environment, achievedLevel);
  const links = mapReportLinks(rawReport.links, row.checked_at);
  const currentVersionResult = mapCurrentVersionResult(summary, reportRun, overallStatus);
  const versionUsed = mapVersionUsed(summary, reportPaper, reportRun, paper);
  const resurrectionSpecId = asNonEmptyString(rawReport.resurrection_spec_id);

  return {
    id: row.id,
    runId: row.run_id,
    paperId: row.paper_id,
    runType,
    confidential: row.confidential,
    paperTitle,
    doi,
    arxivId,
    checkedAt: row.checked_at,
    checkedDate: isoDate(row.checked_at),
    overallStatus,
    publicLabel,
    reasonCode,
    requestedLevel,
    achievedLevel,
    levelLabel,
    changesSincePrevious: asNonEmptyString(summary.changes_since_previous),
    repairableNote: asNonEmptyString(summary.repairable_note),
    lastCheckFailedDate,
    pulsePoints,
    findings: mapReportFindings(rawReport.findings),
    claims: claimsResult.claims,
    claimsEmptyNote: claimsResult.emptyNote,
    environment,
    links,
    currentVersionResult,
    versionUsed,
    resurrectionSpecId,
    pdfAvailable: row.pdf_state === "done" && Boolean(asNonEmptyString(row.pdf_key)),
    rawReport,
  };
}

function isSupabaseConfigured(): boolean {
  try {
    void publicEnv.supabaseUrl;
    void publicEnv.supabaseAnonKey;
    return true;
  } catch {
    return false;
  }
}

/**
 * Load one report visible to the current signed-in user through RLS.
 * Returns `not_found` for invalid UUIDs, unauthenticated callers, missing rows or rows hidden by
 * RLS (such as another space's confidential submission, R16.2).
 */
export const getReportById = cache(async (reportId: string): Promise<ReportQueryResult> => {
  if (!UUID_RE.test(reportId)) return { status: "not_found" };
  if (!isSupabaseConfigured()) return { status: "not_found" };

  const supabase = await createClient();

  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) return { status: "not_found" };

  const { data: reportData, error: reportError } = await supabase
    .from("reports")
    .select(
      "id, run_id, paper_id, run_type, schema_version, report, overall_status, reason_code, public_label, achieved_level, confidential, checked_at, pdf_state, pdf_key",
    )
    .eq("id", reportId)
    .maybeSingle();

  if (reportError || !reportData) return { status: "not_found" };
  const reportRow = reportData as RawReportRow;

  const maxPoints = readBoardPulsePointsLimit();

  const [paperResult, statusResult, historyResult, failedRunsResult] = await Promise.all([
    supabase
      .from("papers")
      .select("id, title, doi, arxiv_id, publication_date, publication_date_source")
      .eq("id", reportRow.paper_id)
      .maybeSingle(),
    supabase
      .from("paper_status")
      .select("paper_id, public_label, reason_code, last_check_failed_at")
      .eq("paper_id", reportRow.paper_id)
      .maybeSingle(),
    supabase
      .from("reports")
      .select("overall_status, public_label, checked_at")
      .eq("paper_id", reportRow.paper_id)
      .in("run_type", ["code_pulse", "full_replication"])
      .order("checked_at", { ascending: false })
      .limit(maxPoints),
    supabase
      .from("runs")
      .select("failed_at")
      .eq("paper_id", reportRow.paper_id)
      .eq("closed_reason", "check_failed")
      .not("failed_at", "is", null)
      .order("failed_at", { ascending: false })
      .limit(maxPoints),
  ]);

  const pulsePoints = buildReportPulsePoints(
    (historyResult.data ?? []) as RawPulseReportRow[],
    (failedRunsResult.data ?? []) as RawFailedRunRow[],
    maxPoints,
  );

  const mapped = mapReportRowToPageData(
    reportRow,
    (paperResult.data as RawPaperRow | null) ?? null,
    (statusResult.data as RawPaperStatusRow | null) ?? null,
    pulsePoints,
  );

  if (!mapped) return { status: "invalid", reportId: reportRow.id };
  return { status: "ok", data: mapped };
});
