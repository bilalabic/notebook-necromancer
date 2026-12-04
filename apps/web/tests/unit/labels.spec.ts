// Covers web-panel R19: the five public labels map to the glyph and the colour token of
// DESIGN.md section 3. lib/labels.ts never decides a label; it only maps verbatim text.
import { expect, test } from "@playwright/test";

import { GLYPHS, LABELS, LABEL_ORDER, labelKeyFor } from "../../lib/labels";

/** DESIGN.md section 3, "Status: five labels, five shapes". */
const SECTION_3 = [
  { text: "Reproducible", key: "reproducible", glyph: "beat", colour: "text-verdigris" },
  {
    text: "Reproducible with a tested fix",
    key: "reproducible_fixed",
    glyph: "fix",
    colour: "text-verdigris",
  },
  { text: "Code or data unavailable", key: "unavailable", glyph: "dash", colour: "text-ink" },
  { text: "Not automatically repairable", key: "not_repairable", glyph: "flat", colour: "text-ink" },
  { text: "Not checked yet", key: "not_checked", glyph: "none", colour: "text-ink-soft" },
] as const;

test.describe("Covers web-panel R19: label glyphs and colour tokens", () => {
  for (const row of SECTION_3) {
    test(`"${row.text}" maps to the ${row.glyph} glyph in ${row.colour}`, () => {
      const key = labelKeyFor(row.text);
      expect(key).toBe(row.key);
      const spec = LABELS[key!];
      expect(spec.text).toBe(row.text);
      expect(spec.key).toBe(row.key);
      expect(spec.glyph).toBe(row.glyph);
      expect(spec.glyphClass).toBe(row.colour);
    });
  }

  test("there are exactly five labels, in the documented order", () => {
    expect(LABEL_ORDER).toEqual(SECTION_3.map((r) => r.key));
    expect(Object.keys(LABELS).sort()).toEqual([...LABEL_ORDER].sort());
  });

  test("each label has its own glyph and a drawing for it", () => {
    const glyphs = LABEL_ORDER.map((key) => LABELS[key].glyph);
    expect(new Set(glyphs).size).toBe(5);
    expect(Object.keys(GLYPHS).sort()).toEqual([...glyphs].sort());
    for (const glyph of glyphs) {
      expect(GLYPHS[glyph].d.length).toBeGreaterThan(0);
    }
  });

  test("only the dashed glyph is drawn with a dash pattern", () => {
    for (const key of LABEL_ORDER) {
      const { glyph } = LABELS[key];
      if (glyph === "dash") expect(GLYPHS[glyph].dash).toBeTruthy();
      else expect(GLYPHS[glyph].dash).toBeUndefined();
    }
  });

  test("only the two reproducible labels use verdigris", () => {
    const verdigris = LABEL_ORDER.filter((key) => LABELS[key].glyphClass === "text-verdigris");
    expect(verdigris).toEqual(["reproducible", "reproducible_fixed"]);
  });

  test("an unknown text maps to null", () => {
    for (const text of [
      "",
      "Replicated on critical cells",
      "Fully replicated",
      "Link dead",
      "Could not be checked",
      "Last check failed on 2026-12-01",
      "reproducible",
      "REPRODUCIBLE",
      " Reproducible",
      "Reproducible ",
      "Reproducible with a fix",
    ]) {
      expect(labelKeyFor(text), JSON.stringify(text)).toBeNull();
    }
  });

  test("matching is verbatim: the label text is the key, not a computed value", () => {
    for (const key of LABEL_ORDER) {
      expect(labelKeyFor(LABELS[key].text)).toBe(key);
      expect(labelKeyFor(LABELS[key].text.toLowerCase())).toBeNull();
    }
  });
});
