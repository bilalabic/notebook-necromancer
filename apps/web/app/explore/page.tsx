import type { Metadata } from "next";
import { connection } from "next/server";

import {
  applyBoardFilters,
  countByLabel,
  parseBoardFilters,
  type SearchParamsInput,
} from "@/components/board/board-filter";
import { BoardFilters } from "@/components/board/BoardFilters";
import { BoardTable } from "@/components/board/BoardTable";
import { PublicCountersBar } from "@/components/landing/PublicCountersBar";
import { serverEnv } from "@/lib/env";
import { fetchPublicBoard, fetchPublicCounters } from "@/lib/queries/public-board";

export const metadata: Metadata = {
  title: "Public board",
  description:
    "Papers whose published code and data are re-checked on a schedule, with the label from the latest finished check and a pen line of the last 12 checks.",
};

type PageProps = { searchParams: Promise<SearchParamsInput> };

/** Public pulse board (web-panel R10, R10.11): reads public_board() and public_counters(). */
export default async function ExplorePage({ searchParams }: PageProps) {
  await connection();
  const env = serverEnv();
  const [rawParams, { rows: allRows }, counters] = await Promise.all([
    searchParams,
    fetchPublicBoard({ pulseLimit: env.boardPulsePoints }),
    fetchPublicCounters(),
  ]);

  const filters = parseBoardFilters(rawParams);
  const rows = applyBoardFilters(allRows, filters);
  const counts = countByLabel(allRows, filters.query);

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="grid gap-x-12 gap-y-6 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-end">
        <div className="min-w-0">
          <h1 className="max-w-[22em] text-2xl font-semibold">Public board</h1>
          <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
            The code and data published with these papers, checked again on a schedule. Each row
            shows the label from the latest finished check and a pen line of the last 12 checks: a
            beat where the notebook ran, a tick on a flat line where it did not run, a gap where a
            check did not finish.
          </p>
        </div>

        <PublicCountersBar initial={counters} refreshIntervalS={env.landingCounterRefreshS} />
      </header>

      <BoardFilters value={filters} counts={counts} basePath="/explore" className="mt-8" />

      <BoardTable rows={rows} total={allRows.length} basePath="/explore" className="mt-8" />
    </div>
  );
}
