import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { AccessionTag } from "@/components/common/AccessionTag";
import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { SpecimenFields, type SpecimenField } from "@/components/common/SpecimenFields";
import { BadgePreview } from "@/components/report/BadgePreview";
import { ClaimTable } from "@/components/report/ClaimTable";
import { CurrentVersion } from "@/components/report/CurrentVersion";
import { EnvironmentList } from "@/components/report/EnvironmentList";
import { FindingCard } from "@/components/report/FindingCard";
import { LinksSection } from "@/components/report/LinksSection";
import { RemovalRequest } from "@/components/report/RemovalRequest";
import { FailedCheckNote } from "@/components/status/FailedCheckNote";
import { PulseHistory } from "@/components/status/PulseHistory";
import { StatusBadge } from "@/components/status/StatusBadge";
import { Timeline } from "@/components/timeline/Timeline";
import { Button } from "@/components/ui/button";
import { plural } from "@/lib/format";
import { conditionText, levelText, SPECIMEN_TERMS } from "@/lib/labels";
import { getPublicPaper, type PublicPaperData } from "@/lib/queries/public-paper";
import type { FinalState, TagField } from "@/lib/types";

// Opt out of static-shell validation under Cache Components so every unknown, confidential or
// removed paper id calls notFound() before any shell streams and returns a real HTTP 404 (R15.3).
export const instant = false;

type PageParams = { params: Promise<{ paperId: string }> };

export async function generateMetadata({ params }: PageParams): Promise<Metadata> {
  const { paperId } = await params;
  const paper = await getPublicPaper(paperId);
  // An unknown or non-public id is a 404 in metadata too, so no part of the response starts 200.
  if (!paper) notFound();
  return {
    title: paper.title,
    description: `${paper.label}. Pulse history and latest report for the code and data published with this paper.`,
  };
}

const finalStateText: Record<FinalState, string> = {
  working: "working",
  repaired: "repaired",
  unrepairable: "unrepairable",
  data_missing: "data missing",
};

function tagFields(paper: PublicPaperData): TagField[] {
  const published = paper.publishedOn
    ? paper.publicationDateSource
      ? `${paper.publishedOn} (${paper.publicationDateSource})`
      : paper.publishedOn
    : "Not recorded";

  const fields: TagField[] = [{ term: SPECIMEN_TERMS.published, value: published }];

  if (paper.venue) {
    fields.push({ term: SPECIMEN_TERMS.venue, value: paper.venue });
  }

  fields.push({
    term: SPECIMEN_TERMS.repository,
    value: paper.repository
      ? paper.repository.display
      : paper.codeLinkNotFound
        ? "Code link not found"
        : "Not recorded",
    mono: Boolean(paper.repository),
    path: Boolean(paper.repository),
  });

  fields.push({
    term: SPECIMEN_TERMS.notebook,
    value: paper.notebook ?? "Not recorded",
    mono: Boolean(paper.notebook),
    path: Boolean(paper.notebook),
  });

  fields.push({
    term: SPECIMEN_TERMS.condition,
    value: conditionText(paper.levelReached, paper.checkedAt),
  });

  return fields;
}

function headerFields(paper: PublicPaperData): SpecimenField[] {
  const fields: SpecimenField[] = [];

  if (paper.doi && paper.doiUrl) {
    fields.push({
      label: "DOI",
      mono: true,
      value: (
        <a className="link" href={paper.doiUrl}>
          <BreakableText text={paper.doi} />
        </a>
      ),
    });
  }

  if (paper.arxivId && paper.arxivUrl) {
    fields.push({
      label: "arXiv",
      mono: true,
      value: (
        <a className="link" href={paper.arxivUrl}>
          <BreakableText text={paper.arxivId} />
        </a>
      ),
    });
  }

  if (paper.publishedOn) {
    fields.push({
      label: SPECIMEN_TERMS.published,
      value: (
        <>
          <time dateTime={paper.publishedOn}>{paper.publishedOn}</time>
          {paper.publicationDateSource ? (
            <span className="text-ink-soft"> ({paper.publicationDateSource})</span>
          ) : null}
        </>
      ),
    });
  }

  if (paper.checkedAt) {
    fields.push({
      label: "Last check",
      value: <time dateTime={paper.checkedAt}>{paper.checkedAt}</time>,
    });
  }

  if (paper.repository) {
    const repo = paper.repository;
    const repoMeta = [
      repo.license ?? null,
      repo.lastPush ? `last push ${repo.lastPush}` : null,
      repo.notebookCount > 0 ? plural(repo.notebookCount, "notebook") : null,
    ].filter(Boolean);

    fields.push({
      label: SPECIMEN_TERMS.repository,
      value: (
        <>
          <a className="link font-mono text-[0.875rem]" href={repo.url}>
            <BreakableText text={repo.display} />
          </a>
          {repoMeta.length > 0 ? (
            <span className="text-ink-soft"> {repoMeta.join(", ")}</span>
          ) : null}
        </>
      ),
    });
  } else if (paper.notebookUrl) {
    fields.push({
      label: SPECIMEN_TERMS.notebook,
      mono: true,
      value: (
        <a className="link" href={paper.notebookUrl}>
          <BreakableText text={paper.notebookUrl.replace(/^https?:\/\//, "")} />
        </a>
      ),
    });
  } else if (paper.codeLinkNotFound) {
    fields.push({
      label: SPECIMEN_TERMS.repository,
      value: <span className="text-ink-soft">Code link not found</span>,
    });
  }

  return fields;
}

function hasAnyLinks(links: NonNullable<PublicPaperData["report"]>["links"]): boolean {
  return (
    links.dead.length > 0 ||
    links.couldNotCheck.length > 0 ||
    links.recovered.length > 0 ||
    links.works.length > 0 ||
    links.outages.length > 0
  );
}

/**
 * Public paper health page (`/p/[paperId]`, web-panel R10, R14, R15).
 *
 * The existence check runs ahead of any Suspense boundary (and this route has no loading.tsx) so
 * non-public, removed or unknown ids return a real HTTP 404.
 */
export default async function PaperPage({ params }: PageParams) {
  const { paperId } = await params;
  const paper = await getPublicPaper(paperId);
  if (!paper) notFound();

  const report = paper.report;
  const fields = headerFields(paper);
  const badgeLabel = report ? report.label : paper.label;
  const badgeDate = report ? report.badgeDate : paper.badgeDate;
  const hideEmptyClaimLegend =
    report !== null && report.finalState === "data_missing" && report.claims.length === 0;
  const hasReportAside =
    report !== null &&
    (report.environment.length > 0 || report.currentVersion !== null || report.stages.length > 0);

  return (
    <div className="wrap pt-8 pb-4 lg:pt-10">
      <section
        aria-labelledby="paper-title"
        className="grid grid-cols-[minmax(0,1fr)] gap-x-8 gap-y-5 md:grid-cols-[minmax(0,1fr)_18rem] lg:grid-cols-[minmax(0,1fr)_var(--side)] lg:gap-x-12"
      >
        <div className="min-w-0 md:col-start-1">
          <h1 id="paper-title" className="max-w-[25em] min-w-0 text-2xl font-semibold">
            {paper.title}
          </h1>
          <div className="mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-1.5">
            <StatusBadge label={paper.label} size="md" />
            {paper.reasonCode ? (
              <span className="text-sm text-ink-soft">
                Reason code: <code>{paper.reasonCode}</code>
              </span>
            ) : null}
          </div>
        </div>

        <div className="grid min-w-0 gap-3 self-start md:col-start-2 md:row-span-3 md:row-start-1">
          <AccessionTag
            accession={paper.accession}
            accessionPending={paper.accessionPending}
            label={paper.label}
            fields={tagFields(paper)}
          />
          {paper.lastCheckFailedAt ? <FailedCheckNote date={paper.lastCheckFailedAt} /> : null}
        </div>

        {fields.length > 0 ? (
          <SpecimenFields
            className="max-w-[46rem] min-w-0 md:col-start-1"
            fields={fields}
          />
        ) : null}

        <div className="min-w-0 border-t border-rule pt-4 md:col-start-1">
          <h2 className="sr-only">Badge and removal</h2>
          <div className="grid max-w-[46rem] grid-cols-[minmax(0,1fr)] gap-x-8 gap-y-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,15rem)] lg:items-start">
            <BadgePreview label={badgeLabel} date={badgeDate} paperId={paper.id} />
            <RemovalRequest />
          </div>
        </div>
      </section>

      <PulseHistory
        className="mt-10"
        checks={paper.checks}
        running={paper.running}
        asOf={paper.asOf}
        summary={paper.historySummary}
      />

      <section
        id="report"
        aria-labelledby="report-title"
        tabIndex={-1}
        className="mt-14 scroll-mt-6 outline-none"
      >
        {report ? (
          <>
            <div className="mb-8 flex flex-wrap items-baseline gap-x-8 gap-y-2 border-b border-rule pb-4">
              <h2 id="report-title" className="text-xl">
                Latest report
              </h2>
              <p className="text-ink-soft">
                {report.checkNumber !== null ? `Check ${report.checkNumber}, ` : ""}
                <time dateTime={report.checkedAt}>{report.checkedAt}</time>.
                {report.finalState ? ` Final state: ${finalStateText[report.finalState]}.` : ""}
                {report.achievedLevelLabel
                  ? ` Level reached: ${report.achievedLevelLabel}.`
                  : report.levelReached !== null
                    ? ` Level reached: ${levelText(report.levelReached)}.`
                    : ""}
              </p>
              <div className="flex items-center gap-4 sm:ml-auto">
                {report.stages.length > 0 ? (
                  <a className="link" href="#timeline-title">
                    Run timeline
                  </a>
                ) : null}
                {report.pdfAvailable ? (
                  <Button asChild variant="outline">
                    <Link href={`/reports/${report.id}/pdf`}>Download PDF</Link>
                  </Button>
                ) : (
                  <Button type="button" variant="outline" disabled>
                    PDF not available
                  </Button>
                )}
              </div>
            </div>

            <div className="grid grid-cols-[minmax(0,1fr)] gap-12 lg:grid-cols-[minmax(0,46rem)_var(--side)] lg:items-start lg:justify-between">
              <div className="min-w-0">
                {report.currentVersionResult ? (
                  <section
                    aria-labelledby="current-version-result-title"
                    className="mb-10 rounded-md border border-rule bg-surface px-5 py-4"
                  >
                    <h3 id="current-version-result-title" className="text-lg">
                      Current version
                    </h3>
                    <p className="mt-2 text-ink">
                      Default-branch check: {report.currentVersionResult.status}.
                      {report.currentVersionResult.summary
                        ? ` ${report.currentVersionResult.summary}`
                        : ""}
                    </p>
                    <p className="mt-1 text-sm text-ink-soft">
                      Checked separately from the publication-date revision; this result does not
                      change the paper&rsquo;s status label.
                      {report.currentVersionResult.ref ? (
                        <>
                          {" "}
                          Revision: <code>{report.currentVersionResult.ref}</code>.
                        </>
                      ) : null}
                      {report.currentVersionResult.checkedAt ? (
                        <>
                          {" "}
                          Checked{" "}
                          <time dateTime={report.currentVersionResult.checkedAt}>
                            {report.currentVersionResult.checkedAt}
                          </time>
                          .
                        </>
                      ) : null}
                    </p>
                  </section>
                ) : null}

                {report.findings.length > 0 ? (
                  <div className="grid grid-cols-[minmax(0,1fr)] gap-12">
                    {report.findings.map((f) => (
                      <FindingCard key={f.id} finding={f} />
                    ))}
                  </div>
                ) : (
                  <p className="max-w-[var(--measure)]">No findings in this check.</p>
                )}

                <section aria-labelledby="claims-title" className="mt-12">
                  <h3 id="claims-title" className="mb-3 text-lg">
                    Claims
                  </h3>
                  {report.claimSummary.length > 0 ? (
                    <p className="mb-3 text-sm text-ink-soft">
                      Verdict summary:{" "}
                      {report.claimSummary.map((item) => `${item.count} ${item.verdict}`).join(", ")}.
                    </p>
                  ) : null}
                  {hideEmptyClaimLegend ? (
                    <p className="max-w-[var(--measure)] text-ink-soft">{report.claimsNote}</p>
                  ) : (
                    <ClaimTable claims={report.claims} emptyNote={report.claimsNote} />
                  )}
                </section>

                <div className="mt-12">
                  {hasAnyLinks(report.links) ? (
                    <LinksSection links={report.links} />
                  ) : (
                    <section aria-labelledby="links-title">
                      <h3 id="links-title" className="text-lg">
                        Links
                      </h3>
                      <p className="mt-2 text-ink-soft">
                        {report.codeLinkNotFound
                          ? "Code link not found."
                          : "No link checks were recorded in this report."}
                      </p>
                    </section>
                  )}
                </div>
              </div>

              {hasReportAside ? (
                <aside
                  aria-label="Record of this check"
                  className="min-w-0 rounded-md border border-rule bg-surface px-5 [&>*]:border-t [&>*]:border-rule [&>*]:py-5 [&>*:first-child]:border-t-0"
                >
                  {report.environment.length > 0 ? (
                    <EnvironmentList entries={report.environment} />
                  ) : null}
                  {report.currentVersion ? <CurrentVersion info={report.currentVersion} /> : null}
                  {report.stages.length > 0 ? <Timeline stages={report.stages} /> : null}
                </aside>
              ) : null}
            </div>
          </>
        ) : (
          <>
            <h2 id="report-title" className="mb-4 text-xl">
              Latest report
            </h2>
            <EmptyState title="No report to show for this paper" as="h3">
              <p>No check has finished yet. The first report appears after a check has finished.</p>
            </EmptyState>
          </>
        )}
      </section>
    </div>
  );
}
