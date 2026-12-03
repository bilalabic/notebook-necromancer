import { GLYPHS, LABELS, labelKeyFor } from "@/lib/labels";
import type { GlyphId } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * A public label with its glyph. The text is the label exactly as the data holds it; the glyph
 * is a second cue (shape), and colour is a third. Status never rests on colour alone.
 */

const glyphSize = {
  sm: "h-3.5 w-9",
  md: "h-[1.125rem] w-12",
  lg: "h-7 w-[4.6rem]",
} as const;

export type StatusSize = keyof typeof glyphSize;

export function LabelGlyph({
  glyph,
  size = "md",
  className,
}: {
  glyph: GlyphId;
  size?: StatusSize;
  className?: string;
}) {
  const shape = GLYPHS[glyph];
  return (
    <svg
      viewBox="0 0 48 18"
      aria-hidden="true"
      focusable="false"
      className={cn(
        "shrink-0 fill-none stroke-current stroke-[1.6] [stroke-linecap:round] [stroke-linejoin:round]",
        glyphSize[size],
        className,
      )}
    >
      <path d={shape.d} strokeDasharray={shape.dash} />
    </svg>
  );
}

export interface StatusBadgeProps {
  /** The public label text from the data, shown as is. */
  label: string;
  size?: StatusSize;
  showGlyph?: boolean;
  className?: string;
}

const textSize = {
  sm: "text-sm",
  md: "text-base",
  lg: "text-xl",
} as const;

export function StatusBadge({ label, size = "md", showGlyph = true, className }: StatusBadgeProps) {
  const key = labelKeyFor(label);
  const spec = key ? LABELS[key] : null;
  const glyph: GlyphId = spec ? spec.glyph : "none";
  const tone = spec ? spec.glyphClass : "text-ink-soft";

  return (
    <span className={cn("inline-flex items-center gap-2.5 text-ink", textSize[size], className)}>
      {showGlyph ? <LabelGlyph glyph={glyph} size={size} className={tone} /> : null}
      <span className="font-medium">{label}</span>
    </span>
  );
}
