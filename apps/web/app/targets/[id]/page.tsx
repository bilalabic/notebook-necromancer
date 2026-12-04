import type { Metadata } from "next";
import Link from "next/link";
import { notFound, redirect } from "next/navigation";

import { requestPaperCheck, updateTargetSettings } from "@/app/targets/[id]/actions";
import {
  applyBoardFilters,
  countByLabel,
  parseBoardFilters,
  type SearchParamsInput,
} from "@/components/board/board-filter";
import { BoardFilters } from "@/components/board/BoardFilters";
import { BoardTable } from "@/components/board/BoardTable";
import { BreakableText } from "@/components/common/BreakableText";
import { FailedCheckNote } from "@/components/status/FailedCheckNote";
import { isFrequency } from "@/components/targets/detect-format";
import {
  PaperCheckActions,
  TargetSettingsForm,
} from "@/components/targets/TargetSettingsForm";
import { serverEnv } from "@/lib/env";
import { plural } from "@/lib/format";
import { classify } from "@/lib/inputs";
import { getTargetDetail, type TargetDetail } from "@/lib/queries/targets";
import { createClient } from "@/lib/supabase/server";
import type { ChannelType, Frequency, TargetType } from "@/lib/types";

// Dynamic RLS-checked route: block until access resolves so unknown/foreign targets return a real
// HTTP 404 rather than a streamed 200 shell (DESIGN.md section 13).
export const instant = false;

export const metadata: Metadata = {
  title: "Target register",
  description:
    "Papers watched under a target, with their latest labels, check frequencies, level requests and notification settings.",
};

type PageProps = {
  params: Promise<{ id: string }>;
  searchParams: Promise<SearchParamsInput>;
};

const FREQUENCY_TEXT: Record<Frequency, string> = {
  daily: "Daily",
  weekly: "Weekly",
  monthly: "Monthly",
  quarterly: "Quarterly",
};

const CHANNEL_TEXT: Record<ChannelType, string> = {
  slack: "Slack",
  telegram: "Telegram",
  discord: "Discord",
  none: "None",
};

const KIND_SUBTITLE: Record<TargetType, string> = {
  paper: "Register of a monitored paper",
  person: "Register of a person's papers",
  institution: "Register of an institution's papers",
  sub_unit: "Register of a sub-unit's papers",
};

function allowedFrequencies(raw: readonly string[], fallback: readonly Frequency[]): Frequency[] {
  const valid = raw.filter(isFrequency);
  return valid.length > 0 ? valid : [...fallback];
}

function targetDisplayTitle(target: TargetDetail): string {
  if (target.subUnitName) return target.subUnitName;
  return target.identifier;
}

function registerNumber(target: TargetDetail): string {
  if (target.rorId) return target.rorId;
  return target.identifier;
}

function identifierLink(target: TargetDetail): React.ReactNode {
  if (target.rorId) {
    return (
      <a className="link" href={`https://ror.org/${encodeURIComponent(target.rorId)}`}>
        ROR record
      </a>
    );
  }
  const classified = classify(target.identifier);
  switch (classified.kind) {
    case "orcid":
      return (
        <a className="link" href={`https://orcid.org/${encodeURIComponent(classified.value)}`}>
          ORCID iD record
        </a>
      );
    case "ror":
      return (
        <a className="link" href={`https://ror.org/${encodeURIComponent(classified.value)}`}>
          ROR record
        </a>
      );
    case "doi":
      return (
        <a className="link" href={`https://doi.org/${classified.value}`}>
          DOI record
        </a>
      );
    case "arxiv":
      return (
        <a className="link" href={`https://arxiv.org/abs/${encodeURIComponent(classified.value)}`}>
          arXiv record
        </a>
      );
    case "github_profile":
      return (
        <a className="link" href={`https://github.com/${encodeURIComponent(classified.login)}`}>
          GitHub profile
        </a>
      );
    case "notebook":
      return (
        <a className="link" href={classified.url}>
          Notebook source
        </a>
      );
    default:
      return <span className="text-ink-soft">No external record link.</span>;
  }
}

function channelSummary(target: TargetDetail): React.ReactNode {
  if (target.channel === "none") return CHANNEL_TEXT.none;
  if (target.destinationLast4) {
    return (
      <>
        {CHANNEL_TEXT[target.channel]} ending in{" "}
        <code className="font-mono text-sm text-ink">{target.destinationLast4}</code>
      </>
    );
  }
  return CHANNEL_TEXT[target.channel];
}

/**
 * Target register and owner settings page (web-panel R8, R8.9).
 * Keeps the built register layout and BoardTable/BoardFilters props, replacing fixtures with
 * `lib/queries/targets.ts`.
 */
export default async function TargetPage({ params, searchParams }: PageProps) {
  const { id } = await params;

  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();
  if (authError || !user) {
    redirect(`/sign-in?next=${encodeURIComponent(`/targets/${id}`)}`);
  }

  const target = await getTargetDetail(supabase, id, user.id);
  if (!target) notFound();

  const filters = parseBoardFilters(await searchParams);
  const rows = applyBoardFilters(target.papers, filters);
  const counts = countByLabel(target.papers, filters.query);
  const basePath = `/targets/${target.id}`;

  const env = serverEnv();
  const linkChoices = allowedFrequencies(env.linkFrequencies, ["daily", "weekly", "monthly"]);
  const codeChoices = allowedFrequencies(env.codeFrequencies, ["weekly", "monthly", "quarterly"]);

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <section
        aria-labelledby="target-title"
        className="grid gap-x-12 gap-y-5 lg:grid-cols-[minmax(0,1fr)_var(--side)]"
      >
        <div className="grid min-w-0 content-start gap-3">
          <p className="text-sm text-ink-soft">{KIND_SUBTITLE[target.type]}</p>
          <h1 id="target-title" className="max-w-[22em] text-2xl font-semibold break-words">
            <BreakableText text={targetDisplayTitle(target)} />
          </h1>
          <dl className="grid max-w-[34rem] gap-y-1.5">
            <div className="grid grid-cols-[8.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Register number</dt>
              <dd className="m-0 min-w-0 font-mono text-[0.9375rem] wrap-anywhere">
                <BreakableText text={registerNumber(target)} />
              </dd>
            </div>
            <div className="grid grid-cols-[8.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Entries</dt>
              <dd className="m-0">{plural(target.papers.length, "paper")} watched</dd>
            </div>
            <div className="grid grid-cols-[8.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Identifier</dt>
              <dd className="m-0">{identifierLink(target)}</dd>
            </div>
          </dl>
          {target.latestResolveFailedAt ? (
            <FailedCheckNote date={target.latestResolveFailedAt} />
          ) : null}
        </div>

        <aside
          aria-labelledby="monitoring-title"
          className="self-start rounded-md border border-rule bg-surface p-5"
        >
          <h2 id="monitoring-title" className="text-lg">
            Monitoring
          </h2>
          <dl className="mt-3 grid gap-y-2">
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Link checks</dt>
              <dd className="m-0">{FREQUENCY_TEXT[target.linkFrequency]}</dd>
            </div>
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Code checks</dt>
              <dd className="m-0">{FREQUENCY_TEXT[target.codeFrequency]}</dd>
            </div>
            <div className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3">
              <dt className="pt-0.5 text-sm text-ink-soft">Notifications</dt>
              <dd className="m-0 min-w-0">{channelSummary(target)}</dd>
            </div>
          </dl>
        </aside>
      </section>

      {target.isOwner ? (
        <section aria-labelledby="settings-title" className="mt-10 border-t border-rule pt-8">
          <h2 id="settings-title" className="text-xl">
            Target settings
          </h2>
          <p className="mt-2 max-w-[var(--measure)] text-sm text-ink-soft">
            Choose how often links and notebooks are checked and where check reports are sent.
          </p>
          <TargetSettingsForm
            targetId={target.id}
            initialLinkFrequency={target.linkFrequency}
            initialCodeFrequency={target.codeFrequency}
            initialChannel={target.channel}
            initialDestinationLast4={target.destinationLast4}
            allowedLinkFrequencies={linkChoices}
            allowedCodeFrequencies={codeChoices}
            action={updateTargetSettings}
            className="mt-6"
          />
        </section>
      ) : null}

      <section aria-labelledby="papers-title" className="mt-12 border-t border-rule pt-8">
        <h2 id="papers-title" className="text-xl">
          Papers in this register
        </h2>
        <BoardFilters value={filters} counts={counts} basePath={basePath} className="mt-5" />
        <BoardTable
          rows={rows}
          total={target.papers.length}
          basePath={basePath}
          emptyHeading="h3"
          className="mt-8"
        />
      </section>

      {target.isOwner && target.papers.length > 0 ? (
        <section aria-labelledby="deeper-checks-title" className="mt-12 border-t border-rule pt-8">
          <h2 id="deeper-checks-title" className="text-xl">
            Request a deeper check
          </h2>
          <p className="mt-2 max-w-[var(--measure)] text-sm text-ink-soft">
            Run a level-2 critical-cell check or request a level-3 full replication (scheduled in
            the night queue) for any paper in this register.
          </p>
          <ul className="mt-6 grid list-none gap-4 p-0">
            {target.papers.map((paper) => {
              const openChecks = target.openPaperChecks[paper.paperId];
              return (
                <li
                  key={paper.paperId}
                  className="grid gap-3 rounded-md border border-rule bg-surface p-4"
                >
                  <div className="min-w-0">
                    <Link href={`/p/${paper.paperId}`} className="link text-base font-medium">
                      {paper.title}
                    </Link>
                    {paper.lastCheckFailedAt ? (
                      <FailedCheckNote
                        date={paper.lastCheckFailedAt}
                        explain={false}
                        className="mt-1.5"
                      />
                    ) : null}
                  </div>
                  <PaperCheckActions
                    targetId={target.id}
                    paperId={paper.paperId}
                    paperTitle={paper.title}
                    openCriticalCells={openChecks?.criticalCells ?? null}
                    openFullReplication={openChecks?.fullReplication ?? null}
                    action={requestPaperCheck}
                  />
                </li>
              );
            })}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
