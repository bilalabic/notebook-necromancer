import { badgeDate } from "@/lib/format";
import { CopyButton } from "@/components/common/CopyButton";

/**
 * The README badge as text: "Necromancer" and the label with the date of the run that produced
 * it. Outlined, with both halves in the same ground, so it reads without the colour.
 */
export function BadgePreview({
  label,
  date,
  headingId = "badge-title",
}: {
  label: string;
  /** `YYYY-MM-DD` of the run behind the label. */
  date: string | null;
  headingId?: string;
}) {
  const right = date ? `${label}, ${badgeDate(date)}` : label;
  const full = `Necromancer: ${right}`;
  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="text-lg">
        Badge
      </h3>
      <p
        role="img"
        aria-label={`Badge: ${full}`}
        className="mt-3 inline-flex max-w-full flex-wrap overflow-hidden rounded-md border border-rule-strong text-sm leading-snug"
      >
        <span className="border-r border-rule-strong bg-well px-2.5 py-1.5 font-medium text-ink">
          Necromancer
        </span>
        <span className="bg-surface px-2.5 py-1.5 text-ink">{right}</span>
      </p>
      <div>
        <CopyButton text={full} label="Copy badge text" className="mt-3" />
      </div>
    </section>
  );
}
