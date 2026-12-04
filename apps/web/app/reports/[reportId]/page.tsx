import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { BreakableText } from "@/components/common/BreakableText";
import { CopyButton } from "@/components/common/CopyButton";
import { ErrorState } from "@/components/common/ErrorState";
import { SpecimenFields, type SpecimenField } from "@/components/common/SpecimenFields";
import { ClaimTable } from "@/components/report/ClaimTable";
import { CurrentVersion } from "@/components/report/CurrentVersion";
import { EnvironmentList } from "@/components/report/EnvironmentList";
import { FindingCard } from "@/components/report/FindingCard";
import { LinksSection } from "@/components/report/LinksSection";
import { FailedCheckNote } from "@/components/status/FailedCheckNote";
import { PulseLine } from "@/components/status/PulseLine";
import { StatusBadge } from "@/components/status/StatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { getReportById, type ReportPageData, type ReportRunType } from "@/lib/queries/report";

type PageParams = { params: Promise<{ reportId: string }> };

// Dynamic, RLS-checked route: block until visibility and existence are verified so unknown or
// non-visible reports return a real HTTP 404 rather than a streamed 200 shell (web-panel R16.2).
export const instant = false;
export const unstable_paramMatching = { reportId: "blocking" } as const;

const RUN_TYPE_LABEL: Record<ReportRunType, string> = {
  link_pulse: "Link pulse",
  code_pulse: "Code pulse",
  full_replication: "Full replication",
};

function metadataFields(report: ReportPageData): SpecimenField[] {
  const fields: SpecimenField[] = [
    {
      label: "Checked",
      value: <time dateTime={report.checkedDate}>{report.checkedDate}</time>,
    },
    {
      label: "Run type",
      value: RUN_TYPE_LABEL[report.runType],
    },
  ];
  if (report.levelLabel) {
    fields.push({
      label: "Level",
      value: report.levelLabel,
    });
  }
  if (report.doi) {
    fields.push({
      label: "DOI",
      mono: true,
      value: <BreakableText text={report.doi} />,
    });
  }
  if (report.arxivId) {
    fields.push({
      label: "arXiv",
      mono: true,
      value: <BreakableText text={report.arxivId} />,
    });
  }
  if (report.confidential) {
    fields.push({
      label: "Access",
      value: "Confidential journal submission",
    });
  }
  return fields;
}

export async function generateMetadata({ params }: PageParams): Promise<Metadata> {
  const { reportId } = await params;
  const result = await getReportById(reportId);
  if (result.status === "not_found") notFound();
  if (result.status === "invalid") {
    return { title: "Report unavailable" };
  }
  return {
    title: `${result.data.paperTitle} report`,
    description:
      result.data.publicLabel ??
      `Check report recorded on ${result.data.checkedDate}.`,
  };
}

/**
 * Full report page (web-panel R11): header with pulse line, verbatim status label, reason code,
 * achieved level label and failed-check note, followed by current-version block, findings, claim
 * table, links groups, environment with package copy button, and version/date metadata.
 */
export default async function ReportPage({ params }: PageParams) {
  const { reportId } = await params;
  const result = await getReportById(reportId);

  if (result.status === "not_found") notFound();
  if (result.status === "invalid") {
    return (
      <ErrorState
        title="This report could not be read"
        homeHref="/board"
        homeLabel="Back to the board"
      >
        <p>
          The stored report record is incomplete and cannot be rendered. Earlier reports remain
          available from the board.
        </p>
      </ErrorState>
    );
  }

  const report = result.data;
  const hideEmptyClaimLegend =
    report.overallStatus === "data_missing" && report.claims.length === 0;

  return (
    <div className="wrap pt-6 pb-12 lg:pt-8">
      <header className="border-b border-rule pb-5">
        <div className="flex flex-wrap items-start justify-between gap-x-8 gap-y-4">
          <div className="min-w-0 flex-1">
            <h1 className="max-w-[25em] min-w-0 text-2xl font-semibold">{report.paperTitle}</h1>
          </div>

          <div className="flex flex-wrap items-center gap-4">
            <Link className="link text-sm" href={`/papers/${report.paperId}/reports`}>
              Report history
            </Link>
            <Link className="link text-sm" href={`/runs/${report.runId}`}>
              Run timeline
            </Link>
            {report.resurrectionSpecId ? (
              <Link className="link text-sm" href={`/reports/${report.id}/spec`}>
                Resurrection spec
              </Link>
            ) : null}
            {report.pdfAvailable ? (
              <Button asChild variant="outline" size="sm">
                <a href={`/reports/${report.id}/pdf`}>Download PDF</a>
              </Button>
            ) : (
              <Button type="button" variant="outline" size="sm" disabled>
                PDF not available
              </Button>
            )}
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-x-5 gap-y-3">
          <PulseLine points={report.pulsePoints} className="shrink-0" />

          {report.publicLabel ? (
            <StatusBadge label={report.publicLabel} size="md" />
          ) : (
            <span className="inline-flex flex-wrap items-center gap-2 text-base font-medium text-ink">
              {report.confidential ? <Badge variant="secondary">Confidential</Badge> : null}
              <span>{report.overallStatus ?? "Unreported"}</span>
            </span>
          )}

          {report.reasonCode ? (
            <span className="text-sm text-ink-soft">
              Reason: <code className="text-ink">{report.reasonCode}</code>
            </span>
          ) : null}

          {report.levelLabel ? (
            <span className="text-sm text-ink-soft">
              Level reached: <span className="text-ink">{report.levelLabel}</span>
            </span>
          ) : null}
        </div>

        {report.lastCheckFailedDate ? (
          <FailedCheckNote date={report.lastCheckFailedDate} className="mt-3" />
        ) : null}

        {report.changesSincePrevious ? (
          <p className="mt-3 max-w-[var(--measure)] text-sm text-ink-soft">
            {report.changesSincePrevious}
          </p>
        ) : null}

        {report.repairableNote ? (
          <p className="mt-2 max-w-[var(--measure)] text-sm text-ink-soft">
            {report.repairableNote}
          </p>
        ) : null}

        <SpecimenFields className="mt-5 max-w-[46rem] min-w-0" fields={metadataFields(report)} />
      </header>

      <div className="mt-8 grid grid-cols-[minmax(0,1fr)] gap-10 md:grid-cols-[minmax(0,1fr)_18rem] md:items-start lg:grid-cols-[minmax(0,46rem)_var(--side)] lg:justify-between">
        <div className="min-w-0">
          {report.currentVersionResult ? (
            <section
              aria-labelledby="current-version-title"
              className="mb-10 rounded-md border border-rule bg-surface px-5 py-4"
            >
              <h2 id="current-version-title" className="text-lg">
                Current version
              </h2>
              {report.currentVersionResult.status ? (
                <p className="mt-2 text-ink">
                  Default-branch check: {report.currentVersionResult.status}.
                </p>
              ) : null}
              <p className="mt-2 text-sm text-ink-soft">
                {report.currentVersionResult.note}
                {report.currentVersionResult.commit ? (
                  <>
                    {" "}
                    Commit:{" "}
                    <code className="text-ink">
                      <BreakableText text={report.currentVersionResult.commit} />
                    </code>
                    .
                  </>
                ) : null}
                {report.currentVersionResult.checkedAt ? (
                  <>
                    {" "}
                    Checked{" "}
                    <time dateTime={report.currentVersionResult.checkedAt}>
                      {report.currentVersionResult.checkedAt.slice(0, 10)}
                    </time>
                    .
                  </>
                ) : null}
              </p>
            </section>
          ) : null}

          <section aria-labelledby="findings-title" className="min-w-0">
            <h2 id="findings-title" className="mb-6 text-xl">
              Findings
            </h2>
            {report.findings.length > 0 ? (
              <div className="grid grid-cols-[minmax(0,1fr)] gap-12">
                {report.findings.map((finding) => (
                  <FindingCard key={finding.id} finding={finding} />
                ))}
              </div>
            ) : (
              <p className="max-w-[var(--measure)] text-ink-soft">No findings in this check.</p>
            )}
          </section>

          <section aria-labelledby="claims-title" className="mt-12 min-w-0">
            <h2 id="claims-title" className="mb-3 text-xl">
              Claims
            </h2>
            {hideEmptyClaimLegend ? (
              <p className="max-w-[var(--measure)] text-ink-soft">{report.claimsEmptyNote}</p>
            ) : (
              <ClaimTable claims={report.claims} emptyNote={report.claimsEmptyNote} />
            )}
          </section>

          <div className="mt-12 min-w-0">
            {report.links.hasAny ? (
              <>
                <LinksSection links={report.links.groups} />
                {report.links.codeLinkNotFound ? (
                  <p className="mt-4 max-w-[var(--measure)] text-sm text-ink-soft">
                    {report.links.codeLinkNote ?? "Code link not found."}
                  </p>
                ) : null}
              </>
            ) : (
              <section aria-labelledby="links-title">
                <h3 id="links-title" className="text-lg">
                  Links
                </h3>
                <p className="mt-2 max-w-[var(--measure)] text-ink-soft">
                  {report.links.codeLinkNotFound
                    ? (report.links.codeLinkNote ?? "Code link not found.")
                    : "No link checks were recorded in this report."}
                </p>
              </section>
            )}
          </div>
        </div>

        <aside
          aria-label="Record of this check"
          className="min-w-0 rounded-md border border-rule bg-surface px-5 [&>*]:border-t [&>*]:border-rule [&>*]:py-5 [&>*:first-child]:border-t-0"
        >
          <div className="min-w-0">
            <EnvironmentList entries={report.environment.entries} />
            {report.environment.packagesText ? (
              <div className="mt-2">
                <CopyButton text={report.environment.packagesText} label="Copy packages" />
              </div>
            ) : null}
          </div>
          {report.versionUsed ? <CurrentVersion info={report.versionUsed} /> : null}
        </aside>
      </div>
    </div>
  );
}
