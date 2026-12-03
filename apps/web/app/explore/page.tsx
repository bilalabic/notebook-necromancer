import type { Metadata } from "next";
import { getBoardCounters, getBoardRows } from "@/lib/demo";
import { IllustrativeNote } from "@/components/common/IllustrativeNote";
import {
  applyBoardFilters,
  countByLabel,
  parseBoardFilters,
  type SearchParamsInput,
} from "@/components/board/board-filter";
import { BoardFilters } from "@/components/board/BoardFilters";
import { BoardTable } from "@/components/board/BoardTable";
import { LiveCounter } from "@/components/landing/LiveCounter";

export const metadata: Metadata = {
  title: "Public board",
  description:
    "Papers whose published code and data are re-checked on a schedule, with the label from the latest finished check and a pen line of the last 12 checks.",
};

type PageProps = { searchParams: Promise<SearchParamsInput> };

export default async function ExplorePage({ searchParams }: PageProps) {
  const filters = parseBoardFilters(await searchParams);
  const allRows = getBoardRows();
  const rows = applyBoardFilters(allRows, filters);
  const counts = countByLabel(allRows, filters.query);
  const counters = getBoardCounters();

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="grid gap-x-12 gap-y-6 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-end">
        <div>
          <h1 className="text-2xl max-w-[22em] font-semibold">Public board</h1>
          <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
            The code and data published with these papers, checked again on a schedule. Each row
            shows the label from the latest finished check and a pen line of the last 12 checks:
            a beat where the notebook ran, a tick on a flat line where it did not run, a gap where
            a check did not finish.
          </p>
        </div>

        <div>
          <dl className="grid grid-cols-3 gap-x-6 border-t border-rule pt-4 lg:min-w-[30rem] lg:border-t-0 lg:pt-0">
            <LiveCounter value={counters.publicPapers} label="Public papers" />
            <LiveCounter value={counters.rerunsThisWeek} label="Notebooks re-run this week" />
            <LiveCounter value={counters.testedFixes} label="Tested fixes" />
          </dl>
          <p className="mt-2 text-xs text-ink-soft">
            Counted from the check history of these papers up to{" "}
            <time dateTime={counters.asOf}>{counters.asOf}</time>.
          </p>
        </div>
      </header>

      <IllustrativeNote className="mt-6" />

      <BoardFilters value={filters} counts={counts} basePath="/explore" className="mt-8" />

      <BoardTable rows={rows} total={allRows.length} basePath="/explore" className="mt-8" />
    </div>
  );
}
