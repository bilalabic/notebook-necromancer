import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";

import {
  countByLabel,
  type SearchParamsInput,
} from "@/components/board/board-filter";
import { BoardFilters } from "@/components/board/BoardFilters";
import { BoardTable } from "@/components/board/BoardTable";
import { EmptyState } from "@/components/common/EmptyState";
import { TYPE_LABEL } from "@/components/targets/detect-format";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { LEVELS } from "@/lib/labels";
import {
  applyOwnBoardFilters,
  buildOwnBoardHref,
  getOwnBoard,
  hasExtraOwnBoardFilters,
  parseOwnBoardFilters,
  type FindingsFilter,
  type LevelFilter,
} from "@/lib/queries/board";
import { createClient } from "@/lib/supabase/server";

export const metadata: Metadata = {
  title: "Your pulse board",
  description:
    "Papers across your monitored targets, with verbatim status labels, open findings counts and a pen line of the last 12 checks.",
};

type PageProps = { searchParams: Promise<SearchParamsInput> };

const SELECT_CLASS =
  "h-11 rounded-md border border-rule-strong bg-well px-3 text-base text-ink transition-colors hover:border-ink focus-visible:border-ink md:h-10 md:text-sm";

const LEVEL_OPTIONS: readonly { value: LevelFilter; label: string }[] = [
  { value: "all", label: "All levels" },
  { value: "0", label: `Level 0, ${LEVELS[0]}` },
  { value: "1", label: `Level 1, ${LEVELS[1]}` },
  { value: "2", label: `Level 2, ${LEVELS[2]}` },
  { value: "3", label: `Level 3, ${LEVELS[3]}` },
  { value: "unchecked", label: "Not checked yet" },
];

const FINDINGS_OPTIONS: readonly { value: FindingsFilter; label: string }[] = [
  { value: "all", label: "Any findings" },
  { value: "open", label: "Has open findings" },
  { value: "none", label: "No open findings" },
];

/**
 * Signed-in user's pulse board (`/board`, web-panel R9.1–R9.7).
 *
 * Follows the structure of `app/explore/page.tsx` and streams behind `app/board/loading.tsx`
 * because it reads `searchParams` and the user session. Reuses `BoardFilters`, `BoardTable` and
 * `EmptyState` unchanged.
 */
export default async function BoardPage({ searchParams }: PageProps) {
  const filters = parseOwnBoardFilters(await searchParams);

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();

  if (!user) {
    const returnPath = buildOwnBoardHref(filters);
    redirect(`/sign-in?next=${encodeURIComponent(returnPath)}`);
  }

  const { targets, rows: allRows } = await getOwnBoard(supabase, user.id);
  const rows = applyOwnBoardFilters(allRows, filters);
  const counts = countByLabel(allRows, filters.board.query);
  const extraActive = hasExtraOwnBoardFilters(filters);

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl max-w-[22em] font-semibold">Your pulse board</h1>
          <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
            Papers across your monitored targets. Each row shows the verbatim label from the latest
            finished check, open findings from the latest report and a pen line of the last 12
            checks.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <Button asChild variant="outline">
            <Link href="/targets">Your targets</Link>
          </Button>
          <Button asChild>
            <Link href="/targets/new">Add target</Link>
          </Button>
        </div>
      </header>

      {targets.length === 0 ? (
        <EmptyState
          title="No monitored targets yet"
          className="mt-8"
          action={
            <Button asChild>
              <Link href="/targets/new">Add target</Link>
            </Button>
          }
        >
          <p>
            Add a paper, person, institution or sub-unit. Once resolved, its papers appear on your
            board with their status labels and pulse lines.
          </p>
        </EmptyState>
      ) : (
        <>
          <BoardFilters
            value={filters.board}
            counts={counts}
            basePath="/board"
            className="mt-8"
          />

          <form
            key={buildOwnBoardHref(filters)}
            action="/board"
            method="get"
            aria-label="Filter by target, verification level and open findings"
            className="mt-4 flex flex-wrap items-end gap-x-4 gap-y-3 border-t border-rule pt-4"
          >
            {filters.board.label !== "all" ? (
              <input type="hidden" name="label" value={filters.board.label} />
            ) : null}
            {filters.board.query !== "" ? (
              <input type="hidden" name="q" value={filters.board.query} />
            ) : null}
            {filters.board.sort !== "recent" ? (
              <input type="hidden" name="sort" value={filters.board.sort} />
            ) : null}

            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="board-target">Target</Label>
              <select
                id="board-target"
                name="target"
                defaultValue={filters.targetId}
                className={`${SELECT_CLASS} max-w-full min-w-48`}
              >
                <option value="all">All targets</option>
                {targets.map((target) => (
                  <option key={target.id} value={target.id}>
                    {TYPE_LABEL[target.type]}: {target.identifier}
                  </option>
                ))}
              </select>
            </div>

            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="board-level">Verification level</Label>
              <select
                id="board-level"
                name="level"
                defaultValue={filters.level}
                className={`${SELECT_CLASS} min-w-48`}
              >
                {LEVEL_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="grid min-w-0 gap-1.5">
              <Label htmlFor="board-findings">Open findings</Label>
              <select
                id="board-findings"
                name="findings"
                defaultValue={filters.findings}
                className={`${SELECT_CLASS} min-w-44`}
              >
                {FINDINGS_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button type="submit" variant="outline">
                Apply filters
              </Button>
              {extraActive ? (
                <Button asChild variant="ghost">
                  <Link href="/board">Reset filters</Link>
                </Button>
              ) : null}
            </div>
          </form>

          <BoardTable
            rows={rows}
            total={allRows.length}
            basePath="/board"
            className="mt-8"
          />
        </>
      )}
    </div>
  );
}
