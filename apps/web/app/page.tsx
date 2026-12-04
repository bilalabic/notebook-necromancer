import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { connection } from "next/server";

import { BoardTable } from "@/components/board/BoardTable";
import { LinkBox } from "@/components/landing/LinkBox";
import { PublicCountersBar } from "@/components/landing/PublicCountersBar";
import { buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { serverEnv } from "@/lib/env";
import {
  EMPTY_PUBLIC_COUNTERS,
  fetchPublicBoard,
  fetchPublicCounters,
} from "@/lib/queries/public-board";

export const metadata: Metadata = {
  title: "Notebook Necromancer",
  description:
    "Check whether published scientific code and data still run, inspect tested plumbing fixes and browse the public board.",
};

const HOW_IT_WORKS_STEPS = [
  {
    title: "Link pulse",
    body: "Checks every code repository, dataset and notebook URL on a schedule and searches public archives when an address moves.",
  },
  {
    title: "Code pulse",
    body: "Rebuilds the publication-date environment and re-runs the notebook in an isolated, network-off sandbox, trying plumbing fixes when packages drift.",
  },
  {
    title: "Result verification",
    body: "Compares reproduced outputs against the paper's claims and records what ran, what changed and what needs the author's attention.",
  },
] as const;

async function LandingLiveSection() {
  await connection();
  const env = serverEnv();
  const [{ rows, refs }, counters] = await Promise.all([
    fetchPublicBoard({ pulseLimit: env.boardPulsePoints }),
    fetchPublicCounters(),
  ]);
  const slice = rows.slice(0, env.landingBoardRows);

  return (
    <>
      <section aria-label="Check a paper or researcher" className="mt-6 grid gap-8 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-end">
        <LinkBox initialPapers={refs} />
        <PublicCountersBar initial={counters} refreshIntervalS={env.landingCounterRefreshS} />
      </section>

      <section aria-labelledby="public-board-slice-title" className="mt-12 border-t border-rule pt-8">
        <div className="flex flex-wrap items-baseline justify-between gap-4">
          <div>
            <h2 id="public-board-slice-title" className="text-lg font-semibold">
              Public pulse board
            </h2>
            <p className="mt-1 max-w-[var(--measure)] text-sm text-ink-soft">
              Public papers monitored on a schedule, with the label from the latest finished check
              and the pen line of recent checks.
            </p>
          </div>
          <Link href="/explore" className={buttonVariants({ variant: "outline", size: "sm" })}>
            Browse the full board
          </Link>
        </div>

        <BoardTable
          rows={slice}
          total={rows.length}
          basePath="/explore"
          emptyHeading="h3"
          className="mt-6"
        />
      </section>
    </>
  );
}

function LandingLiveFallback() {
  return (
    <>
      <section aria-label="Check a paper or researcher" className="mt-6 grid gap-8 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-end">
        <LinkBox />
        <PublicCountersBar initial={EMPTY_PUBLIC_COUNTERS} refreshIntervalS={30} />
      </section>
      <div className="mt-12 border-t border-rule pt-8">
        <p role="status" className="sr-only">
          Loading public pulse board
        </p>
        <Skeleton className="h-6 w-48" />
        <div className="mt-6 grid gap-3">
          <Skeleton className="h-14 w-full" />
          <Skeleton className="h-14 w-full" />
          <Skeleton className="h-14 w-full" />
        </div>
      </div>
    </>
  );
}

/** Landing page (web-panel R1): link box, three live counters, public board slice and three steps. */
export default function HomePage() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="max-w-[46rem]">
        <h1 className="text-2xl font-semibold">Keep published code running</h1>
        <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
          Notebook Necromancer watches the code and data published with scientific papers, re-runs
          notebooks in a sandbox, tries plumbing fixes and reports what ran.
        </p>
      </header>

      <Suspense fallback={<LandingLiveFallback />}>
        <LandingLiveSection />
      </Suspense>

      <section aria-labelledby="how-it-works-title" className="mt-14 border-t border-rule pt-8">
        <h2 id="how-it-works-title" className="text-lg font-semibold">
          How it works
        </h2>
        <ol className="mt-4 grid max-w-[60rem] gap-x-10 gap-y-5 md:grid-cols-3">
          {HOW_IT_WORKS_STEPS.map((step) => (
            <li key={step.title} className="min-w-0 border-t border-rule-strong pt-3">
              <h3 className="text-base font-medium">{step.title}</h3>
              <p className="mt-1.5 text-sm text-ink-soft">{step.body}</p>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
