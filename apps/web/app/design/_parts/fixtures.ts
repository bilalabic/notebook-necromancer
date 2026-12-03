import { STAGES, levelText } from "@/lib/labels";
import type {
  AddTargetState,
  ChannelType,
  ClaimRow,
  DiffLine,
  Finding,
  Frequency,
  LinkGroups,
  PaperRecord,
  PulsePoint,
  StageState,
  TagField,
  TargetType,
  TimelineStage,
} from "@/lib/types";

/**
 * Fixtures made for the design page only. Everything here is synthetic: no paper, number or
 * address comes from a real study, and addresses use the reserved domain example.org.
 */

/* ------------------------------------------------------------------ pulse samples */

function weekly(count: number): string[] {
  const start = Date.UTC(2026, 5, 1);
  return Array.from({ length: count }, (_, i) =>
    new Date(start + i * 7 * 86_400_000).toISOString().slice(0, 10),
  );
}

/** `b` beat, `f` flat, `l` lift: one letter per check, a week apart. */
export function series(pattern: string): PulsePoint[] {
  const dates = weekly(pattern.length);
  return pattern.split("").map((ch, i) => ({
    date: dates[i],
    outcome: ch === "b" ? "beat" : ch === "l" ? "lift" : "flat",
  }));
}

export const sparkSamples: { id: string; name: string; points: PulsePoint[]; running?: boolean }[] = [
  { id: "all-beats", name: "The notebook ran every time", points: series("bbbbbbbbbbbb") },
  { id: "all-flat", name: "The notebook did not run, a tick for each check", points: series("ffffffffffff") },
  { id: "lift", name: "One check did not finish", points: series("bbbblbbbbbbb") },
  { id: "fixed", name: "Flat, then beats again after a tested fix", points: series("ffffffbbbbbb") },
  { id: "short", name: "Fewer than 12 checks", points: series("ffb") },
  { id: "running", name: "A check is running now", points: series("bbbf"), running: true },
  { id: "none", name: "No check has finished", points: [] },
];

/* ------------------------------------------------------------------ specimen tag */

export function tagFieldsFor(paper: PaperRecord): TagField[] {
  const published = paper.publishedNote
    ? `${paper.publishedOn} (${paper.publishedNote})`
    : paper.publishedOn;
  const condition =
    paper.levelReached === null || paper.checkedAt === null
      ? "Not checked yet."
      : `Level ${levelText(paper.levelReached)}. Checked ${paper.checkedAt}.`;
  return [
    { term: "Published", value: published },
    { term: "Venue", value: paper.venue },
    {
      term: "Repository",
      value: paper.repository.url.replace(/^https?:\/\//, ""),
      mono: true,
      path: true,
    },
    { term: "Notebook", value: paper.notebook, mono: true, path: true },
    { term: "Condition", value: condition },
  ];
}

/** Text pairs on the gold tag, with the ratios computed from the hex values in globals.css. */
export const tagContrast: {
  id: string;
  text: string;
  fg: string;
  bg: string;
  ratio: string;
  used: string;
}[] = [
  {
    id: "ink",
    text: "gold-ink",
    fg: "#1d1708",
    bg: "#d9b45f",
    ratio: "9.0 to 1",
    used: "Label, accession number, field values, monospace repository and notebook paths",
  },
  {
    id: "soft",
    text: "gold-ink-soft",
    fg: "#33290c",
    bg: "#d9b45f",
    ratio: "7.3 to 1",
    used: "Field names (Published, Venue, Repository, Notebook, Condition) and the line above the number",
  },
];

/* ------------------------------------------------------------------ report parts */

export const designClaims: ClaimRow[] = [
  {
    id: "dc1",
    text: "Claim one, synthetic: the sample method scores above its baseline on the sample benchmark.",
    kind: "quantitative",
    verdict: "replicated",
  },
  {
    id: "dc2",
    text: "Claim two, synthetic: the sample method keeps part of its lead on the second sample benchmark.",
    kind: "quantitative",
    verdict: "partial",
  },
  {
    id: "dc3",
    text: "Claim three, synthetic: the sample method beats a second baseline.",
    kind: "quantitative",
    verdict: "not replicated",
  },
  {
    id: "dc4",
    text: "Claim four, synthetic: the sample method holds up on the larger sample benchmark.",
    kind: "quantitative",
    verdict: "could not be checked",
    reason: "The critical cells need more time than the budget for level 2 allows.",
  },
  {
    id: "dc5",
    text: "Claim five, synthetic: the sample figure shows a clear separation between two groups.",
    kind: "qualitative",
    verdict: "partial",
  },
  {
    id: "dc6",
    text: "Claim six, synthetic: the sample method is faster than its baseline.",
    kind: "quantitative",
    verdict: "not compared yet",
    reason: "Claims are compared from level 2.",
  },
];

export const designLinks: LinkGroups = {
  dead: [
    {
      label: "Dataset archive",
      url: "https://example.org/synthetic/data.zip",
      note: "The address answered that the file is gone, on 2026-11-30.",
    },
  ],
  couldNotCheck: [
    {
      label: "Supplement",
      url: "https://example.org/synthetic/supplement.pdf",
      note: "The host did not answer in time. This says nothing about the link itself.",
    },
  ],
  recovered: [
    {
      label: "Model weights",
      url: "https://example.org/synthetic/weights.bin",
      note: "The original address is gone. A copy exists in an archive.",
      recoveredUrl: "https://web.archive.org/web/2020/https://example.org/synthetic/weights.bin",
      recoveredSource: "the Wayback Machine",
    },
  ],
  works: [
    {
      label: "Repository",
      url: "https://example.org/synthetic/repo",
      note: "The address answered on 2026-11-30.",
    },
  ],
  outages: [{ service: "Software Heritage", at: "2026-11-30T09:12:00Z" }],
};

function diff(lines: [DiffLine["kind"], string][]): DiffLine[] {
  return lines.map(([kind, text]) => ({ kind, text }));
}

const syntheticFix = (
  status: "tried_no_effect" | "not_tried",
  statusText: string,
  footnote: string,
): NonNullable<Finding["fix"]> =>
  status === "tried_no_effect"
    ? {
        description: "Pin the plotting package to the version current on the publication date.",
        target: "requirements.txt",
        diff: diff([
          ["ctx", "numpy==1.19.5"],
          ["del", "plotsample"],
          ["add", "plotsample==0.4.2"],
        ]),
        status,
        statusText,
        footnote,
      }
    : {
        description: "Call the function under its current name.",
        target: "notebook cell 4",
        diff: diff([
          ["del", "plotsample.draw_old(frame)"],
          ["add", "plotsample.draw(frame)"],
        ]),
        status,
        statusText,
        footnote,
      };

/** Findings that show the fix states the EMOGI report does not: no effect, not tried, scientific. */
export const designFindings: Finding[] = [
  {
    id: "design-no-effect",
    title: "The plotting package is not pinned",
    kind: "plumbing",
    whatBroke: [
      "The requirements file names the plotting package without a version. The notebook stops at an import that the current release no longer has.",
    ],
    classNote: "Class: plumbing. The fix touches versions only.",
    evidence: null,
    fix: syntheticFix(
      "tried_no_effect",
      "tried in sandbox, no effect",
      "The pin installed, and the notebook stopped at the next import. The author may know the right version.",
    ),
    needsAuthorAttention: false,
  },
  {
    id: "design-not-tried",
    title: "The notebook calls a function that was renamed",
    kind: "plumbing",
    whatBroke: [
      "A cell calls a plotting function under its old name. The current release has it under a new name.",
    ],
    classNote: "Class: plumbing. The fix touches a name only.",
    evidence: null,
    fix: syntheticFix(
      "not_tried",
      "not tried yet",
      "This fix was written and has not run in the sandbox, so it is not offered as working.",
    ),
    needsAuthorAttention: false,
  },
  {
    id: "design-scientific",
    title: "A cell filters the sample data with a threshold",
    kind: "scientific",
    whatBroke: [
      "The cell drops rows by a rule that depends on a threshold. Necromancer does not change thresholds, formulas or data rules, so it tried no fix.",
    ],
    classNote: "Class: scientific. The cell was left as it is.",
    evidence: null,
    fix: null,
    needsAuthorAttention: true,
  },
];

/* ------------------------------------------------------------------ timeline */

function stages(states: StageState[], notes: Partial<Record<number, string>> = {}): TimelineStage[] {
  return STAGES.map((s, i) => ({
    id: s.id,
    label: s.label,
    state: states[i] ?? "waiting",
    note: notes[i],
  }));
}

/** A check in progress: three stages done, one running, the rest waiting. */
export const stagesRunning = stages([
  "done",
  "done",
  "done",
  "done",
  "running",
  "waiting",
  "waiting",
  "waiting",
]);

/** A finished check that needed no repair: the repair stage is skipped. */
export const stagesSkipped = stages(
  ["done", "done", "done", "done", "done", "skipped", "done", "done"],
  { 5: "not needed", 6: "no claims at level 1" },
);

/** A check that ended early: the stages after it were not reached. */
export const stagesEndedEarly = stages(
  ["done", "done", "done", "skipped", "skipped", "skipped", "skipped", "skipped"],
  {
    3: "stopped: package index not reachable",
    4: "not reached",
    5: "not reached",
    6: "not reached",
    7: "not reached",
  },
);

/* ------------------------------------------------------------------ add-target form states */

export type FormDemoKey =
  | "idle"
  | "invalid"
  | "invalid-destination"
  | "already"
  | "queued"
  | "limit";

export interface FormDemo {
  key: FormDemoKey;
  label: string;
  state: AddTargetState;
  type: TargetType;
  query: string;
  channel: ChannelType;
  destination: string;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
}

const base = {
  type: "paper" as const,
  query: "",
  channel: "none" as const,
  destination: "",
  linkFrequency: "weekly" as const,
  codeFrequency: "monthly" as const,
};

export const formDemos: FormDemo[] = [
  { ...base, key: "idle", label: "Idle", state: { status: "idle" } },
  {
    ...base,
    key: "invalid",
    label: "Invalid input",
    query: "not an identifier",
    state: {
      status: "invalid",
      field: "query",
      message: "Enter a DOI, an arXiv ID or a link to a notebook on GitHub, Kaggle or Colab.",
    },
  },
  {
    ...base,
    key: "invalid-destination",
    label: "Invalid destination",
    type: "person",
    query: "0000-0002-1825-0097",
    channel: "slack",
    destination: "hooks.slack.example/abc",
    state: {
      status: "invalid",
      field: "destination",
      message:
        "That is not a Slack webhook address. It starts with https://hooks.slack.com/services/.",
    },
  },
  {
    ...base,
    key: "already",
    label: "Already monitored",
    query: "10.1038/s42256-021-00325-y",
    state: {
      status: "already_monitored",
      targetId: "emogi",
      message: "This target is already monitored (EMOGI). Nothing was added.",
    },
  },
  {
    ...base,
    key: "queued",
    label: "Queued",
    query: "10.5555/synthetic-6",
    state: {
      status: "queued",
      targetId: "queued-paper-10-5555-synthetic-6",
      message:
        "Queued. The engine resolves the identifier next. The title and the first check appear once it has.",
    },
  },
  {
    ...base,
    key: "limit",
    label: "Daily limit reached",
    query: "10.5555/synthetic-7",
    state: {
      status: "daily_limit",
      runOn: "2026-12-04",
      message:
        "The limit of 10 new targets a day is reached. This request is held and runs on 2026-12-04.",
    },
  },
];
