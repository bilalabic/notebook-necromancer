"use client";

import { useActionState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { CircleAlertIcon, CircleCheckIcon, InfoIcon } from "lucide-react";

import type { ApprovalActionState } from "@/app/targets/[id]/approval/actions";
import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { QueuedNotice } from "@/components/common/QueuedNotice";
import { SpecimenFields, type SpecimenField } from "@/components/common/SpecimenFields";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { dailyLimitDate } from "@/lib/enqueue";
import { plural } from "@/lib/format";
import type { SubunitApprovalData } from "@/lib/queries/institutions";
import { cn } from "@/lib/utils";

const INITIAL_STATE: ApprovalActionState = { status: "idle" };
const POLL_INTERVAL_MS = 2000;

export interface ApprovalScreenProps {
  data: SubunitApprovalData;
  action: (
    previous: ApprovalActionState,
    formData: FormData,
  ) => Promise<ApprovalActionState>;
  className?: string;
}

function statusText(data: SubunitApprovalData): string {
  if (data.approval?.decision === "approved") return "Approved";
  if (data.approval?.decision === "rejected") return "Rejected (inactive)";
  if (!data.target.active) return "Inactive";
  return "Awaiting approval";
}

/**
 * Approval screen for a non-ROR sub-unit target (web-panel R7.5-R7.10).
 *
 * Displays the matched author list written by the resolver to `public.subunit_author_matches`
 * and offers exactly two whole-list decision controls (Approve and Reject), asked only once per
 * target and with no per-author edit controls.
 */
export function ApprovalScreen({ data, action, className }: ApprovalScreenProps) {
  const router = useRouter();
  const [state, formAction, pending] = useActionState(action, INITIAL_STATE);

  const isResolveOpen =
    data.latestResolveJob !== null &&
    (data.latestResolveJob.status === "queued" ||
      data.latestResolveJob.status === "claimed" ||
      data.latestResolveJob.status === "deferred");

  const shouldPoll = data.approval === null && data.authors.length === 0 && isResolveOpen;

  useEffect(() => {
    if (!shouldPoll) return;
    const timer = window.setInterval(() => {
      router.refresh();
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [shouldPoll, router]);

  const fields: SpecimenField[] = [
    { label: "Sub-unit", value: data.target.identifier },
    {
      label: "Parent ROR ID",
      value: data.target.parentRorId ? (
        <BreakableText text={data.target.parentRorId} />
      ) : (
        <span className="text-ink-soft">Not specified</span>
      ),
      mono: data.target.parentRorId !== null,
    },
    {
      label: "Matched authors",
      value: <span className="tabular-nums">{plural(data.authors.length, "author")}</span>,
    },
    { label: "Status", value: statusText(data) },
  ];

  const showDecisionControls = data.approval === null && data.authors.length > 0;

  return (
    <div className={cn("grid min-w-0 gap-8", className)}>
      <section aria-labelledby="subunit-details-heading" className="max-w-[44rem]">
        <h2 id="subunit-details-heading" className="text-lg">
          Sub-unit record
        </h2>
        <SpecimenFields fields={fields} labelWidth="9.5rem" className="mt-4" />
      </section>

      {data.approval ? (
        <div className="grid max-w-[44rem] gap-4">
          <Alert role="status">
            {data.approval.decision === "approved" ? (
              <CircleCheckIcon aria-hidden="true" />
            ) : (
              <InfoIcon aria-hidden="true" />
            )}
            <AlertTitle>
              {data.approval.decision === "approved"
                ? "Matched author list approved"
                : "Matched author list rejected"}
            </AlertTitle>
            <AlertDescription>
              {data.approval.decision === "approved" ? (
                <>
                  Approved on{" "}
                  <time dateTime={data.approval.decidedAt} className="tabular-nums">
                    {dailyLimitDate(data.approval.decidedAt)}
                  </time>
                  . A resolution job has been queued for this sub-unit. Approval is asked only
                  once per target.
                </>
              ) : (
                <>
                  Rejected on{" "}
                  <time dateTime={data.approval.decidedAt} className="tabular-nums">
                    {dailyLimitDate(data.approval.decidedAt)}
                  </time>
                  . Monitoring for this sub-unit is now inactive and no checks were queued.
                </>
              )}
            </AlertDescription>
          </Alert>
          {state.status === "decided" && state.enqueueResult ? (
            <QueuedNotice result={state.enqueueResult} />
          ) : null}
        </div>
      ) : null}

      {showDecisionControls ? (
        <section
          aria-labelledby="approval-decision-heading"
          className="grid max-w-[44rem] gap-4 border-t border-rule pt-6"
        >
          <h2 id="approval-decision-heading" className="text-lg">
            Decision
          </h2>
          <p className="max-w-[var(--measure)] text-sm text-ink-soft">
            Decide on the whole matched author list below. Approving stores your approval and
            queues a resolution job. Rejecting sets this target inactive and queues no check.
            Approval is asked only once per target.
          </p>
          <form action={formAction} className="grid gap-4">
            <input type="hidden" name="targetId" value={data.target.id} />
            <div className="flex flex-wrap items-center gap-3">
              <Button type="submit" name="decision" value="approved" size="lg" disabled={pending}>
                Approve
              </Button>
              <Button
                type="submit"
                name="decision"
                value="rejected"
                variant="outline"
                size="lg"
                disabled={pending}
              >
                Reject
              </Button>
            </div>
            {state.status === "error" ? (
              <Alert variant="destructive" role="alert">
                <CircleAlertIcon aria-hidden="true" />
                <AlertTitle>Decision not saved</AlertTitle>
                <AlertDescription>{state.message}</AlertDescription>
              </Alert>
            ) : null}
          </form>
        </section>
      ) : null}

      <section aria-labelledby="matched-authors-heading" className="border-t border-rule pt-6">
        <h2 id="matched-authors-heading" className="text-lg">
          Matched authors
        </h2>
        {data.authors.length === 0 ? (
          <EmptyState title="No matched authors written yet" as="h3" className="mt-4">
            <p>
              {isResolveOpen
                ? "The engine is scanning affiliation records for this sub-unit. Matched authors will appear here automatically once written."
                : "No matched authors are stored for this sub-unit yet. Once the resolver writes matches to the database, you can approve or reject the list here."}
            </p>
          </EmptyState>
        ) : (
          <div className="mt-4">
            <Table>
              <TableCaption>
                Authors matched by the resolver for this sub-unit ({plural(data.authors.length, "author")}).
              </TableCaption>
              <TableHeader>
                <TableRow>
                  <TableHead scope="col">Author</TableHead>
                  <TableHead scope="col">OpenAlex ID</TableHead>
                  <TableHead scope="col">Matching works</TableHead>
                  <TableHead scope="col">Evidence</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.authors.map((author) => (
                  <TableRow key={author.openalexAuthorId}>
                    <TableCell className="min-w-[12rem] font-medium text-ink">
                      {author.authorName}
                    </TableCell>
                    <TableCell className="min-w-[10rem] font-mono text-sm text-ink-soft">
                      <BreakableText text={author.openalexAuthorId} />
                    </TableCell>
                    <TableCell className="whitespace-nowrap tabular-nums text-ink">
                      {author.matchingWorks}
                    </TableCell>
                    <TableCell className="min-w-[16rem] text-sm text-ink-soft">
                      {author.evidence.length === 0 ? (
                        <span>No affiliation strings recorded</span>
                      ) : (
                        <ul className="m-0 grid list-none gap-1 p-0">
                          {author.evidence.map((line, index) => (
                            <li key={`${author.openalexAuthorId}-${index}`}>{line}</li>
                          ))}
                        </ul>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </section>
    </div>
  );
}
