import type {
  BoardCounters,
  BoardRow,
  PaperRecord,
  TargetPageData,
  TargetRow,
} from "@/lib/types";
import { daysBetween } from "@/lib/format";
import { DEMO_TODAY, demoPapers } from "@/lib/demo/papers";
import { syntheticPapers } from "@/lib/demo/synthetic";

export { DEMO_TODAY, demoPapers, syntheticPapers };
export { emogiReport } from "@/lib/demo/emogi-report";

/**
 * Fixtures in one place. A later web-panel step replaces these functions with Supabase queries
 * (`public.public_board()`, `public.public_paper()`); the return types stay as they are.
 */

export const SAMPLE_PERSON_NOTE =
  "Sample person: ORCID's fictional test researcher; the papers are synthetic.";
export const SAMPLE_INSTITUTION_NOTE =
  "Sample institution: invented for this design; the papers are synthetic.";
export function toBoardRow(p: PaperRecord): BoardRow {
  return {
    paperId: p.id,
    title: p.title,
    venue: p.venue,
    publishedOn: p.publishedOn,
    doi: p.doi,
    label: p.label,
    reasonCode: p.reasonCode,
    checkedAt: p.checkedAt,
    lastCheckFailedAt: p.lastCheckFailedAt,
    badgeText: p.badgeText,
    pulse: p.checks.map(({ date, outcome }) => ({ date, outcome })),
    levelReached: p.levelReached,
    running: p.running !== null,
    repositoryName: p.repository.name,
    notebookCount: p.repository.notebookCount,
    dataKind: p.dataKind,
  };
}

/** Public board rows: the nine demo papers. */
export function getBoardRows(): BoardRow[] {
  return demoPapers.map(toBoardRow);
}

/** Any paper the pages can show: demo papers and the synthetic samples. */
export function getPaper(id: string): PaperRecord | null {
  return [...demoPapers, ...syntheticPapers].find((p) => p.id === id) ?? null;
}

export function getPaperIds(): string[] {
  return [...demoPapers, ...syntheticPapers].map((p) => p.id);
}

/** Counters computed from the fixtures, never invented. */
export function getBoardCounters(asOf: string = DEMO_TODAY): BoardCounters {
  let rerunsThisWeek = 0;
  let testedFixes = 0;
  for (const paper of demoPapers) {
    for (const check of paper.checks) {
      const age = daysBetween(check.date, asOf);
      if (check.outcome === "beat" && age >= 0 && age <= 6) rerunsThisWeek += 1;
      if (check.fixed === true) testedFixes += 1;
    }
  }
  return { publicPapers: demoPapers.length, rerunsThisWeek, testedFixes, asOf };
}

/* ------------------------------------------------------------------ targets */

const person: TargetPageData = {
  id: "sample-person",
  kind: "person",
  name: "Josiah Carberry",
  identifier: { kind: "orcid", value: "0000-0002-1825-0097" },
  sampleNote: SAMPLE_PERSON_NOTE,
  papers: syntheticPapers.slice(0, 3).map(toBoardRow),
  monitoring: { linkFrequency: "weekly", codeFrequency: "monthly", channel: "none" },
  subUnits: [],
};

const institution: TargetPageData = {
  id: "sample-institution",
  kind: "institution",
  name: "Sample Institute of Notebook Studies",
  identifier: null,
  sampleNote: SAMPLE_INSTITUTION_NOTE,
  papers: syntheticPapers.map(toBoardRow),
  monitoring: { linkFrequency: "weekly", codeFrequency: "quarterly", channel: "slack" },
  subUnits: [
    { name: "Synthetic Department of Sample Data", paperCount: 3 },
    { name: "Synthetic Reproducibility Lab", paperCount: 2 },
  ],
};

export function getTargetPage(id: string): TargetPageData | null {
  return [person, institution].find((t) => t.id === id) ?? null;
}

export function getTargetPageIds(): string[] {
  return [person.id, institution.id];
}

export const demoTargets: TargetRow[] = [
  {
    id: person.id,
    type: "person",
    name: person.name,
    identifier: "0000-0002-1825-0097",
    paperCount: person.papers.length,
    linkFrequency: "weekly",
    codeFrequency: "monthly",
    channel: "none",
    lastCheckedAt: "2026-11-16",
    dataKind: "synthetic",
  },
  {
    id: institution.id,
    type: "institution",
    name: institution.name,
    identifier: "no ROR ID",
    paperCount: institution.papers.length,
    linkFrequency: "weekly",
    codeFrequency: "quarterly",
    channel: "slack",
    lastCheckedAt: "2026-11-23",
    dataKind: "synthetic",
  },
  {
    id: "emogi",
    type: "paper",
    name: "EMOGI",
    identifier: "10.1038/s42256-021-00325-y",
    paperCount: 1,
    linkFrequency: "daily",
    codeFrequency: "weekly",
    channel: "telegram",
    lastCheckedAt: "2026-12-01",
    dataKind: "demo",
  },
  {
    id: "movie-scenes",
    type: "paper",
    name: "Towards story-based classification of movie scenes",
    identifier: "10.1371/journal.pone.0228579",
    paperCount: 1,
    linkFrequency: "weekly",
    codeFrequency: "monthly",
    channel: "discord",
    lastCheckedAt: "2026-11-30",
    dataKind: "demo",
  },
];
