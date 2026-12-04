import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { updateSpaceChannel } from "@/app/spaces/[spaceId]/actions";
import { SpaceChannelForm } from "@/app/spaces/[spaceId]/SpaceChannelForm";
import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { plural } from "@/lib/format";
import { STAGES, levelText } from "@/lib/labels";
import {
  getEditorSpaceDetail,
  type JournalSpaceDetail,
  type SpaceSubmissionRow,
} from "@/lib/queries/spaces";
import { createClient } from "@/lib/supabase/server";
import type { ChannelType, VerificationLevel } from "@/lib/types";

export const instant = false;

export const metadata: Metadata = {
  title: "Journal space",
  description:
    "Confidential submissions, run states, reports and notification settings for an editorial space.",
};

type PageProps = {
  params: Promise<{ spaceId: string }>;
};

const CHANNEL_TEXT: Record<ChannelType, string> = {
  slack: "Slack",
  telegram: "Telegram",
  discord: "Discord",
  none: "Not configured",
};

const CONFIDENTIAL_OUTCOME_TEXT: Record<string, string> = {
  working: "Notebook ran",
  repairable: "Notebook ran with tested fix",
  repaired: "Notebook ran with tested fix",
  unrepairable: "Needs manual repair",
  data_missing: "Required files unavailable",
};

function isVerificationLevel(value: number | null | undefined): value is VerificationLevel {
  return value === 0 || value === 1 || value === 2 || value === 3;
}

function stageLabel(stage: string): string {
  const found = STAGES.find((entry) => entry.id === stage);
  return found ? found.label : stage.replaceAll("_", " ");
}

function confidentialOutcomeLabel(outcome: string | null): string | null {
  if (!outcome) return null;
  return CONFIDENTIAL_OUTCOME_TEXT[outcome] ?? outcome.replaceAll("_", " ");
}

function channelSummary(space: JournalSpaceDetail): React.ReactNode {
  if (space.channel === "none") {
    return <span className="text-ink-soft">{CHANNEL_TEXT.none}</span>;
  }
  if (space.destinationLast4) {
    return (
      <>
        {CHANNEL_TEXT[space.channel]} ending in{" "}
        <code className="font-mono text-sm text-ink">{space.destinationLast4}</code>
      </>
    );
  }
  return CHANNEL_TEXT[space.channel];
}

function renderRunState(submission: SpaceSubmissionRow): React.ReactNode {
  const { latestRun, latestReport, checkFailedDate } = submission;
  const outcomeText = confidentialOutcomeLabel(
    latestReport?.overallStatus ?? latestRun?.outcome ?? null,
  );
  const achievedLevel = latestReport?.achievedLevel ?? latestRun?.achievedLevel ?? null;

  return (
    <div className="grid gap-1">
      {checkFailedDate ? (
        <p className="text-sm text-ink-soft">
          Check failed on <time dateTime={checkFailedDate}>{checkFailedDate}</time>
        </p>
      ) : null}

      {latestRun ? (
        <>
          <p className="text-sm text-ink">
            {latestRun.closedReason === "reported" && outcomeText
              ? outcomeText
              : stageLabel(latestRun.stage)}
          </p>
          {isVerificationLevel(achievedLevel) ? (
            <p className="text-xs text-ink-soft">Level {levelText(achievedLevel)}</p>
          ) : null}
          <p className="text-xs">
            <Link href={`/runs/${latestRun.id}`} className="link text-ink-soft">
              Run timeline
            </Link>
          </p>
        </>
      ) : !checkFailedDate ? (
        <span className="text-sm text-ink-soft">Awaiting run</span>
      ) : null}
    </div>
  );
}

/**
 * Journal editor space page (web-panel R16.1-R16.8).
 * Visible only to editors listed in `journal_space_editors`; non-editors get `notFound()` (R16.2).
 * Offers no add-editor control (R16.7). Confidential runs never display public status labels.
 */
export default async function JournalSpacePage({ params }: PageProps) {
  const { spaceId } = await params;

  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();

  if (authError || !user) {
    notFound();
  }

  const space = await getEditorSpaceDetail(supabase, spaceId, user.id);
  if (!space) {
    notFound();
  }

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <section
        aria-labelledby="space-title"
        className="grid gap-x-12 gap-y-5 lg:grid-cols-[minmax(0,1fr)_var(--side)]"
      >
        <div className="grid min-w-0 content-start gap-3">
          <p className="text-sm text-ink-soft">Confidential journal space</p>
          <h1 id="space-title" className="max-w-[22em] text-2xl font-semibold break-words">
            {space.name}
          </h1>
          <p className="max-w-[var(--measure)] text-sm text-ink-soft">
            Submissions in this space are confidential and visible only to assigned editors. They
            never appear on any public board, public paper page or badge.
          </p>
        </div>

        <aside
          aria-labelledby="space-summary-title"
          className="self-start rounded-md border border-rule bg-surface p-5"
        >
          <h2 id="space-summary-title" className="text-lg">
            Space summary
          </h2>
          <dl className="mt-3 grid gap-y-2">
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Submissions</dt>
              <dd className="m-0 tabular-nums">{plural(space.submissions.length, "submission")}</dd>
            </div>
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Notifications</dt>
              <dd className="m-0 min-w-0">{channelSummary(space)}</dd>
            </div>
          </dl>
        </aside>
      </section>

      <section aria-labelledby="submissions-title" className="mt-10 border-t border-rule pt-8">
        <h2 id="submissions-title" className="text-xl">
          Confidential submissions
        </h2>

        {space.submissions.length === 0 ? (
          <EmptyState title="No confidential submissions yet" as="h3" className="mt-6">
            <p>
              Manuscripts routed to this space through editorial intake appear here with their run
              state and confidential report.
            </p>
          </EmptyState>
        ) : (
          <div className="mt-6 min-w-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead scope="col">Submission</TableHead>
                  <TableHead scope="col">Run state</TableHead>
                  <TableHead scope="col">Report</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {space.submissions.map((submission) => {
                  const receivedDate = submission.createdAt.slice(0, 10);
                  const report = submission.latestReport;
                  return (
                    <TableRow key={submission.targetId}>
                      <TableCell className="min-w-[14rem]">
                        <div className="grid gap-1">
                          <span className="font-mono text-sm text-ink">
                            <BreakableText text={submission.submissionId} />
                          </span>
                          {submission.paperTitle ? (
                            <span className="text-sm text-ink">{submission.paperTitle}</span>
                          ) : null}
                          <span className="text-xs text-ink-soft tabular-nums">
                            Received <time dateTime={submission.createdAt}>{receivedDate}</time>
                          </span>
                        </div>
                      </TableCell>

                      <TableCell className="min-w-[13rem]">
                        {renderRunState(submission)}
                      </TableCell>

                      <TableCell className="min-w-[11rem]">
                        {report ? (
                          <div className="flex flex-wrap items-center gap-2">
                            <Button asChild variant="outline" size="sm">
                              <Link href={`/reports/${report.id}`}>Open report</Link>
                            </Button>
                            {report.pdfReady ? (
                              <Button asChild variant="ghost" size="sm">
                                <a href={`/reports/${report.id}/pdf`}>PDF</a>
                              </Button>
                            ) : (
                              <Button type="button" variant="ghost" size="sm" disabled>
                                PDF not available
                              </Button>
                            )}
                          </div>
                        ) : (
                          <span className="text-sm text-ink-soft">No report yet</span>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </section>

      <section aria-labelledby="channel-title" className="mt-12 border-t border-rule pt-8">
        <h2 id="channel-title" className="text-xl">
          Notification channel
        </h2>
        <p className="mt-2 max-w-[var(--measure)] text-sm text-ink-soft">
          Choose where editorial notifications for this space are delivered. Editor membership is
          managed by an operator outside the panel.
        </p>
        <SpaceChannelForm
          spaceId={space.id}
          initialChannel={space.channel}
          initialDestinationLast4={space.destinationLast4}
          action={updateSpaceChannel}
          className="mt-6"
        />
      </section>
    </div>
  );
}
