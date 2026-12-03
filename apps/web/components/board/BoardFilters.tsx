"use client";

import { Check } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useOptimistic, useRef, useTransition } from "react";
import type { BoardFilterState, BoardSort, LabelKey } from "@/lib/types";
import { LABEL_ORDER, LABELS } from "@/lib/labels";
import { cn } from "@/lib/utils";
import {
  filtersHref,
  isBoardSort,
  SORT_OPTIONS,
  type LabelCounts,
} from "@/components/board/board-filter";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/**
 * Filters for a board. The state is the URL: label chips are links, the search box and the sort
 * menu replace the URL. Without scripting the form still works as a plain GET form.
 * `value` and `counts` come from the server page (see `board-filter.ts`).
 */

export interface BoardFiltersProps {
  value: BoardFilterState;
  counts: LabelCounts;
  /** The page path the filters belong to, for example "/explore". */
  basePath: string;
  className?: string;
}

const SEARCH_DELAY_MS = 250;

const chipBase =
  "inline-flex min-h-10 items-center gap-2 rounded-md border px-3 text-sm text-ink transition-[color,background-color,border-color,transform] duration-150 active:translate-y-px motion-reduce:active:translate-y-0";

const fieldBase =
  "h-11 rounded-md border border-rule-strong bg-well px-3 text-base text-ink transition-colors hover:border-ink focus-visible:border-ink md:h-10 md:text-sm";

export function BoardFilters({ value, counts, basePath, className }: BoardFiltersProps) {
  const router = useRouter();
  const [, startTransition] = useTransition();
  const [sort, setSort] = useOptimistic<BoardSort>(value.sort);
  const inputRef = useRef<HTMLInputElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** The search text this component last wrote to the URL. */
  const written = useRef(value.query);
  const ids = useId();
  const searchId = `${ids}-search`;
  const hintId = `${ids}-hint`;
  const sortId = `${ids}-sort`;

  /* When the URL changes by another route (for example a "Clear filters" link), the box follows. */
  useEffect(() => {
    if (value.query === written.current) return;
    written.current = value.query;
    if (inputRef.current) inputRef.current.value = value.query;
  }, [value.query]);

  useEffect(() => {
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  function go(next: BoardFilterState): void {
    router.replace(filtersHref(basePath, next), { scroll: false });
  }

  function search(text: string): void {
    const query = text.trim();
    written.current = query;
    startTransition(() => go({ ...value, query }));
  }

  function onSearchInput(text: string): void {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => search(text), SEARCH_DELAY_MS);
  }

  function onSort(next: BoardSort): void {
    startTransition(() => {
      setSort(next);
      go({ ...value, sort: next });
    });
  }

  const chips: { key: LabelKey | "all"; text: string }[] = [
    { key: "all", text: "All papers" },
    ...LABEL_ORDER.map((key) => ({ key, text: LABELS[key].text })),
  ];

  return (
    <section aria-label="Filter and sort the papers" className={cn("grid gap-4", className)}>
      <form
        role="search"
        action={basePath}
        method="get"
        className="flex flex-wrap items-end gap-x-4 gap-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (timer.current) clearTimeout(timer.current);
          search(inputRef.current?.value ?? "");
        }}
      >
        <div className="grid w-full gap-1.5 sm:w-[22rem]">
          <Label htmlFor={searchId}>Search the papers</Label>
          <Input
            ref={inputRef}
            id={searchId}
            name="q"
            type="search"
            defaultValue={value.query}
            maxLength={200}
            autoComplete="off"
            aria-describedby={hintId}
            onChange={(event) => onSearchInput(event.currentTarget.value)}
          />
          <p id={hintId} className="text-xs text-ink-soft">
            Matches title, venue, DOI and repository.
          </p>
        </div>

        <div className="grid gap-1.5 self-start">
          <Label htmlFor={sortId}>Sort by</Label>
          <select
            id={sortId}
            name="sort"
            value={sort}
            className={cn(fieldBase, "min-w-48")}
            onChange={(event) => {
              const next = event.currentTarget.value;
              if (isBoardSort(next)) onSort(next);
            }}
          >
            {SORT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.text}
              </option>
            ))}
          </select>
        </div>

        {value.label !== "all" ? <input type="hidden" name="label" value={value.label} /> : null}
      </form>

      <nav aria-label="Filter by label">
        <ul className="m-0 flex list-none flex-wrap gap-2 p-0">
          {chips.map((chip) => {
            const active = value.label === chip.key;
            return (
              <li key={chip.key}>
                <Link
                  href={filtersHref(basePath, { ...value, label: chip.key })}
                  replace
                  scroll={false}
                  aria-current={active ? "true" : undefined}
                  className={cn(
                    chipBase,
                    active
                      ? "border-ink bg-ink/10 font-medium"
                      : "border-rule-strong hover:border-ink hover:bg-ink/10",
                  )}
                >
                  {active ? <Check aria-hidden="true" className="size-4 shrink-0" /> : null}
                  <span>{chip.text}</span>
                  <span className="font-mono text-xs text-ink-soft">{counts[chip.key]}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
    </section>
  );
}
