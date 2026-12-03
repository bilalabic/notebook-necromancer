import type { PaperRecord, PulseCheck, VerificationLevel } from "@/lib/types";

/**
 * Synthetic papers for the person and institution samples. Titles say they are synthetic. DOIs
 * use the Crossref test prefix 10.5555, and addresses use the reserved domain example.org, so
 * nothing here points at a real paper.
 */

function chk(
  key: string,
  n: number,
  date: string,
  outcome: PulseCheck["outcome"],
  note: string,
  level?: VerificationLevel,
  fixed?: boolean,
): PulseCheck {
  return { id: `${key}-c${n}`, n, date, outcome, note, level, fixed };
}

function synthetic(
  slot: number,
  title: string,
  publishedOn: string,
  partial: Pick<
    PaperRecord,
    | "label"
    | "reasonCode"
    | "levelReached"
    | "checkedAt"
    | "lastCheckFailedAt"
    | "badgeText"
    | "checks"
    | "historySummary"
  >,
): PaperRecord {
  const word = ["one", "two", "three", "four", "five"][slot - 1] ?? String(slot);
  return {
    id: `sample-${slot}`,
    title,
    venue: "Synthetic Journal of Sample Data",
    publishedOn,
    publishedNote: "synthetic",
    doi: `10.5555/synthetic-${slot}`,
    doiUrl: `https://example.org/synthetic/doi/${slot}`,
    paperUrl: `https://example.org/synthetic/paper-${word}`,
    repository: {
      name: `example.org/synthetic/repo-${word}`,
      url: `https://example.org/synthetic/repo-${word}`,
      license: null,
      lastPush: publishedOn,
      notebookCount: 1,
    },
    notebook: "analysis/synthetic.ipynb",
    running: null,
    report: null,
    dataKind: "synthetic",
    ...partial,
  };
}

export const syntheticPapers: PaperRecord[] = [
  synthetic(1, "Synthetic Sample Paper One: A Placeholder Study of Notebook Decay", "2019-03-01", {
    label: "Reproducible",
    reasonCode: "ran_as_published",
    levelReached: 1,
    checkedAt: "2026-11-16",
    lastCheckFailedAt: null,
    badgeText: "Necromancer: Reproducible",
    checks: [
      chk("s1", 1, "2026-10-19", "beat", "The notebook ran as published.", 1),
      chk("s1", 2, "2026-11-16", "beat", "The notebook ran as published.", 1),
    ],
    historySummary: "Two checks since October 2026. The notebook ran both times.",
  }),
  synthetic(2, "Synthetic Sample Paper Two: A Placeholder Study of Pinned Versions", "2020-07-15", {
    label: "Reproducible with a tested fix",
    reasonCode: "fix_tested",
    levelReached: 1,
    checkedAt: "2026-11-16",
    lastCheckFailedAt: null,
    badgeText: "Necromancer: Reproducible with a tested fix",
    checks: [
      chk("s2", 1, "2026-10-19", "flat", "The notebook stops at an unpinned install.", 0),
      chk("s2", 2, "2026-11-16", "beat", "Beats again. A tested fix pins the install.", 1, true),
    ],
    historySummary: "Two checks. The line lay flat once, then beat again after a tested fix.",
  }),
  synthetic(3, "Synthetic Sample Paper Three: A Placeholder Study of Missing Files", "2021-01-20", {
    label: "Not checked yet",
    reasonCode: null,
    levelReached: null,
    checkedAt: null,
    lastCheckFailedAt: null,
    badgeText: "Necromancer: Not checked yet",
    checks: [],
    historySummary: "No check has finished for this paper yet.",
  }),
  synthetic(4, "Synthetic Sample Paper Four: A Placeholder Study of Moved Datasets", "2018-09-10", {
    label: "Code or data unavailable",
    reasonCode: "data_missing",
    levelReached: 0,
    checkedAt: "2026-11-09",
    lastCheckFailedAt: null,
    badgeText: "Necromancer: Code or data unavailable",
    checks: [
      chk("s4", 1, "2026-10-12", "flat", "The data folder is not in the repository.", 0),
      chk("s4", 2, "2026-11-09", "flat", "Same stop.", 0),
    ],
    historySummary: "Two checks. The line lay flat both times: the notebook needs data that is not there.",
  }),
  synthetic(5, "Synthetic Sample Paper Five: A Placeholder Study of Old Interfaces", "2019-11-05", {
    label: "Not automatically repairable",
    reasonCode: "no_automatic_fix",
    levelReached: 0,
    checkedAt: "2026-11-23",
    lastCheckFailedAt: "2026-11-30",
    badgeText: "Necromancer: Not automatically repairable",
    checks: [
      chk("s5", 1, "2026-10-26", "flat", "The notebook stops at a removed interface.", 0),
      chk("s5", 2, "2026-11-23", "flat", "Same stop.", 0),
      chk("s5", 3, "2026-11-30", "lift", "Did not finish. An outage interrupted the check."),
    ],
    historySummary:
      "Three checks. The line lay flat twice. The latest check did not finish; the label is from the check before it.",
  }),
];
