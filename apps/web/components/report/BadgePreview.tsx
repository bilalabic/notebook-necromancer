import Link from "next/link";

import { CopyButton } from "@/components/common/CopyButton";
import { BADGE_CRITERIA_PATH, badgeMarkdownSnippet, formatBadgeText } from "@/lib/badge";

/**
 * The README badge preview and copyable embed snippet: "Necromancer" and the label with the date
 * of the run that produced it. Outlined, with both halves in the same ground, so it reads without
 * the colour. When `paperId` is given, the copy button copies the Markdown snippet pointing at
 * `/badge/[paperId]` and `/p/[paperId]`.
 */
export function BadgePreview({
  label,
  date,
  headingId = "badge-title",
  paperId,
  siteBaseUrl,
}: {
  label: string;
  /** `YYYY-MM-DD` or ISO instant of the run behind the label. */
  date: string | null;
  headingId?: string;
  /** Public paper identifier used to build the embeddable Markdown snippet. */
  paperId?: string;
  /** Optional origin override for absolute badge and paper links. */
  siteBaseUrl?: string;
}) {
  const { right, full } = formatBadgeText(label, date);
  const markdown = paperId ? badgeMarkdownSnippet(paperId, label, date, siteBaseUrl) : null;

  return (
    <section aria-labelledby={headingId} className="min-w-0">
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
      {markdown ? (
        <pre
          tabIndex={0}
          aria-label="Badge Markdown snippet"
          className="scroll-x mt-3 max-w-full min-w-0 rounded-md border border-rule bg-well px-3 py-2 text-xs text-ink [--scroll-cover:var(--well)]"
        >
          <code>{markdown}</code>
        </pre>
      ) : null}
      <div>
        <CopyButton
          text={markdown ?? full}
          label={markdown ? "Copy badge Markdown" : "Copy badge text"}
          className="mt-3"
        />
      </div>
      <p className="mt-2.5 text-sm text-ink-soft">
        <Link className="link" href={BADGE_CRITERIA_PATH}>
          Badge criteria
        </Link>
      </p>
    </section>
  );
}
