"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useActionState, useEffect, useId, useState } from "react";
import { CircleAlertIcon, CircleCheckIcon, ClockIcon, InfoIcon } from "lucide-react";

import {
  createNamedSubunitTarget,
  searchInstitutionChildren,
  selectInstitutionTarget,
  selectSubunitTargets,
  type CandidateActionState,
} from "@/app/targets/new/actions";
import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { QueuedNotice } from "@/components/common/QueuedNotice";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { EnqueueDailyLimit } from "@/lib/enqueue";
import { plural } from "@/lib/format";
import {
  institutionSearchStatusLabel,
  type InstitutionCandidate,
  type InstitutionSearchState,
} from "@/lib/queries/institutions";
import type { Frequency } from "@/lib/types";

const IDLE: CandidateActionState = { status: "idle" };
const POLL_INTERVAL_MS = 2000;

export interface InstitutionSearchPanelProps {
  mode: "institution" | "sub_unit";
  originalQuery: string;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
  searchState: InstitutionSearchState | null;
  searchDailyLimit: string | null;
  childrenState: InstitutionSearchState | null;
  childrenDailyLimit: string | null;
  parentRor: string | null;
  parentName: string | null;
}

function CandidateOutcome({ state }: { state: CandidateActionState }) {
  if (state.status === "idle") return null;

  if (state.status === "error") {
    return (
      <Alert variant="destructive" role="alert" className="max-w-[44rem]">
        <CircleAlertIcon aria-hidden="true" />
        <AlertTitle>Could not complete selection</AlertTitle>
        <AlertDescription>{state.message}</AlertDescription>
      </Alert>
    );
  }

  if (state.status === "already_monitored") {
    return (
      <Alert role="status" className="max-w-[44rem]">
        <InfoIcon aria-hidden="true" />
        <AlertTitle>Already monitored</AlertTitle>
        <AlertDescription className="flex flex-wrap items-center gap-3">
          <span>{state.message}</span>
          {state.existingApprovalId ? (
            <Link href={`/targets/${state.existingApprovalId}/approval`} className="link">
              Open approval screen
            </Link>
          ) : (
            <Link href="/targets" className="link">
              View your targets
            </Link>
          )}
        </AlertDescription>
      </Alert>
    );
  }

  return (
    <div className="grid max-w-[44rem] gap-3">
      <Alert role="status">
        <CircleCheckIcon aria-hidden="true" />
        <AlertTitle>Queued</AlertTitle>
        <AlertDescription className="flex flex-wrap items-center gap-3">
          <span>{state.message}</span>
          <Link href="/targets" className="link">
            View your targets
          </Link>
        </AlertDescription>
      </Alert>
      {state.enqueueResult &&
      !("error" in state.enqueueResult) &&
      (state.enqueueResult.reason === "daily_limit" || state.enqueueResult.status === "refused") ? (
        <QueuedNotice result={state.enqueueResult} />
      ) : null}
    </div>
  );
}

function OpenSearchNotice({
  state,
  dailyLimit,
  waitingText,
}: {
  state: InstitutionSearchState;
  dailyLimit: string | null;
  waitingText: string;
}) {
  const limitAt =
    dailyLimit ??
    (state.reason === "daily_limit" && state.earliestRunAt ? state.earliestRunAt : null);

  if (limitAt) {
    const notice: EnqueueDailyLimit = {
      job_id: state.jobId,
      status: "queued",
      reason: "daily_limit",
      earliest_run_at: limitAt,
    };
    return <QueuedNotice result={notice} />;
  }

  return (
    <Alert role="status" className="max-w-[44rem]">
      <ClockIcon aria-hidden="true" />
      <AlertTitle>{institutionSearchStatusLabel(state.status)}</AlertTitle>
      <AlertDescription>{waitingText}</AlertDescription>
    </Alert>
  );
}

function SubunitChildrenPicker({
  childrenState,
  childrenDailyLimit,
  parentRor,
  parentName,
  linkFrequency,
  codeFrequency,
  backHref,
}: {
  childrenState: InstitutionSearchState;
  childrenDailyLimit: string | null;
  parentRor: string;
  parentName: string | null;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
  backHref: string;
}) {
  const uid = useId();
  const [selectState, selectAction, selectPending] = useActionState(selectSubunitTargets, IDLE);
  const [namedState, namedAction, namedPending] = useActionState(createNamedSubunitTarget, IDLE);
  const [selectedRors, setSelectedRors] = useState<string[]>([]);

  function toggleRor(rorId: string) {
    setSelectedRors((prev) =>
      prev.includes(rorId) ? prev.filter((item) => item !== rorId) : [...prev, rorId],
    );
  }

  return (
    <div className="grid min-w-0 gap-8">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <div className="grid gap-1">
          <h2 id="subunit-candidates-heading" className="text-lg">
            Sub-units under {parentName || parentRor}
          </h2>
          <p className="text-sm text-ink-soft">
            Parent ROR ID:{" "}
            <code className="font-mono text-ink">
              <BreakableText text={parentRor} />
            </code>
          </p>
        </div>
        <Link href={backHref} className="link text-sm">
          Choose another institution
        </Link>
      </div>

      {childrenState.candidates.length === 0 ? (
        childrenState.isOpen ? (
          <OpenSearchNotice
            state={childrenState}
            dailyLimit={childrenDailyLimit}
            waitingText="Waiting for the engine to list faculties, departments and labs for this institution. This view refreshes automatically."
          />
        ) : childrenState.status === "failed" || childrenState.status === "check_failed" ? (
          <Alert variant="destructive" role="alert" className="max-w-[44rem]">
            <CircleAlertIcon aria-hidden="true" />
            <AlertTitle>Sub-unit search failed</AlertTitle>
            <AlertDescription>
              The engine could not list sub-units for this institution. You can try again or enter
              a sub-unit name without a ROR ID below.
            </AlertDescription>
          </Alert>
        ) : (
          <EmptyState title="No sub-units with a ROR ID found" as="h3">
            <p>
              No child records with a ROR ID were written for this institution. If your faculty,
              department or lab has no ROR ID, enter its name below to scan affiliation records.
            </p>
          </EmptyState>
        )
      ) : (
        <form action={selectAction} className="grid min-w-0 gap-5">
          <input type="hidden" name="parentRor" value={parentRor} />
          <input type="hidden" name="linkFrequency" value={linkFrequency} />
          <input type="hidden" name="codeFrequency" value={codeFrequency} />

          <Table>
            <TableCaption>
              Select one or more sub-units written by the resolver (
              {plural(childrenState.candidates.length, "candidate")}).
            </TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col" className="w-12">
                  Select
                </TableHead>
                <TableHead scope="col">Sub-unit</TableHead>
                <TableHead scope="col">ROR ID</TableHead>
                <TableHead scope="col">Country</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {childrenState.candidates.map((child) => {
                const checkboxId = `${uid}-child-${child.rorId}`;
                const checked = selectedRors.includes(child.rorId);
                return (
                  <TableRow key={child.rorId} data-state={checked ? "selected" : undefined}>
                    <TableCell>
                      <input
                        id={checkboxId}
                        type="checkbox"
                        name="subunit"
                        value={`${child.rorId}|${child.name}`}
                        checked={checked}
                        onChange={() => toggleRor(child.rorId)}
                        aria-label={`Select ${child.name}`}
                        className="size-4 cursor-pointer rounded-sm border border-rule-strong bg-well accent-verdigris focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-verdigris"
                      />
                    </TableCell>
                    <TableCell className="min-w-[14rem]">
                      <label
                        htmlFor={checkboxId}
                        className="block cursor-pointer font-medium text-ink"
                      >
                        {child.name}
                      </label>
                    </TableCell>
                    <TableCell className="min-w-[8rem] font-mono text-sm text-ink-soft">
                      <BreakableText text={child.rorId} />
                    </TableCell>
                    <TableCell className="whitespace-nowrap text-sm text-ink-soft">
                      {child.country ?? "—"}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>

          <div className="flex flex-wrap items-center gap-4">
            <Button type="submit" disabled={selectPending}>
              {selectPending ? "Adding selected sub-units" : "Add selected sub-units"}
            </Button>
            <span className="text-sm text-ink-soft tabular-nums">
              {plural(selectedRors.length, "sub-unit")} selected
            </span>
          </div>

          <CandidateOutcome state={selectState} />
        </form>
      )}

      <section
        aria-labelledby="non-ror-subunit-heading"
        className="grid max-w-[40rem] gap-4 border-t border-rule pt-6"
      >
        <h3 id="non-ror-subunit-heading" className="text-base font-semibold text-ink">
          Sub-unit without a ROR ID
        </h3>
        <p className="text-sm text-ink-soft">
          If your faculty, department or lab is not listed with a ROR ID above, enter its name.
          The engine will scan affiliation strings under{" "}
          <code className="font-mono text-ink">{parentRor}</code> and present the matched author
          list for one-time approval.
        </p>
        <form action={namedAction} className="grid gap-4">
          <input type="hidden" name="parentRor" value={parentRor} />
          <input type="hidden" name="linkFrequency" value={linkFrequency} />
          <input type="hidden" name="codeFrequency" value={codeFrequency} />
          <div className="grid gap-2">
            <Label htmlFor={`${uid}-unit-name`}>Faculty, department or lab name</Label>
            <Input
              id={`${uid}-unit-name`}
              name="unitName"
              type="text"
              placeholder="Department of Computational Biology"
              autoComplete="off"
              aria-required="true"
            />
          </div>
          <div>
            <Button type="submit" variant="outline" disabled={namedPending}>
              {namedPending ? "Creating sub-unit target" : "Continue to author approval"}
            </Button>
          </div>
          <CandidateOutcome state={namedState} />
        </form>
      </section>
    </div>
  );
}

function InstitutionCandidatesList({
  mode,
  searchState,
  searchDailyLimit,
  originalQuery,
  linkFrequency,
  codeFrequency,
}: {
  mode: "institution" | "sub_unit";
  searchState: InstitutionSearchState;
  searchDailyLimit: string | null;
  originalQuery: string;
  linkFrequency: Frequency;
  codeFrequency: Frequency;
}) {
  const [selectInstState, selectInstAction, selectInstPending] = useActionState(
    selectInstitutionTarget,
    IDLE,
  );
  const [childrenSearchState, childrenSearchAction, childrenSearchPending] = useActionState(
    searchInstitutionChildren,
    IDLE,
  );

  const pending = mode === "institution" ? selectInstPending : childrenSearchPending;
  const activeOutcome = mode === "institution" ? selectInstState : childrenSearchState;

  return (
    <div className="grid min-w-0 gap-6">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <div className="grid gap-1">
          <h2 id="institution-candidates-heading" className="text-lg">
            {mode === "institution"
              ? "Matching institutions"
              : "Step 1: select the parent institution"}
          </h2>
          <p className="text-sm text-ink-soft">
            Candidates written by the resolver for{" "}
            <span className="text-ink">{searchState.queryName ?? originalQuery}</span>
            {searchState.queryRorId ? (
              <>
                {" "}
                (
                <code className="font-mono text-ink">
                  <BreakableText text={searchState.queryRorId} />
                </code>
                )
              </>
            ) : null}
            .
          </p>
        </div>
        <Link href={`/targets/new?type=${mode}`} className="link text-sm">
          Clear search
        </Link>
      </div>

      {searchState.candidates.length === 0 ? (
        searchState.isOpen ? (
          <OpenSearchNotice
            state={searchState}
            dailyLimit={searchDailyLimit}
            waitingText="Waiting for the engine to write matching institutions. This view refreshes automatically every two seconds."
          />
        ) : searchState.status === "failed" || searchState.status === "check_failed" ? (
          <Alert variant="destructive" role="alert" className="max-w-[44rem]">
            <CircleAlertIcon aria-hidden="true" />
            <AlertTitle>Institution search failed</AlertTitle>
            <AlertDescription>
              The engine did not complete this search. Try submitting the institution name or ROR
              ID again.
            </AlertDescription>
          </Alert>
        ) : (
          <EmptyState title="No matching institutions found" as="h3">
            <p>
              The resolver found no institutions for this query. Try another spelling or enter the
              institution&apos;s ROR ID directly.
            </p>
          </EmptyState>
        )
      ) : (
        <div className="grid min-w-0 gap-5">
          <Table>
            <TableCaption>
              {mode === "institution"
                ? `Select an institution to monitor (${plural(searchState.candidates.length, "candidate")}).`
                : `Select an institution to list its faculties, departments and labs (${plural(searchState.candidates.length, "candidate")}).`}
            </TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Institution</TableHead>
                <TableHead scope="col">ROR ID</TableHead>
                <TableHead scope="col">Country</TableHead>
                <TableHead scope="col" className="text-right">
                  Action
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {searchState.candidates.map((candidate: InstitutionCandidate) => (
                <TableRow key={candidate.rorId}>
                  <TableCell className="min-w-[14rem] font-medium text-ink">
                    {candidate.name}
                  </TableCell>
                  <TableCell className="min-w-[8rem] font-mono text-sm text-ink-soft">
                    <BreakableText text={candidate.rorId} />
                  </TableCell>
                  <TableCell className="whitespace-nowrap text-sm text-ink-soft">
                    {candidate.country ?? "—"}
                  </TableCell>
                  <TableCell className="whitespace-nowrap text-right">
                    {mode === "institution" ? (
                      <form action={selectInstAction} className="inline">
                        <input type="hidden" name="rorId" value={candidate.rorId} />
                        <input type="hidden" name="name" value={candidate.name} />
                        <input type="hidden" name="linkFrequency" value={linkFrequency} />
                        <input type="hidden" name="codeFrequency" value={codeFrequency} />
                        <Button type="submit" size="sm" disabled={pending}>
                          Select institution
                        </Button>
                      </form>
                    ) : (
                      <form action={childrenSearchAction} className="inline">
                        <input type="hidden" name="parentRor" value={candidate.rorId} />
                        <input type="hidden" name="parentName" value={candidate.name} />
                        <input type="hidden" name="searchJob" value={searchState.jobId} />
                        <input type="hidden" name="q" value={originalQuery} />
                        <input type="hidden" name="linkFrequency" value={linkFrequency} />
                        <input type="hidden" name="codeFrequency" value={codeFrequency} />
                        <Button type="submit" size="sm" disabled={pending}>
                          List sub-units
                        </Button>
                      </form>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>

          <CandidateOutcome state={activeOutcome} />
        </div>
      )}
    </div>
  );
}

/**
 * Candidate picker and poller for the Institution and Sub-unit tabs (web-panel R7.1-R7.5, R7.9).
 *
 * Reads only rows written by the resolver to `public.institution_candidates`; polls the same page
 * via `router.refresh()` every 2 seconds while an `institution_search` job is open, making no
 * request to any resolver endpoint.
 */
export function InstitutionSearchPanel({
  mode,
  originalQuery,
  linkFrequency,
  codeFrequency,
  searchState,
  searchDailyLimit,
  childrenState,
  childrenDailyLimit,
  parentRor,
  parentName,
}: InstitutionSearchPanelProps) {
  const router = useRouter();

  const shouldPoll =
    (searchState?.isOpen ?? false) || (childrenState?.isOpen ?? false);

  useEffect(() => {
    if (!shouldPoll) return;
    const timer = window.setInterval(() => {
      router.refresh();
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [shouldPoll, router]);

  if (!searchState && !childrenState) return null;

  const backParams = new URLSearchParams({
    type: "sub_unit",
    linkFrequency,
    codeFrequency,
  });
  if (originalQuery) backParams.set("q", originalQuery);
  if (searchState) backParams.set("searchJob", searchState.jobId);
  const backToInstitutionsHref = `/targets/new?${backParams.toString()}`;

  return (
    <section
      aria-labelledby={
        mode === "sub_unit" && childrenState && parentRor
          ? "subunit-candidates-heading"
          : "institution-candidates-heading"
      }
      className="mt-10 border-t border-rule pt-8"
    >
      {mode === "sub_unit" && childrenState && parentRor ? (
        <SubunitChildrenPicker
          key={childrenState.jobId}
          childrenState={childrenState}
          childrenDailyLimit={childrenDailyLimit}
          parentRor={parentRor}
          parentName={parentName}
          linkFrequency={linkFrequency}
          codeFrequency={codeFrequency}
          backHref={backToInstitutionsHref}
        />
      ) : searchState ? (
        <InstitutionCandidatesList
          key={searchState.jobId}
          mode={mode}
          searchState={searchState}
          searchDailyLimit={searchDailyLimit}
          originalQuery={originalQuery}
          linkFrequency={linkFrequency}
          codeFrequency={codeFrequency}
        />
      ) : null}
    </section>
  );
}
