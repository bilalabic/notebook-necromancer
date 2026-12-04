import { siteUrl } from "@/lib/env";
import { badgeDate, dayStart } from "@/lib/format";
import { GLYPHS, LABELS, labelKeyFor, type GlyphShape } from "@/lib/labels";

/**
 * Badge SVG rendering, text formatting and Markdown snippet helpers (web-panel R14, R14.5).
 *
 * Standalone SVG responses cannot read CSS custom properties from `app/globals.css`, so the
 * palette values below mirror `:root` tokens verbatim and `tests/unit/badge.spec.ts` asserts
 * exact equality. Labels come from stored data and are never computed here.
 */

export const BADGE_ISSUER = "Notebook Necromancer, Ilynt Labs";
export const BADGE_CRITERIA_PATH = "/badge/criteria";
export const BADGE_LEFT_LABEL = "Necromancer";
export const BADGE_PREFIX = `${BADGE_LEFT_LABEL}: `;
export const DEFAULT_BADGE_TEXT = `${BADGE_PREFIX}Not checked yet`;

/** Colours mirrored from `app/globals.css` `:root` tokens (DESIGN.md section 2). */
export const BADGE_COLORS = {
  well: "#16120d",
  surface: "#28211a",
  ink: "#eee4cf",
  "ink-soft": "#b9ac93",
  "rule-strong": "#85775f",
  verdigris: "#86cdb4",
} as const;

/** Payload returned by `public.public_badge(p uuid)` for a public paper. */
export interface BadgePayload {
  badge_text: string;
  checked_at: string | null;
}

export interface FormattedBadge {
  left: string;
  label: string;
  date: string | null;
  right: string;
  full: string;
}

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const XML_CONTROL_CHARS = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;

/** Check whether a route segment is a syntactically valid UUID before calling `public_badge`. */
export function isValidPaperUuid(value: string): boolean {
  return UUID_PATTERN.test(value);
}

/** Escape text for safe inclusion in SVG element bodies and quoted attributes. */
export function escapeXml(value: string): string {
  return value
    .replace(XML_CONTROL_CHARS, "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

/** Parse the JSON payload of `public.public_badge`; returns `null` when the paper is not public. */
export function parseBadgePayload(raw: unknown): BadgePayload | null {
  if (raw === null || raw === undefined || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const record = raw as Record<string, unknown>;
  const badgeText =
    typeof record.badge_text === "string" && record.badge_text.trim() !== ""
      ? record.badge_text
      : DEFAULT_BADGE_TEXT;
  const checkedAt =
    typeof record.checked_at === "string" && record.checked_at.trim() !== ""
      ? record.checked_at
      : null;
  return { badge_text: badgeText, checked_at: checkedAt };
}

function safeBadgeDate(iso: string | null): string | null {
  if (!iso || iso.trim() === "") return null;
  const trimmed = iso.trim();
  if (!/^\d{4}-\d{2}-\d{2}/.test(trimmed)) return null;
  const ms = dayStart(trimmed);
  if (!Number.isFinite(ms)) return null;
  return badgeDate(trimmed);
}

/** Split `badge_text` and optional `checked_at` into the left, right and full accessible text. */
export function formatBadgeText(badgeText: string, checkedAt: string | null): FormattedBadge {
  const cleanText = badgeText.replace(XML_CONTROL_CHARS, "").trim();
  const label = cleanText.startsWith(BADGE_PREFIX)
    ? cleanText.slice(BADGE_PREFIX.length)
    : cleanText || "Not checked yet";
  const date = safeBadgeDate(checkedAt);
  const right = date ? `${label}, ${date}` : label;
  const full = `${BADGE_PREFIX}${right}`;
  return { left: BADGE_LEFT_LABEL, label, date, right, full };
}

/** Build the copyable Markdown snippet embedding `/badge/<id>` and linking to `/p/<id>`. */
export function badgeMarkdownSnippet(
  paperId: string,
  label: string,
  date: string | null,
  baseUrl?: string,
): string {
  const formatted = formatBadgeText(label, date);
  const origin = (baseUrl && baseUrl.trim() !== "" ? baseUrl : siteUrl()).replace(/\/+$/, "");
  const encodedId = encodeURIComponent(paperId);
  const alt = formatted.full.replaceAll("[", "\\[").replaceAll("]", "\\]");
  return `[![${alt}](${origin}/badge/${encodedId})](${origin}/p/${encodedId})`;
}

function glyphForLabel(label: string): { shape: GlyphShape; stroke: string } {
  const key = labelKeyFor(label);
  const spec = key ? LABELS[key] : null;
  const glyphId = spec ? spec.glyph : "none";
  const stroke =
    spec?.glyphClass === "text-verdigris"
      ? BADGE_COLORS.verdigris
      : spec?.glyphClass === "text-ink"
        ? BADGE_COLORS.ink
        : BADGE_COLORS["ink-soft"];
  return { shape: GLYPHS[glyphId], stroke };
}

/** Conservative character width estimate (px at 12px serif) so text never clips across renderers. */
function estimateTextWidth(text: string): number {
  let width = 0;
  for (const ch of text) {
    if ("ilIjtfr1.,:;!|' ".includes(ch)) {
      width += 4.2;
    } else if ("mwMW".includes(ch)) {
      width += 9.8;
    } else if (ch >= "A" && ch <= "Z") {
      width += 8.0;
    } else {
      width += 6.7;
    }
  }
  return width;
}

/** Render a standalone Archive-after-hours badge SVG from a `public_badge` payload. */
export function renderBadgeSvg(payload: BadgePayload): string {
  const { left, label, right, full } = formatBadgeText(payload.badge_text, payload.checked_at);
  const { shape, stroke } = glyphForLabel(label);

  const height = 28;
  const leftPadding = 12;
  const rightPadding = 12;
  const glyphWidth = 24;
  const glyphGap = 8;

  const leftWidth = Math.max(96, Math.ceil(estimateTextWidth(left) + leftPadding * 2));
  const rightTextWidth = Math.ceil(estimateTextWidth(right));
  const rightWidth = Math.max(
    96,
    10 + glyphWidth + glyphGap + rightTextWidth + rightPadding,
  );
  const totalWidth = leftWidth + rightWidth;

  const glyphX = leftWidth + 10;
  const textX = glyphX + glyphWidth + glyphGap;

  const escapedFull = escapeXml(full);
  const escapedLeft = escapeXml(left);
  const escapedRight = escapeXml(right);
  const dashAttr = shape.dash ? ` stroke-dasharray="${escapeXml(shape.dash)}"` : "";

  return [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${totalWidth}" height="${height}" viewBox="0 0 ${totalWidth} ${height}" role="img" aria-label="${escapedFull}">`,
    `  <title>${escapedFull}</title>`,
    `  <defs>`,
    `    <clipPath id="badge-clip">`,
    `      <rect width="${totalWidth}" height="${height}" rx="3"/>`,
    `    </clipPath>`,
    `  </defs>`,
    `  <g clip-path="url(#badge-clip)">`,
    `    <rect width="${leftWidth}" height="${height}" fill="${BADGE_COLORS.well}"/>`,
    `    <rect x="${leftWidth}" width="${rightWidth}" height="${height}" fill="${BADGE_COLORS.surface}"/>`,
    `    <line x1="${leftWidth}" y1="0" x2="${leftWidth}" y2="${height}" stroke="${BADGE_COLORS["rule-strong"]}" stroke-width="1"/>`,
    `  </g>`,
    `  <g transform="translate(${glyphX} 9.5) scale(0.5)" fill="none" stroke="${stroke}" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">`,
    `    <path d="${shape.d}"${dashAttr}/>`,
    `  </g>`,
    `  <g font-family='Georgia, "Iowan Old Style", "Palatino Linotype", serif' font-size="12" text-rendering="geometricPrecision">`,
    `    <text x="${leftWidth / 2}" y="18" text-anchor="middle" fill="${BADGE_COLORS.ink}" font-weight="600">${escapedLeft}</text>`,
    `    <text x="${textX}" y="18" text-anchor="start" fill="${BADGE_COLORS.ink}">${escapedRight}</text>`,
    `  </g>`,
    `  <rect x="0.5" y="0.5" width="${totalWidth - 1}" height="${height - 1}" rx="2.5" fill="none" stroke="${BADGE_COLORS["rule-strong"]}" stroke-width="1"/>`,
    `</svg>`,
  ].join("\n");
}
