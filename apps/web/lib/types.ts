/**
 * View types for the panel. They stay close to `public.public_board()`, `public.public_paper()`
 * and the report JSON in `.kiro/specs/web-panel/design.md` and `.kiro/specs/reports/design.md`,
 * with camelCase names. Components take these as props and never fetch; pages read fixtures from
 * `lib/demo/` until a later web-panel step swaps them for Supabase queries.
 *
 * Dates are ISO strings: `YYYY-MM-DD` for calendar dates, full ISO for instants. They are shown
 * as written, never rounded.
 */

/* ------------------------------------------------------------------ labels and levels */

/** The five public labels, verbatim. Text comes from data; the key only picks a glyph. */
export type PublicLabel =
  | "Reproducible"
  | "Reproducible with a tested fix"
  | "Code or data unavailable"
  | "Not automatically repairable"
  | "Not checked yet";

export type LabelKey =
  | "reproducible"
  | "reproducible_fixed"
  | "unavailable"
  | "not_repairable"
  | "not_checked";

/** Label glyphs. The pulse history has its own strokes and never reuses these. */
export type GlyphId = "beat" | "fix" | "dash" | "flat" | "none";

/** 0 static check, 1 smoke test, 2 critical cells, 3 full replication. */
export type VerificationLevel = 0 | 1 | 2 | 3;

/** Run final states from docs/product.md. */
export type FinalState = "working" | "repaired" | "unrepairable" | "data_missing";

/* ------------------------------------------------------------------ pulse history */

/**
 * How one check shows on the pulse history.
 * beat: the notebook ran. flat: the notebook did not run (pen keeps writing, one tick per check).
 * lift: the check did not finish (the pen lifts).
 */
export type CheckOutcome = "beat" | "flat" | "lift";

/** One point of `public_board().pulse_points`. */
export interface PulsePoint {
  date: string;
  outcome: CheckOutcome;
}

export interface PulseCheck extends PulsePoint {
  id: string;
  /** Check number within this paper, from 1. */
  n: number;
  /** One plain sentence about what happened. Shown in the checks table and in the margin notes. */
  note: string;
  level?: VerificationLevel;
  /** True when a tested fix made the notebook run in this check. */
  fixed?: boolean;
}

export type StageId =
  | "queued"
  | "resolving"
  | "link_check"
  | "building_environment"
  | "running"
  | "repairing"
  | "verifying"
  | "reported";

export type StageState = "done" | "running" | "waiting" | "skipped";

export interface TimelineStage {
  id: StageId;
  /** Display text, for example "Building environment". */
  label: string;
  state: StageState;
  /** Replaces the state word when present, for example "no claims at level 1". */
  note?: string;
}

/** A check that is running now. The live pulse shows only while this is set. */
export interface RunningCheck {
  n: number;
  startedAt: string;
  stageId: StageId;
  stageLabel: string;
}

/* ------------------------------------------------------------------ papers and board rows */

/** demo: real paper and repository facts, illustrative runs. synthetic: invented sample. */
export type DataKind = "demo" | "synthetic";

export interface RepositoryInfo {
  /** For example "schulter/EMOGI". */
  name: string;
  url: string;
  license: string | null;
  lastPush: string;
  notebookCount: number;
}

export interface PaperRecord {
  id: string;
  title: string;
  venue: string;
  publishedOn: string;
  /** For example "journal, first online". */
  publishedNote?: string;
  doi: string;
  doiUrl: string;
  paperUrl: string;
  repository: RepositoryInfo;
  /** The notebook the engine checks. */
  notebook: string;
  /** Verbatim public label from the data. */
  label: string;
  reasonCode: string | null;
  levelReached: VerificationLevel | null;
  checkedAt: string | null;
  lastCheckFailedAt: string | null;
  /** For example "Necromancer: Not checked yet". */
  badgeText: string;
  checks: PulseCheck[];
  running: RunningCheck | null;
  /** One or two sentences under "Pulse history". */
  historySummary: string;
  report: Report | null;
  dataKind: DataKind;
}

/** One row of the public board (`public.public_board()`), plus fields the board shows. */
export interface BoardRow {
  paperId: string;
  title: string;
  venue: string;
  publishedOn: string;
  doi: string;
  label: string;
  reasonCode: string | null;
  checkedAt: string | null;
  lastCheckFailedAt: string | null;
  badgeText: string;
  /** Oldest first. The sparkline draws the last 12. */
  pulse: PulsePoint[];
  levelReached: VerificationLevel | null;
  running: boolean;
  repositoryName: string;
  notebookCount: number;
  dataKind: DataKind;
}

export interface BoardCounters {
  publicPapers: number;
  /** Notebooks re-run in the 7 days before `asOf`. Computed, never invented. */
  rerunsThisWeek: number;
  /** Tested fixes that worked, counted from the checks. */
  testedFixes: number;
  asOf: string;
}

export type BoardSort = "recent" | "title" | "published";

export interface BoardFilterState {
  /** A label key, or "all". */
  label: LabelKey | "all";
  query: string;
  sort: BoardSort;
}

/* ------------------------------------------------------------------ report */

export interface DiffLine {
  kind: "add" | "del" | "ctx";
  text: string;
}

export interface EvidenceRow {
  /** Shown as code. */
  key: string;
  value: string;
}

export interface Evidence {
  caption: string;
  head: [string, string];
  rows: EvidenceRow[];
}

export type FixStatus = "tried_works" | "tried_no_effect" | "not_tried";

export interface FixInfo {
  description: string;
  /** Where the lines come from, for example "README install step". */
  target: string;
  diff: DiffLine[];
  status: FixStatus;
  /** For example "tried in sandbox, works". Comes from the report. */
  statusText: string;
  footnote: string;
}

export interface Finding {
  id: string;
  title: string;
  /** Cells and files are labeled plumbing or scientific before repair. */
  kind: "plumbing" | "scientific";
  whatBroke: string[];
  classNote: string;
  evidence: Evidence | null;
  fix: FixInfo | null;
  /** Scientific findings are never repaired; they are flagged for the author. */
  needsAuthorAttention: boolean;
}

export type ClaimVerdict =
  | "replicated"
  | "partial"
  | "not replicated"
  | "could not be checked"
  | "not compared yet";

export interface ClaimRow {
  id: string;
  text: string;
  kind: "quantitative" | "qualitative";
  verdict: ClaimVerdict;
  /** For example the budget text behind "could not be checked". */
  reason?: string;
}

export interface LinkItem {
  label: string;
  /** Shown as code when present. */
  url?: string;
  note: string;
  /** Recovered links carry the new address and where it came from. */
  recoveredUrl?: string;
  recoveredSource?: string;
}

export interface LinkOutage {
  service: string;
  at: string;
}

export interface LinkGroups {
  dead: LinkItem[];
  couldNotCheck: LinkItem[];
  recovered: LinkItem[];
  works: LinkItem[];
  outages: LinkOutage[];
}

export interface EnvironmentEntry {
  term: string;
  detail: string;
}

export interface CurrentVersionInfo {
  publishedOn: string;
  /** Where the publication date comes from. */
  dateSource: string;
  revisionNote: string;
}

export interface Report {
  id: string;
  checkNumber: number;
  checkedAt: string;
  finalState: FinalState;
  label: string;
  levelReached: VerificationLevel;
  findings: Finding[];
  claims: ClaimRow[];
  /** Said when `claims` is empty. */
  claimsNote: string;
  environment: EnvironmentEntry[];
  links: LinkGroups;
  stages: TimelineStage[];
  currentVersion: CurrentVersionInfo;
  badgeText: string;
  badgeDate: string;
  pdfAvailable: boolean;
}

/* ------------------------------------------------------------------ targets */

export type TargetType = "paper" | "person" | "institution" | "sub_unit";
export type Frequency = "daily" | "weekly" | "monthly" | "quarterly";
export type ChannelType = "slack" | "telegram" | "discord" | "none";

export interface TargetRow {
  id: string;
  type: TargetType;
  name: string;
  /** DOI, arXiv ID, ORCID iD, GitHub profile or ROR ID. */
  identifier: string;
  paperCount: number;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
  channel: ChannelType;
  lastCheckedAt: string | null;
  dataKind: DataKind;
}

/** The person or institution page. One component renders both. */
export interface TargetPageData {
  id: string;
  kind: "person" | "institution";
  name: string;
  identifier: { kind: "orcid" | "ror" | "none"; value: string } | null;
  /** The sample notice shown on the page. */
  sampleNote: string;
  papers: BoardRow[];
  monitoring: {
    linkFrequency: Frequency;
    codeFrequency: Frequency;
    channel: ChannelType;
  };
  subUnits: { name: string; paperCount: number }[];
}

/* ------------------------------------------------------------------ add-target form */

/** What client-side format detection recognises. The panel never calls the resolver. */
export type DetectedKind =
  | "doi"
  | "arxiv"
  | "notebook_url"
  | "orcid"
  | "github_profile"
  | "ror"
  | "name"
  | "unknown";

export interface DetectedFormat {
  kind: DetectedKind;
  /** The identifier in its canonical form, or the trimmed input when unknown. */
  normalized: string;
}

export interface AddTargetInput {
  type: TargetType;
  query: string;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
  channel: ChannelType;
  destination: string;
}

export type AddTargetStatus =
  | "idle"
  | "invalid"
  | "already_monitored"
  | "queued"
  | "daily_limit";

/** Return value of the stub Server Action; also the form's display state. */
export interface AddTargetState {
  status: AddTargetStatus;
  /** Name of the field that holds the problem, when there is one. */
  field?: "query" | "destination" | "linkFrequency" | "codeFrequency";
  message?: string;
  targetId?: string;
  /** For `daily_limit`: the date the request will run. */
  runOn?: string;
}

export type AddTargetAction = (
  previous: AddTargetState,
  formData: FormData,
) => Promise<AddTargetState>;

/* ------------------------------------------------------------------ shared UI shapes */

export interface TagField {
  term: string;
  value: string;
  /** Set in the code face (identifiers, paths). */
  mono?: boolean;
  /** Allow a line break after each slash (paths). */
  path?: boolean;
}

export interface NavItem {
  href: string;
  label: string;
}
