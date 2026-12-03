import { Fragment } from "react";
import { labelKeyFor, LABELS } from "@/lib/labels";
import type { GlyphId, TagField } from "@/lib/types";
import { cn } from "@/lib/utils";
import { LabelGlyph } from "@/components/status/StatusBadge";

/**
 * The specimen tag: a die-cut gold tag with the paper's accession number, its current label and
 * specimen fields (collected, venue, repository, notebook, condition).
 *
 * The accession number is derived from real identifiers (publication date and DOI suffix, see
 * `accessionNumber` in lib/format.ts). Every text on the tag is set in gold-ink (8.0:1 on gold)
 * or gold-ink-soft (6.7:1), so the monospace path and the small field names pass WCAG AA.
 */

/** A path that may break after each slash instead of in the middle of a word. */
export function BreakablePath({ path }: { path: string }) {
  const parts = path.split("/");
  return (
    <>
      {parts.map((part, i) => (
        <Fragment key={`${i}-${part}`}>
          {part}
          {i < parts.length - 1 ? (
            <>
              /<wbr />
            </>
          ) : null}
        </Fragment>
      ))}
    </>
  );
}

export interface AccessionTagProps {
  accession: string;
  /** The public label text, verbatim. */
  label: string;
  fields: TagField[];
  /** Heading level of the label. */
  as?: "h2" | "h3";
  className?: string;
}

export function AccessionTag({ accession, label, fields, as: Heading = "h2", className }: AccessionTagProps) {
  const key = labelKeyFor(label);
  const glyph: GlyphId = key ? LABELS[key].glyph : "none";

  return (
    <section className={cn("tag-die px-5 pt-9 pb-5 sm:px-6", className)} aria-label="Specimen tag">
      <p className="text-sm font-medium text-gold-ink-soft">Accession number</p>
      <p className="font-mono text-[0.8125rem] leading-snug font-medium wrap-anywhere">{accession}</p>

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
                "m-0 text-[0.9375rem] leading-snug wrap-anywhere tabular-nums",
                f.mono && "font-mono text-[0.8125rem]",
              )}
            >
              {f.path ? <BreakablePath path={f.value} /> : f.value}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
