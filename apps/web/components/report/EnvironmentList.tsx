import type { EnvironmentEntry } from "@/lib/types";
import { BreakableText } from "@/components/common/BreakableText";
import { CopyButton } from "@/components/common/CopyButton";

/** The environment of a check as term and detail pairs, with a copy button for the plain text. */
export function EnvironmentList({
  entries,
  headingId = "environment-title",
}: {
  entries: EnvironmentEntry[];
  headingId?: string;
}) {
  const text = entries.map((e) => `${e.term}: ${e.detail}`).join("\n");
  return (
    <section aria-labelledby={headingId} className="min-w-0">
      <h3 id={headingId} className="text-lg">
        Environment
      </h3>
      <dl className="mt-3 grid gap-3">
        {entries.map((e) => (
          <div key={e.term} className="min-w-0">
            <dt className="text-sm text-ink-soft">{e.term}</dt>
            <dd className="m-0 text-[0.9375rem] break-words">
              <BreakableText text={e.detail} />
            </dd>
          </div>
        ))}
      </dl>
      <CopyButton text={text} label="Copy environment" className="mt-4" />
    </section>
  );
}
