// Covers web-panel R14, R14.5, R19: badge SVG colour constants equal app/globals.css tokens,
// SVG text and attributes are escaped safely, dates reuse lib/format.ts badgeDate, never-checked
// papers show "Necromancer: Not checked yet" without a date, and Markdown snippets target /badge/.
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";

import { expect, test } from "@playwright/test";

import {
  BADGE_COLORS,
  BADGE_CRITERIA_PATH,
  BADGE_ISSUER,
  DEFAULT_BADGE_TEXT,
  badgeMarkdownSnippet,
  escapeXml,
  formatBadgeText,
  isValidPaperUuid,
  parseBadgePayload,
  renderBadgeSvg,
} from "../../lib/badge";
import { badgeDate } from "../../lib/format";
import { GLYPHS, LABELS, LABEL_ORDER } from "../../lib/labels";

const WEB = resolve(__dirname, "../..");
const GLOBALS_PATH = join(WEB, "app/globals.css");
const globals = readFileSync(GLOBALS_PATH, "utf8");

function rootTokens(css: string): Map<string, string> {
  const start = css.indexOf(":root {");
  if (start < 0) throw new Error("no :root block in globals.css");
  let depth = 0;
  let body = "";
  for (let i = css.indexOf("{", start); i < css.length; i++) {
    if (css[i] === "{") depth++;
    if (css[i] === "}" && --depth === 0) {
      body = css.slice(css.indexOf("{", start) + 1, i);
      break;
    }
  }
  const clean = body.replace(/\/\*[\s\S]*?\*\//g, "");
  const out = new Map<string, string>();
  for (const match of clean.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    out.set(match[1], match[2].trim().toLowerCase());
  }
  return out;
}

const cssTokens = rootTokens(globals);

test.describe("Covers web-panel R14, R19: badge SVG colours match app/globals.css tokens", () => {
  for (const [token, hex] of Object.entries(BADGE_COLORS)) {
    test(`BADGE_COLORS["${token}"] equals --${token} in globals.css`, () => {
      expect(cssTokens.get(`--${token}`)).toBe(hex.toLowerCase());
    });
  }

  test("badge SVG never uses gold (reserved for the specimen tag)", () => {
    const gold = cssTokens.get("--gold");
    expect(gold).toBeTruthy();
    expect(Object.values(BADGE_COLORS).map((c) => c.toLowerCase())).not.toContain(gold);
  });

  test("every hex colour emitted by renderBadgeSvg comes from BADGE_COLORS", () => {
    const allowed = new Set<string>(Object.values(BADGE_COLORS).map((c) => c.toLowerCase()));
    for (const key of LABEL_ORDER) {
      const svg = renderBadgeSvg({
        badge_text: `Necromancer: ${LABELS[key].text}`,
        checked_at: key === "not_checked" ? null : "2026-12-03T10:00:00Z",
      });
      const used = [...svg.matchAll(/#[0-9a-f]{6}\b/gi)].map((m) => m[0].toLowerCase());
      expect(used.length).toBeGreaterThan(0);
      for (const hex of used) {
        expect(allowed.has(hex), `unexpected colour ${hex} for ${key}`).toBe(true);
      }
    }
  });

  test("verdigris is used only for Reproducible and Reproducible with a tested fix", () => {
    const verdigris = BADGE_COLORS.verdigris.toLowerCase();
    for (const key of LABEL_ORDER) {
      const svg = renderBadgeSvg({
        badge_text: `Necromancer: ${LABELS[key].text}`,
        checked_at: key === "not_checked" ? null : "2026-12-03T10:00:00Z",
      }).toLowerCase();
      const shouldHaveVerdigris = key === "reproducible" || key === "reproducible_fixed";
      expect(svg.includes(verdigris), key).toBe(shouldHaveVerdigris);
    }
  });
});

test.describe("Covers web-panel R14, R14.5: badge SVG text, glyphs and dates", () => {
  test("renders each public status label with its glyph and formatted check date", () => {
    const iso = "2026-12-03T18:45:00Z";
    const expectedDate = badgeDate(iso);
    expect(expectedDate).toBe("Dec 3, 2026");

    for (const key of LABEL_ORDER) {
      if (key === "not_checked") continue;
      const spec = LABELS[key];
      const svg = renderBadgeSvg({
        badge_text: `Necromancer: ${spec.text}`,
        checked_at: iso,
      });
      expect(svg).toContain('xmlns="http://www.w3.org/2000/svg"');
      expect(svg).toContain('role="img"');
      expect(svg).toContain(`aria-label="Necromancer: ${spec.text}, ${expectedDate}"`);
      expect(svg).toContain(`<title>Necromancer: ${spec.text}, ${expectedDate}</title>`);
      expect(svg).toContain(">Necromancer<");
      expect(svg).toContain(`>${spec.text}, ${expectedDate}<`);
      expect(svg).toContain(`d="${GLYPHS[spec.glyph].d}"`);
      if (GLYPHS[spec.glyph].dash) {
        expect(svg).toContain(`stroke-dasharray="${GLYPHS[spec.glyph].dash}"`);
      } else {
        expect(svg).not.toContain("stroke-dasharray=");
      }
    }
  });

  test("shows Necromancer: Not checked yet with no date when badge row is absent (R14.5)", () => {
    const svg = renderBadgeSvg({
      badge_text: DEFAULT_BADGE_TEXT,
      checked_at: null,
    });
    expect(svg).toContain('aria-label="Necromancer: Not checked yet"');
    expect(svg).toContain("<title>Necromancer: Not checked yet</title>");
    expect(svg).toContain(">Not checked yet<");
    expect(svg).toContain(`d="${GLYPHS.none.d}"`);
    expect(svg).not.toMatch(/[A-Z][a-z]{2}\s+\d{1,2},\s+\d{4}/);
  });

  test("parseBadgePayload returns null for non-public papers and defaults missing text", () => {
    expect(parseBadgePayload(null)).toBeNull();
    expect(parseBadgePayload(undefined)).toBeNull();
    expect(parseBadgePayload("unexpected")).toBeNull();
    expect(parseBadgePayload([])).toBeNull();

    expect(parseBadgePayload({ badge_text: null, checked_at: null })).toEqual({
      badge_text: DEFAULT_BADGE_TEXT,
      checked_at: null,
    });
    expect(
      parseBadgePayload({
        badge_text: "Necromancer: Reproducible",
        checked_at: "2026-12-03T00:00:00Z",
      }),
    ).toEqual({
      badge_text: "Necromancer: Reproducible",
      checked_at: "2026-12-03T00:00:00Z",
    });
  });

  test("isValidPaperUuid accepts UUIDs and rejects non-UUID segments", () => {
    expect(isValidPaperUuid("00000000-0000-4000-8000-000000000001")).toBe(true);
    expect(isValidPaperUuid("ABCDEF12-3456-4789-ABCD-0123456789AB")).toBe(true);
    expect(isValidPaperUuid("")).toBe(false);
    expect(isValidPaperUuid("not-a-uuid")).toBe(false);
    expect(isValidPaperUuid("emogi")).toBe(false);
    expect(isValidPaperUuid("../badge")).toBe(false);
  });

  test("formatBadgeText tolerates blank or malformed dates without throwing", () => {
    expect(formatBadgeText("Necromancer: Reproducible", "")).toEqual({
      left: "Necromancer",
      label: "Reproducible",
      date: null,
      right: "Reproducible",
      full: "Necromancer: Reproducible",
    });
    expect(formatBadgeText("Reproducible", "not-a-date")).toEqual({
      left: "Necromancer",
      label: "Reproducible",
      date: null,
      right: "Reproducible",
      full: "Necromancer: Reproducible",
    });
  });
});

test.describe("Covers web-panel R14: XML escaping, Markdown snippet and criteria constants", () => {
  test("escapes all XML metacharacters and strips control characters in SVG text and attributes", () => {
    const hostile = 'Reproducible & <script>alert("x")</script> \'quote\'\u0000';
    expect(escapeXml(hostile)).toBe(
      "Reproducible &amp; &lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &#39;quote&#39;",
    );

    const svg = renderBadgeSvg({
      badge_text: `Necromancer: ${hostile}`,
      checked_at: "2026-12-03",
    });
    expect(svg).not.toContain("<script");
    expect(svg).not.toContain("\u0000");
    expect(svg).toContain("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;");
    expect(svg).toContain("&amp;");
    expect(svg).toContain("&#39;quote&#39;");
  });

  test("builds the Markdown snippet pointing at /badge/<id> and /p/<id>", () => {
    const id = "00000000-0000-4000-8000-0000000000b1";
    expect(badgeMarkdownSnippet(id, "Reproducible", "2026-12-03", "https://panel.example.test/")).toBe(
      `[![Necromancer: Reproducible, Dec 3, 2026](https://panel.example.test/badge/${id})](https://panel.example.test/p/${id})`,
    );
    expect(badgeMarkdownSnippet(id, "Not checked yet", null, "https://panel.example.test")).toBe(
      `[![Necromancer: Not checked yet](https://panel.example.test/badge/${id})](https://panel.example.test/p/${id})`,
    );
    expect(badgeMarkdownSnippet(id, "Label [test]", null, "https://panel.example.test")).toBe(
      `[![Necromancer: Label \\[test\\]](https://panel.example.test/badge/${id})](https://panel.example.test/p/${id})`,
    );
  });

  test("exports the documented issuer and criteria path", () => {
    expect(BADGE_ISSUER).toBe("Notebook Necromancer, Ilynt Labs");
    expect(BADGE_CRITERIA_PATH).toBe("/badge/criteria");
  });
});
