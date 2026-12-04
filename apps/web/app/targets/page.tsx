import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { QueuedNotice } from "@/components/common/QueuedNotice";
import { TYPE_LABEL } from "@/components/targets/detect-format";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { dailyLimitDate, type EnqueueDailyLimit } from "@/lib/enqueue";
import { plural } from "@/lib/format";
import {
  listUserTargets,
  resolveJobStatusLabel,
  type UserTargetItem,
} from "@/lib/queries/targets";
import { createClient } from "@/lib/supabase/server";
import type { ChannelType, Frequency } from "@/lib/types";

export const metadata: Metadata = {
  title: "Your targets",
  description:
    "Papers, people, institutions and sub-units you monitor, with each target's resolution job state and linked papers.",
};

const FREQUENCY_LABEL: Record<Frequency, string> = {
  daily: "Daily",
  weekly: "Weekly",
  monthly: "Monthly",
  quarterly: "Quarterly",
};

const CHANNEL_LABEL: Record<ChannelType, string> = {
  slack: "Slack",
  telegram: "Telegram",
  discord: "Discord",
  none: "None",
};

function channelSummary(target: UserTargetItem): string {
  if (target.channel === "none") return CHANNEL_LABEL.none;
  if (target.destinationLast4) {
    return `${CHANNEL_LABEL[target.channel]} ending in ${target.destinationLast4}`;
  }
  return CHANNEL_LABEL[target.channel];
}

function TargetsSkeleton() {
  return (
    <div className="mt-8 grid gap-4" aria-busy="true">
      <p role="status" className="sr-only">
        Loading your targets
      </p>
      <Skeleton className="h-10 w-full" />
      <Skeleton className="h-14 w-full" />
      <Skeleton className="h-14 w-full" />
    </div>
  );
}

async function TargetsListSection() {
  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();

  if (!user) {
    redirect("/sign-in?next=%2Ftargets");
  }

  const targets = await listUserTargets(supabase, user.id);

  if (targets.length === 0) {
    return (
      <EmptyState
        title="No targets monitored yet"
        className="mt-8"
        action={
          <Button asChild>
            <Link href="/targets/new">Add target</Link>
          </Button>
        }
      >
        <p>
          Add a paper, person, institution or sub-unit. Once added, the engine resolves the
          identifier and schedules link and code checks.
        </p>
      </EmptyState>
    );
  }

  const heldNotice: EnqueueDailyLimit | null = (() => {
    const held = targets.find(
      (t) =>
        t.resolveJob?.status === "queued" &&
        t.resolveJob.reason === "daily_limit" &&
        t.resolveJob.earliestRunAt !== null,
    );
    if (!held?.resolveJob?.earliestRunAt) return null;
    return {
      job_id: held.resolveJob.id,
      status: "queued",
      reason: "daily_limit",
      earliest_run_at: held.resolveJob.earliestRunAt,
    };
  })();

  return (
    <div className="mt-8 grid min-w-0 gap-6">
      {heldNotice ? <QueuedNotice result={heldNotice} /> : null}

      <p role="status" className="text-sm text-ink-soft tabular-nums">
        {plural(targets.length, "target")} monitored
      </p>

      <Table>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Target</TableHead>
            <TableHead scope="col">Resolve job</TableHead>
            <TableHead scope="col">Papers</TableHead>
            <TableHead scope="col">Monitoring</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {targets.map((target) => {
            const jobStatus = target.resolveJob?.status ?? null;
            const jobLabel = resolveJobStatusLabel(jobStatus);
            const runOn =
              target.resolveJob?.reason === "daily_limit" && target.resolveJob.earliestRunAt
                ? dailyLimitDate(target.resolveJob.earliestRunAt)
                : null;
            return (
              <TableRow key={target.id}>
                <TableCell className="min-w-[14rem]">
                  <div className="grid gap-1">
                    <span className="text-xs text-ink-soft">
                      {TYPE_LABEL[target.type]}
                      {target.active ? "" : " (inactive)"}
                    </span>
                    <span className="font-mono text-sm text-ink">
                      <BreakableText text={target.identifier} />
                    </span>
                  </div>
                </TableCell>

                <TableCell className="whitespace-nowrap">
                  <div className="grid gap-1">
                    <span className="text-sm text-ink">{jobLabel}</span>
                    {runOn ? (
                      <span className="text-xs text-ink-soft tabular-nums">
                        Runs on{" "}
                        <time dateTime={target.resolveJob?.earliestRunAt ?? runOn}>{runOn}</time>
                      </span>
                    ) : target.resolveJob ? (
                      <span className="text-xs text-ink-soft tabular-nums">
                        Updated{" "}
                        <time dateTime={target.resolveJob.updatedAt}>
                          {dailyLimitDate(target.resolveJob.updatedAt)}
                        </time>
                      </span>
                    ) : null}
                  </div>
                </TableCell>

                <TableCell className="min-w-[14rem]">
                  {target.papers.length === 0 ? (
                    <span className="text-sm text-ink-soft">Waiting for resolver</span>
                  ) : (
                    <div className="grid gap-1">
                      <span className="text-xs text-ink-soft tabular-nums">
                        {plural(target.papers.length, "paper")}
                      </span>
                      <ul className="m-0 grid list-none gap-1 p-0">
                        {target.papers.map((paper) => (
                          <li key={paper.id}>
                            <Link href={`/p/${paper.id}`} className="link text-sm">
                              {paper.title}
                            </Link>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </TableCell>

                <TableCell className="min-w-[11rem]">
                  <div className="grid gap-1 text-sm text-ink-soft">
                    <span>
                      Links: {FREQUENCY_LABEL[target.linkFrequency]}
                    </span>
                    <span>
                      Code: {FREQUENCY_LABEL[target.codeFrequency]}
                    </span>
                    <span>Channel: {channelSummary(target)}</span>
                  </div>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}

/**
 * Signed-in user's targets list with each target's `resolve_target` job state read from `jobs`
 * and its resolved papers as the resolver links them (web-panel R6.7).
 */
export default function TargetsPage() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl">Your targets</h1>
          <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
            Every paper, person, institution and sub-unit you monitor, with the current state of
            its resolution job and the papers linked underneath.
          </p>
        </div>
        <Button asChild>
          <Link href="/targets/new">Add target</Link>
        </Button>
      </header>

      <Suspense fallback={<TargetsSkeleton />}>
        <TargetsListSection />
      </Suspense>
    </div>
  );
}
