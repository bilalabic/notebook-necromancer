import { labelKeyFor, LABELS } from "@/lib/labels";
import type { GlyphId, TagField } from "@/lib/types";
import { cn } from "@/lib/utils";
import { BreakableText } from "@/components/common/BreakableText";
import { LabelGlyph } from "@/components/status/StatusBadge";

/**
 * The specimen tag: a die-cut gold tag with the paper's accession number, its current label and
 * specimen fields (`SPECIMEN_TERMS` in lib/labels.ts: Published, Venue, Repository, Notebook,
 * Condition). Published is the publication date; Condition is the level reached plus the latest
 * finished check.
 *
 * The accession number is derived from real identifiers (publication date and DOI suffix, see
 * `accessionNumber` in lib/format.ts), and the tag says so. Every text on the tag is set in
 * gold-ink (8.0:1 on gold) or gold-ink-soft (6.7:1), so the monospace path and the small field
 * names pass WCAG AA.
 */

/** A path that may break after a slash, hyphen, dot or underscore, never mid-word. */
export function BreakablePath({ path }: { path: string }) {
  return <BreakableText text={path} />;
}

export interface AccessionTagProps {
  accession: string;
  /** The public label text, verbatim. */
  label: string;
  fields: TagField[];
  /** Heading level of the label. */
  as?: "h2" | "h3";
  /** True when `accession` is a sentence about a number still to come (the intake slip), not the number. */
  accessionPending?: boolean;
  className?: string;
}

export function AccessionTag({
  accession,
  label,
  fields,
  as: Heading = "h2",
  accessionPending = false,
  className,
}: AccessionTagProps) {
  const key = labelKeyFor(label);
  const glyph: GlyphId = key ? LABELS[key].glyph : "none";

  return (
    <section className={cn("tag-die px-5 pt-9 pb-5 sm:px-6", className)} aria-label="Specimen tag">
      <p className="text-sm font-medium text-gold-ink-soft">Necromancer accession</p>
      {accessionPending ? (
        // A pending slot is a sentence, set in the body face so it never reads as the value.
        <p className="text-[0.9375rem] leading-snug text-gold-ink-soft">{accession}</p>
      ) : (
        <>
          <p className="font-mono text-[0.8125rem] leading-snug font-medium break-words">
            <BreakableText text={accession} />
          </p>
          <p className="mt-0.5 text-[0.8125rem] leading-snug text-gold-ink-soft">
            From the publication date and the DOI.
          </p>
        </>
      )}

      <Heading className="mt-4 text-xl leading-[1.18] font-semibold text-pretty">
        <span className="sr-only">Current label: </span>
        {label}
      </Heading>
      <LabelGlyph glyph={glyph} size="lg" className="mt-3 text-gold-ink" />

      <dl className="mt-4">
        {fields.map((f) => (
          <div
            key={f.term}
            className="grid grid-cols-[5.75rem_minmax(0,1fr)] gap-x-3 border-t border-gold-ink/35 py-2"
          >
            <dt className="text-sm font-medium">{f.term}</dt>
            <dd
              className={cn(
                "m-0 min-w-0 text-[0.9375rem] leading-snug break-words tabular-nums",
                f.mono && "font-mono text-[0.8125rem]",
              )}
            >
              {f.path ? <BreakableText text={f.value} /> : f.value}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
