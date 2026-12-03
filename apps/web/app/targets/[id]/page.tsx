import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { getTargetPage, getTargetPageIds } from "@/lib/demo";
import { plural } from "@/lib/format";
import type { ChannelType, Frequency, TargetPageData } from "@/lib/types";
import { IllustrativeNote } from "@/components/common/IllustrativeNote";
import {
  applyBoardFilters,
  countByLabel,
  parseBoardFilters,
  type SearchParamsInput,
} from "@/components/board/board-filter";
import { BoardFilters } from "@/components/board/BoardFilters";
import { BoardTable } from "@/components/board/BoardTable";

type PageProps = {
  params: Promise<{ id: string }>;
  searchParams: Promise<SearchParamsInput>;
};

export function generateStaticParams(): { id: string }[] {
  return getTargetPageIds().map((id) => ({ id }));
}

export async function generateMetadata({ params }: Pick<PageProps, "params">): Promise<Metadata> {
  const { id } = await params;
  const target = getTargetPage(id);
  if (!target) return { title: "Page not found" };
  return {
    title: target.name,
    description: `${plural(target.papers.length, "paper")} watched for ${target.name}, with the label from each paper's latest finished check.`,
  };
}

const frequencyText: Record<Frequency, string> = {
  daily: "Daily",
  weekly: "Weekly",
  monthly: "Monthly",
  quarterly: "Quarterly",
};

const channelText: Record<ChannelType, string> = {
  slack: "Slack",
  telegram: "Telegram",
  discord: "Discord",
  none: "None",
};

function identifierLine(target: TargetPageData): React.ReactNode {
  const id = target.identifier;
  if (id === null || id.kind === "none") {
    return <p className="text-ink-soft">No ROR ID given.</p>;
  }
  if (id.kind === "orcid") {
    return (
      <p>
        <span className="text-ink-soft">ORCID iD </span>
        <a className="link font-mono text-[0.9375rem]" href={`https://orcid.org/${id.value}`}>
          {id.value}
        </a>
      </p>
    );
  }
  return (
    <p>
      <span className="text-ink-soft">ROR ID </span>
      <a className="link font-mono text-[0.9375rem]" href={`https://ror.org/${id.value}`}>
        {id.value}
      </a>
    </p>
  );
}

export default async function TargetPage({ params, searchParams }: PageProps) {
  const { id } = await params;
  const target = getTargetPage(id);
  if (!target) notFound();

  const filters = parseBoardFilters(await searchParams);
  const rows = applyBoardFilters(target.papers, filters);
  const counts = countByLabel(target.papers, filters.query);
  const basePath = `/targets/${target.id}`;

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <section
        aria-labelledby="target-title"
        className="grid gap-x-12 gap-y-5 lg:grid-cols-[minmax(0,1fr)_var(--side)]"
      >
        <div className="grid content-start gap-3">
          <p className="text-sm text-ink-soft">
            {target.kind === "person" ? "Person" : "Institution"}
          </p>
          <h1 id="target-title" className="text-2xl max-w-[22em] font-semibold">
            {target.name}
          </h1>
          {identifierLine(target)}
          <p className="text-ink-soft">
            {plural(target.papers.length, "paper")} watched.
          </p>
          <IllustrativeNote>{target.sampleNote}</IllustrativeNote>
        </div>

        <aside
          aria-labelledby="monitoring-title"
          className="self-start rounded-md border border-rule bg-surface p-5"
        >
          <h2 id="monitoring-title" className="text-lg">
            Monitoring
          </h2>
          <dl className="mt-3 grid gap-y-2">
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Link checks</dt>
              <dd className="m-0">{frequencyText[target.monitoring.linkFrequency]}</dd>
            </div>
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Code checks</dt>
              <dd className="m-0">{frequencyText[target.monitoring.codeFrequency]}</dd>
            </div>
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Notifications</dt>
              <dd className="m-0">{channelText[target.monitoring.channel]}</dd>
            </div>
          </dl>

          {target.subUnits.length > 0 ? (
            <>
              <h3 className="mt-5 border-t border-rule pt-4 text-base">Sub-units</h3>
              <ul className="mt-2 grid list-none gap-2 p-0">
                {target.subUnits.map((unit) => (
                  <li key={unit.name} className="flex flex-wrap justify-between gap-x-4 text-sm">
                    <span>{unit.name}</span>
                    <span className="text-ink-soft">{plural(unit.paperCount, "paper")}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </aside>
      </section>

      <section aria-labelledby="papers-title" className="mt-12">
        <h2 id="papers-title" className="text-xl">
          Papers
        </h2>
        <BoardFilters value={filters} counts={counts} basePath={basePath} className="mt-5" />
        <BoardTable
          rows={rows}
          total={target.papers.length}
          basePath={basePath}
          emptyHeading="h3"
          className="mt-8"
        />
      </section>
    </div>
  );
}
