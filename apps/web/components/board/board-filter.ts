import { LABEL_ORDER, labelKeyFor } from "@/lib/labels";
import type { BoardFilterState, BoardRow, BoardSort, LabelKey } from "@/lib/types";

/**
 * Board filters as plain functions. The state lives in the URL search params (`label`, `q`,
 * `sort`); a param that is missing or invalid means its default. Server and client share these,
 * so this file has no "use client" and no React.
 */

export type SearchParamsInput = Record<string, string | string[] | undefined>;

export const DEFAULT_FILTERS: BoardFilterState = { label: "all", query: "", sort: "recent" };

export const SORT_OPTIONS: { value: BoardSort; text: string }[] = [
  { value: "recent", text: "Condition, last finished check" },
  { value: "title", text: "Title" },
  { value: "published", text: "Published" },
];

const QUERY_MAX = 200;

export type LabelCounts = Record<LabelKey | "all", number>;

export function isBoardSort(value: string): value is BoardSort {
  return SORT_OPTIONS.some((option) => option.value === value);
}

function isLabelKey(value: string): value is LabelKey {
  return LABEL_ORDER.some((key) => key === value);
}

function firstValue(value: string | string[] | undefined): string {
  if (Array.isArray(value)) return value[0] ?? "";
  return value ?? "";
}

export function parseBoardFilters(params: SearchParamsInput): BoardFilterState {
  const label = firstValue(params.label);
  const sort = firstValue(params.sort);
  return {
    label: isLabelKey(label) ? label : DEFAULT_FILTERS.label,
    query: firstValue(params.q).trim().slice(0, QUERY_MAX),
    sort: isBoardSort(sort) ? sort : DEFAULT_FILTERS.sort,
  };
}

/** Query string without the leading "?". Defaults are left out so the plain URL stays clean. */
export function filtersToSearch(state: BoardFilterState): string {
  const search = new URLSearchParams();
  if (state.label !== DEFAULT_FILTERS.label) search.set("label", state.label);
  if (state.query !== "") search.set("q", state.query);
  if (state.sort !== DEFAULT_FILTERS.sort) search.set("sort", state.sort);
  return search.toString();
}

export function filtersHref(basePath: string, state: BoardFilterState): string {
  const search = filtersToSearch(state);
  return search === "" ? basePath : `${basePath}?${search}`;
}

function matchesQuery(row: BoardRow, query: string): boolean {
  const terms = query.toLowerCase().split(/\s+/).filter((term) => term !== "");
  if (terms.length === 0) return true;
  const haystack = [row.title, row.venue, row.doi, row.repositoryName].join("\n").toLowerCase();
  return terms.every((term) => haystack.includes(term));
}

function compareTitle(a: BoardRow, b: BoardRow): number {
  return a.title.localeCompare(b.title, "en");
}

function compareRows(sort: BoardSort): (a: BoardRow, b: BoardRow) => number {
  switch (sort) {
    case "title":
      return compareTitle;
    case "published":
      return (a, b) => b.publishedOn.localeCompare(a.publishedOn) || compareTitle(a, b);
    case "recent":
      return (a, b) => {
        if (a.checkedAt === b.checkedAt) return compareTitle(a, b);
        if (a.checkedAt === null) return 1;
        if (b.checkedAt === null) return -1;
        return b.checkedAt.localeCompare(a.checkedAt) || compareTitle(a, b);
      };
  }
}

export function applyBoardFilters(rows: BoardRow[], state: BoardFilterState): BoardRow[] {
  return rows
    .filter((row) => matchesQuery(row, state.query))
    .filter((row) => state.label === "all" || labelKeyFor(row.label) === state.label)
    .sort(compareRows(state.sort));
}

/** How many rows each label chip would show, given the current search text. */
export function countByLabel(rows: BoardRow[], query: string): LabelCounts {
  const counts: LabelCounts = {
    all: 0,
    reproducible: 0,
    reproducible_fixed: 0,
    unavailable: 0,
    not_repairable: 0,
    not_checked: 0,
  };
  for (const row of rows) {
    if (!matchesQuery(row, query)) continue;
    counts.all += 1;
    const key = labelKeyFor(row.label);
    if (key) counts[key] += 1;
  }
  return counts;
}
