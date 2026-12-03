import type { CurrentVersionInfo } from "@/lib/types";

/**
 * Which version of the paper's code the check used, and the date cutoff it held to. The date
 * cutoff is the publication date: no package newer than it is installed.
 */
export function CurrentVersion({
  info,
  headingId = "version-title",
}: {
  info: CurrentVersionInfo;
  headingId?: string;
}) {
  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="text-lg">
        Version used
      </h3>
      <dl className="mt-3">
        <div className="pb-2">
          <dt className="text-sm text-ink-soft">Publication date</dt>
          <dd className="m-0 text-[0.9375rem]">
            <time dateTime={info.publishedOn}>{info.publishedOn}</time>, from {info.dateSource}
          </dd>
        </div>
        <div className="border-t border-rule pt-2">
          <dt className="text-sm text-ink-soft">Revision</dt>
          <dd className="m-0 text-[0.9375rem]">{info.revisionNote}</dd>
        </div>
      </dl>
    </section>
  );
}
