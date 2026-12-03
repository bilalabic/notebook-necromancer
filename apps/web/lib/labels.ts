import type {
  ClaimVerdict,
  GlyphId,
  LabelKey,
  PublicLabel,
  StageId,
  VerificationLevel,
} from "@/lib/types";

/**
 * Labels come from data and are shown verbatim. This file only maps a label to its glyph and
 * its colour token. It never decides a label and never adds one.
 */

export interface LabelSpec {
  key: LabelKey;
  text: PublicLabel;
  glyph: GlyphId;
  /** Tailwind text class for the glyph. The label text is always full ink. */
  glyphClass: string;
  /** One plain sentence for legends and the design page. */
  meaning: string;
}

export const LABELS: Record<LabelKey, LabelSpec> = {
  reproducible: {
    key: "reproducible",
    text: "Reproducible",
    glyph: "beat",
    glyphClass: "text-verdigris",
    meaning: "The notebook ran as published.",
  },
  reproducible_fixed: {
    key: "reproducible_fixed",
    text: "Reproducible with a tested fix",
    glyph: "fix",
    glyphClass: "text-verdigris",
    meaning: "The notebook runs after a plumbing fix that was tried in the sandbox.",
  },
  unavailable: {
    key: "unavailable",
    text: "Code or data unavailable",
    glyph: "dash",
    glyphClass: "text-ink",
    meaning: "Code or data the notebook needs could not be found.",
  },
  not_repairable: {
    key: "not_repairable",
    text: "Not automatically repairable",
    glyph: "flat",
    glyphClass: "text-ink",
    meaning: "The notebook does not run and no automatic fix worked.",
  },
  not_checked: {
    key: "not_checked",
    text: "Not checked yet",
    glyph: "none",
    glyphClass: "text-ink-soft",
    meaning: "No check has finished for this paper.",
  },
};

export const LABEL_ORDER: LabelKey[] = [
  "reproducible",
  "reproducible_fixed",
  "unavailable",
  "not_repairable",
  "not_checked",
];

export function labelKeyFor(text: string): LabelKey | null {
  for (const key of LABEL_ORDER) {
    if (LABELS[key].text === text) return key;
  }
  return null;
}

/** Glyph drawings, viewBox 0 0 48 18. Strokes only. */
export interface GlyphShape {
  d: string;
  dash?: string;
}

export const GLYPHS: Record<GlyphId, GlyphShape> = {
  beat: { d: "M2 12 H14 L17 14 L22 2 L27 17 L30 12 H34 C36 8 40 8 42 12 H46" },
  fix: {
    d: "M2 10 H15 M2 14 H15 M18 12 L20 14 L25 2 L30 17 L33 12 H37 C39 8 43 8 45 12 H46",
  },
  dash: { d: "M2 12 H46", dash: "5 4" },
  flat: { d: "M2 10 H46 M2 14 H46" },
  none: { d: "M24 3 V15 M17 15 H31" },
};

/** Verification levels. Names follow docs/product.md. */
export const LEVELS: Record<VerificationLevel, string> = {
  0: "Static check",
  1: "Code runs",
  2: "Critical cells checked",
  3: "Full replication",
};

export function levelText(level: VerificationLevel): string {
  return `${level}, ${LEVELS[level]}`;
}

/**
 * One word per specimen field across the product (tag, paper page, board, intake slip).
 * Published: the publication date. Condition: the level reached and the latest finished check.
 */
export const SPECIMEN_TERMS = {
  published: "Published",
  venue: "Venue",
  repository: "Repository",
  notebook: "Notebook",
  condition: "Condition",
} as const;

/** Text of the Condition field, for example "Level 1, Code runs. Checked 2026-12-01." */
export function conditionText(
  level: VerificationLevel | null,
  checkedAt: string | null,
): string {
  if (level === null || checkedAt === null) return "Not checked yet.";
  return `Level ${levelText(level)}. Checked ${checkedAt}.`;
}

/** Claim verdicts are lowercase and shown as the report wrote them. */
export const VERDICTS: ClaimVerdict[] = [
  "replicated",
  "partial",
  "not replicated",
  "could not be checked",
  "not compared yet",
];

/** Run timeline stages, in state-machine order. */
export const STAGES: { id: StageId; label: string }[] = [
  { id: "queued", label: "Queued" },
  { id: "resolving", label: "Resolving" },
  { id: "link_check", label: "Link check" },
  { id: "building_environment", label: "Building environment" },
  { id: "running", label: "Running" },
  { id: "repairing", label: "Repairing" },
  { id: "verifying", label: "Verifying" },
  { id: "reported", label: "Reported" },
];
