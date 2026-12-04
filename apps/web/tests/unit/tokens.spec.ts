// Covers web-panel R19: the colour, contrast, theme and motion tokens of DESIGN.md sections 2
// and 8 exist in app/globals.css with the documented values, and nothing outside globals.css
// paints with a raw colour.
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

import { expect, test } from "@playwright/test";

import { beatDelay, duration, easeInOut, easeOut } from "../../lib/motion";

const WEB = resolve(__dirname, "../..");
const GLOBALS_PATH = join(WEB, "app/globals.css");
const globals = readFileSync(GLOBALS_PATH, "utf8");

// ---------------------------------------------------------------- DESIGN.md section 2

/** Token to hex, as documented in DESIGN.md section 2. */
const TOKENS = {
  ground: "#1e1913",
  surface: "#28211a",
  raised: "#322a21",
  well: "#16120d",
  ink: "#eee4cf",
  "ink-soft": "#b9ac93",
  rule: "#4a4033",
  "rule-strong": "#85775f",
  verdigris: "#86cdb4",
  gold: "#cfa85f",
  "gold-ink": "#1d1708",
  "gold-ink-soft": "#2f2615",
  rose: "#e2a1a6",
} as const;
type Token = keyof typeof TOKENS;

/** The shadcn variables that map onto the tokens (DESIGN.md section 2, last paragraph). */
const SHADCN_MAP: Record<string, Token> = {
  background: "ground",
  foreground: "ink",
  card: "surface",
  popover: "raised",
  primary: "ink",
  muted: "well",
  "muted-foreground": "ink-soft",
  border: "rule",
  input: "rule-strong",
  ring: "verdigris",
  destructive: "rose",
};

/** The text of the first block that starts at `selector {`, braces balanced. */
function blockOf(css: string, selector: string): string {
  const start = css.indexOf(`${selector} {`);
  if (start < 0) throw new Error(`no ${selector} block in globals.css`);
  let depth = 0;
  for (let i = css.indexOf("{", start); i < css.length; i++) {
    if (css[i] === "{") depth++;
    if (css[i] === "}" && --depth === 0) return css.slice(css.indexOf("{", start) + 1, i);
  }
  throw new Error(`unbalanced ${selector} block in globals.css`);
}

/** `--name: value;` declarations of a block, comments removed. */
function declarations(block: string): Map<string, string> {
  const out = new Map<string, string>();
  const clean = block.replace(/\/\*[\s\S]*?\*\//g, "");
  for (const m of clean.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) out.set(m[1], m[2].trim());
  return out;
}

const root = declarations(blockOf(globals, ":root"));
const themeInline = declarations(blockOf(globals, "@theme inline"));

// ---------------------------------------------------------------- WCAG 2 contrast

function luminance(hex: string): number {
  const channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const [r, g, b] = channels.map((c) =>
    c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4),
  );
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** Text pairs of DESIGN.md section 2 with the documented ratio. `min` is the WCAG 2 AA bar. */
const PAIRS: { fg: Token; bg: Token; ratio: number; min: 4.5 | 3 }[] = [
  { fg: "ink", bg: "ground", ratio: 13.8, min: 4.5 },
  { fg: "ink", bg: "surface", ratio: 12.6, min: 4.5 },
  { fg: "ink", bg: "well", ratio: 14.8, min: 4.5 },
  { fg: "ink-soft", bg: "ground", ratio: 7.8, min: 4.5 },
  { fg: "ink-soft", bg: "surface", ratio: 7.1, min: 4.5 },
  { fg: "ink-soft", bg: "raised", ratio: 6.3, min: 4.5 },
  { fg: "rule-strong", bg: "ground", ratio: 4.0, min: 3 },
  { fg: "rule-strong", bg: "surface", ratio: 3.6, min: 3 },
  { fg: "rule-strong", bg: "raised", ratio: 3.2, min: 3 },
  { fg: "verdigris", bg: "ground", ratio: 9.5, min: 4.5 },
  { fg: "gold-ink", bg: "gold", ratio: 8.0, min: 4.5 },
  { fg: "gold-ink-soft", bg: "gold", ratio: 6.7, min: 4.5 },
  { fg: "rose", bg: "ground", ratio: 8.2, min: 4.5 },
];

test.describe("Covers web-panel R19: colour tokens (DESIGN.md section 2)", () => {
  for (const [name, hex] of Object.entries(TOKENS)) {
    test(`--${name} is ${hex} in :root`, () => {
      expect(root.get(`--${name}`)?.toLowerCase()).toBe(hex);
    });

    test(`--${name} is mapped for Tailwind as --color-${name}`, () => {
      expect(themeInline.get(`--color-${name}`)).toBe(`var(--${name})`);
    });
  }

  for (const [variable, token] of Object.entries(SHADCN_MAP)) {
    test(`shadcn --${variable} maps onto the ${token} token`, () => {
      expect(root.get(`--${variable}`)).toBe(`var(--${token})`);
      expect(themeInline.get(`--color-${variable}`)).toBe(`var(--${variable})`);
    });
  }

  test("no colour other than the documented tokens is declared in :root", () => {
    const hexes = [...root.entries()].filter(([, value]) => /^#[0-9a-f]{3,8}$/i.test(value));
    expect(hexes.map(([name]) => name.slice(2)).sort()).toEqual(Object.keys(TOKENS).sort());
  });
});

test.describe("Covers web-panel R19: contrast ratios computed from the hexes", () => {
  for (const { fg, bg, ratio, min } of PAIRS) {
    test(`${fg} on ${bg} is ${ratio} to 1 and meets ${min} to 1`, () => {
      const computed = contrast(TOKENS[fg], TOKENS[bg]);
      expect(computed).toBeGreaterThanOrEqual(min);
      expect(Math.round(computed * 10) / 10).toBe(ratio);
    });
  }

  test("ink on raised, and ground text on a verdigris fill, meet AA (the globals.css notes)", () => {
    expect(contrast(TOKENS.ink, TOKENS.raised)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(TOKENS.ground, TOKENS.verdigris)).toBeGreaterThanOrEqual(4.5);
  });

  test("the contrast helper reproduces the WCAG 2 extremes", () => {
    expect(contrast("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrast("#777777", "#777777")).toBeCloseTo(1, 5);
  });
});

// ---------------------------------------------------------------- dark is the only theme

test.describe("Covers web-panel R19: dark is the only theme (R19.1)", () => {
  test("globals.css declares color-scheme dark and no light variant", () => {
    expect(blockOf(globals, ":root")).toMatch(/^\s*color-scheme:\s*dark;/m);
    expect(globals).not.toMatch(/prefers-color-scheme/);
    expect(globals).not.toMatch(/data-theme/);
    expect(globals).not.toMatch(/\.light\b/);
    expect(globals).not.toMatch(/color-scheme\s*:\s*(light|normal)/);
    // The only theme selector is the dark variant shadcn components use.
    const variants = [...globals.matchAll(/@custom-variant\s+(\w+)/g)].map((m) => m[1]);
    expect(variants).toEqual(["dark"]);
  });

  test("the root layout is dark and has no theme switch", () => {
    const layout = readFileSync(join(WEB, "app/layout.tsx"), "utf8");
    expect(layout).toMatch(/<html[^>]*className=\{`dark /);
    expect(layout).toMatch(/colorScheme:\s*"dark"/);
    expect(layout).not.toMatch(/next-themes|ThemeProvider|ThemeToggle|setTheme/);
  });

  test("no component imports a theme switch", () => {
    const offenders = sourceFiles(join(WEB, "components"))
      .concat(sourceFiles(join(WEB, "app")))
      .filter((file) => /next-themes|useTheme|ThemeProvider/.test(readFileSync(file, "utf8")))
      .map((file) => relative(WEB, file).replaceAll("\\", "/"));
    expect(offenders).toEqual([]);
  });
});

// ---------------------------------------------------------------- motion tokens (section 8)

/** CSS duration of a `--dur-*` token, in seconds. */
function seconds(value: string | undefined): number {
  const m = /^(\d+(?:\.\d+)?)(ms|s)$/.exec(value ?? "");
  if (!m) throw new Error(`not a duration: ${value}`);
  return m[2] === "ms" ? Number(m[1]) / 1000 : Number(m[1]);
}

/** The four numbers of `cubic-bezier(a, b, c, d)`. */
function bezier(value: string | undefined): number[] {
  const m = /^cubic-bezier\(([^)]+)\)$/.exec(value ?? "");
  if (!m) throw new Error(`not a cubic-bezier: ${value}`);
  return m[1].split(",").map((n) => Number(n.trim()));
}

const DURATION_MS = {
  press: 90,
  hover: 150,
  list: 260,
  page: 320,
  ticker: 900,
  beat: 1200,
  live: 2400,
} as const;

test.describe("Covers web-panel R19: motion tokens (DESIGN.md section 8)", () => {
  for (const [name, ms] of Object.entries(DURATION_MS)) {
    test(`--dur-${name} is ${ms}ms and equals lib/motion.ts duration.${name}`, () => {
      expect(root.get(`--dur-${name}`)).toBe(`${ms}ms`);
      const fromCss = seconds(root.get(`--dur-${name}`));
      expect(duration[name as keyof typeof duration]).toBeCloseTo(fromCss, 6);
      expect(duration[name as keyof typeof duration]).toBeCloseTo(ms / 1000, 6);
    });
  }

  test("lib/motion.ts has no duration without a --dur-* token", () => {
    expect(Object.keys(duration).sort()).toEqual(Object.keys(DURATION_MS).sort());
  });

  test("--ease-out equals easeOut and is cubic-bezier(0.22, 0.7, 0.2, 1)", () => {
    expect(bezier(root.get("--ease-out"))).toEqual([...easeOut]);
    expect([...easeOut]).toEqual([0.22, 0.7, 0.2, 1]);
  });

  test("--ease-in-out equals easeInOut and is cubic-bezier(0.65, 0, 0.35, 1)", () => {
    expect(bezier(root.get("--ease-in-out"))).toEqual([...easeInOut]);
    expect([...easeInOut]).toEqual([0.65, 0, 0.35, 1]);
  });

  test("the beat starts 300 ms after the page, as the CSS default says", () => {
    expect(beatDelay).toBeCloseTo(0.3, 6);
    expect(globals).toMatch(/var\(--beat-delay,\s*300ms\)/);
  });

  test("the default Tailwind transition is the hover duration with ease-out", () => {
    const theme = declarations(blockOf(globals, "@theme"));
    expect(seconds(theme.get("--default-transition-duration"))).toBeCloseTo(duration.hover, 6);
    expect(bezier(theme.get("--default-transition-timing-function"))).toEqual([...easeOut]);
  });

  test("reduced motion is handled in CSS, and nothing transitions all", () => {
    expect(globals).toMatch(/@media\s*\(prefers-reduced-motion:\s*reduce\)/);
    expect(globals).not.toMatch(/transition(-property)?\s*:\s*all\b/);
  });
});

// ---------------------------------------------------------------- no raw colour outside globals.css

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) out.push(...sourceFiles(path));
    else if (/\.(tsx?|jsx?|mjs|css|mdx?)$/.test(name)) out.push(path);
  }
  return out;
}

const RAW_COLOUR = /#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(/g;

test.describe("Covers web-panel R19: components use tokens, never a raw colour", () => {
  test("no raw hex or colour function appears in components/ or app/ outside globals.css", () => {
    const hits: string[] = [];
    for (const file of [...sourceFiles(join(WEB, "components")), ...sourceFiles(join(WEB, "app"))]) {
      if (file === GLOBALS_PATH) continue;
      readFileSync(file, "utf8")
        .split("\n")
        .forEach((line, i) => {
          for (const m of line.matchAll(RAW_COLOUR)) {
            hits.push(`${relative(WEB, file).replaceAll("\\", "/")}:${i + 1}: ${m[0]}`);
          }
        });
    }
    expect(hits).toEqual([]);
  });

  test("the scan sees what it should: it matches hex and colour functions", () => {
    expect("fill: #1e1913;".match(RAW_COLOUR)).toEqual(["#1e1913"]);
    expect("color: #fff".match(RAW_COLOUR)).toEqual(["#fff"]);
    expect("color: rgb(0 0 0)".match(RAW_COLOUR)).toEqual(["rgb("]);
    expect('href="#main"'.match(RAW_COLOUR)).toBeNull();
    expect('href="#accession"'.match(RAW_COLOUR)).toBeNull();
  });

  test("the favicon, which cannot read CSS variables, paints only with the ground and verdigris tokens", () => {
    const svg = readFileSync(join(WEB, "app/icon.svg"), "utf8");
    const colours = [...new Set([...svg.matchAll(/#[0-9a-fA-F]{6}\b/g)].map((m) => m[0].toLowerCase()))];
    expect(colours.sort()).toEqual([TOKENS.ground, TOKENS.verdigris].sort());
  });
});
