"use client";

import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import Link from "next/link";
import type { BoardRow } from "@/lib/types";
import { accessionNumber, plural } from "@/lib/format";
import { levelText } from "@/lib/labels";
import { duration, easeOut, rowDelay, rowVariants } from "@/lib/motion";
import { EmptyState } from "@/components/common/EmptyState";
import { FailedCheckNote } from "@/components/status/FailedCheckNote";
import { PulseLine } from "@/components/status/PulseLine";
import { StatusBadge } from "@/components/status/StatusBadge";
import { buttonVariants } from "@/components/ui/button";

/**
 * The board: one row per paper. Below 64rem each row stacks as a block; from 64rem it is a
 * table row. Rows enter, leave and move with the list token (260 ms, opacity and transform
 * only, 25 ms stagger) when a filter changes. Under reduced motion they swap without movement.
 */

export interface BoardTableProps {
  /** Rows to show, already filtered and sorted. */
  rows: BoardRow[];
  /** How many papers exist before filtering. */
  total: number;
  /** The page path, for the "Clear filters" link. */
  basePath: string;
  /** Heading level of the empty state: "h3" when the table sits under an h2. Default "h2". */
  emptyHeading?: "h2" | "h3";
  className?: string;
}

const EASE: [number, number, number, number] = [easeOut[0], easeOut[1], easeOut[2], easeOut[3]];
const LIST_TRANSITION = { duration: duration.list, ease: EASE };
const NO_TRANSITION = { duration: 0 };

const headCell = "h-11 px-3 text-left align-middle text-sm font-medium text-ink-soft first:pl-0";
const bodyCell = "block lg:table-cell lg:px-3 lg:py-4 lg:align-top lg:first:pl-0";

export function BoardTable({
  rows,
  total,
  basePath,
  emptyHeading = "h2",
  className,
}: BoardTableProps) {
  const reduce = useReducedMotion() === true;
  const count =
    rows.length === total
      ? plural(total, "paper")
      : `${rows.length} of ${plural(total, "paper")}`;

  return (
    <div className={className}>
      <p role="status" className="mb-3 text-sm text-ink-soft">
        Showing {count}.
      </p>

      {rows.length === 0 ? (
        total === 0 ? (
          <EmptyState title="No papers here yet" as={emptyHeading}>
            <p>Papers appear on this page once they have been added and the first check has run.</p>
          </EmptyState>
        ) : (
          <EmptyState
            title="No papers match these filters"
            as={emptyHeading}
            action={
              <Link href={basePath} replace scroll={false} className={buttonVariants({ variant: "outline" })}>
                Clear filters
              </Link>
            }
          >
            <p>
              Try another label or a shorter search. Clearing the filters shows all{" "}
              {plural(total, "paper")} again.
            </p>
          </EmptyState>
        )
      ) : (
        <table role="table" className="block w-full text-left text-sm lg:table">
          <caption className="sr-only">
            Papers by accession number, with their label, the pen line of their last 12 checks, the
            publication date and the condition (level reached and last finished check)
          </caption>
          <thead
            role="rowgroup"
            className="sr-only border-b border-rule-strong lg:not-sr-only lg:table-header-group"
          >
            <tr role="row">
              <th role="columnheader" scope="col" className={`${headCell} lg:w-[32%]`}>
                Accession and paper
              </th>
              <th role="columnheader" scope="col" className={`${headCell} lg:w-[21%]`}>
                Label
              </th>
              <th role="columnheader" scope="col" className={`${headCell} lg:w-40`}>
                Last 12 checks
              </th>
              <th role="columnheader" scope="col" className={`${headCell} lg:w-28`}>
                Published
              </th>
              <th role="columnheader" scope="col" className={headCell}>
                Condition
              </th>
            </tr>
          </thead>
          <tbody role="rowgroup" className="block lg:table-row-group">
            <AnimatePresence initial={false}>
              {rows.map((row, index) => (
                <motion.tr
                  key={row.paperId}
                  role="row"
                  layout={reduce ? false : "position"}
                  initial={reduce ? false : rowVariants.hidden}
                  animate={{
                    ...rowVariants.shown,
                    transition: reduce
                      ? NO_TRANSITION
                      : { ...LIST_TRANSITION, delay: rowDelay(index) },
                  }}
                  exit={{
                    ...rowVariants.exit,
                    transition: reduce ? NO_TRANSITION : LIST_TRANSITION,
                  }}
                  className="grid gap-3 border-b border-rule py-5 transition-colors duration-150 hover:bg-ink/5 sm:grid-cols-2 lg:table-row lg:py-0"
                >
                  <td role="cell" className={`${bodyCell} min-w-0 sm:col-span-2`}>
                    <p className="mb-1 font-mono text-xs text-ink-soft wrap-anywhere">
                      <span className="sr-only">Accession </span>
                      {accessionNumber(row.publishedOn, row.doi)}
                    </p>
                    <Link href={`/p/${row.paperId}`} className="link text-base font-medium">
                      {row.title}
                    </Link>
                    <p className="mt-1 text-sm text-ink-soft">{row.venue}</p>
                  </td>

                  <td role="cell" className={`${bodyCell} min-w-0`}>
                    <StatusBadge label={row.label} size="sm" />
                    {row.lastCheckFailedAt ? (
                      <FailedCheckNote
                        date={row.lastCheckFailedAt}
                        explain={false}
                        className="mt-2"
                      />
                    ) : null}
                  </td>

                  <td role="cell" className={bodyCell}>
                    <PulseLine points={row.pulse} running={row.running} />
                    {row.running ? (
                      <p className="mt-1 text-sm text-ink-soft">A check is running now.</p>
                    ) : null}
                  </td>

                  <td role="cell" className={`${bodyCell} min-w-0`}>
                    <p className="text-xs text-ink-soft lg:hidden">Published</p>
                    <p>
                      <time dateTime={row.publishedOn}>{row.publishedOn}</time>
                    </p>
                  </td>

                  <td role="cell" className={`${bodyCell} min-w-0`}>
                    <p className="text-xs text-ink-soft lg:hidden">Condition</p>
                    {row.checkedAt ? (
                      <>
                        {row.levelReached !== null ? (
                          <p>Level {levelText(row.levelReached)}</p>
                        ) : null}
                        <p className="text-ink-soft">
                          Last finished check <time dateTime={row.checkedAt}>{row.checkedAt}</time>
                        </p>
                      </>
                    ) : (
                      <p className="text-ink-soft">No finished check yet</p>
                    )}
                  </td>
                </motion.tr>
              ))}
            </AnimatePresence>
          </tbody>
        </table>
      )}
    </div>
  );
}
