import { ArchiveRestoreIcon, CircleQuestionMarkIcon, Link2Icon, UnlinkIcon } from "lucide-react";
import type { LinkGroups, LinkItem } from "@/lib/types";
import { BreakableText } from "@/components/common/BreakableText";

/**
 * Links in separate groups. "Link dead" and "Could not be checked" are different states and never
 * share a group: dead means the address answered that it is gone or refused; could not be checked
 * means the engine could not tell (registration, an outage). Empty groups are not shown.
 */

function Group({
  title,
  icon,
  items,
  hint,
}: {
  title: string;
  icon: React.ReactNode;
  items: LinkItem[];
  hint?: string;
}) {
  if (items.length === 0) return null;
  return (
    <div className="mt-5 first:mt-0">
      <h4 className="flex items-center gap-2.5 border-b border-rule pb-2 text-base">
        {icon}
        {title}
      </h4>
      {hint ? <p className="mt-2 text-sm text-ink-soft">{hint}</p> : null}
      <ul>
        {items.map((item) => (
          <li key={`${item.label}-${item.url ?? ""}`} className="min-w-0 pt-3">
            {item.url ? (
              <code className="block font-medium break-words">
                <BreakableText text={item.url} />
              </code>
            ) : (
              <strong className="block font-medium">{item.label}</strong>
            )}
            <span className="block text-[0.9375rem] text-ink-soft">{item.note}</span>
            {item.recoveredUrl ? (
              <span className="block text-[0.9375rem]">
                New address:{" "}
                <code className="break-words">
                  <BreakableText text={item.recoveredUrl} />
                </code>
                {item.recoveredSource ? `, from ${item.recoveredSource}` : ""}
              </span>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

const icon = "size-4 shrink-0";

export function LinksSection({
  links,
  headingId = "links-title",
}: {
  links: LinkGroups;
  headingId?: string;
}) {
  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="text-lg">
        Links
      </h3>
      <div className="mt-3 max-w-[var(--measure)]">
        <Group
          title="Link dead"
          icon={<UnlinkIcon aria-hidden="true" className={icon} />}
          items={links.dead}
        />
        <Group
          title="Could not be checked"
          icon={<CircleQuestionMarkIcon aria-hidden="true" className={icon} />}
          items={links.couldNotCheck}
        />
        <Group
          title="Recovered from an archive"
          icon={<ArchiveRestoreIcon aria-hidden="true" className={icon} />}
          items={links.recovered}
        />
        <Group
          title="Link works"
          icon={<Link2Icon aria-hidden="true" className={icon} />}
          items={links.works}
        />
        {links.outages.length > 0 ? (
          <ul className="mt-4 text-sm text-ink-soft">
            {links.outages.map((o) => (
              <li key={`${o.service}-${o.at}`}>
                {o.service} was not reachable at <time dateTime={o.at}>{o.at}</time>. Links it
                serves are listed as could not be checked.
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </section>
  );
}
