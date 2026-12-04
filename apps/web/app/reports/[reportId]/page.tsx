import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { BreakableText } from "@/components/common/BreakableText";
import { ErrorState } from "@/components/common/ErrorState";
import { SpecimenFields, type SpecimenField } from "@/components/common/SpecimenFields";
import { FindingCard } from "@/components/report/FindingCard";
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
 * achieved level label and failed-check note, followed by finding cards ordered by priority.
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

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="border-b border-rule pb-6">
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

        <div className="mt-5 flex flex-wrap items-center gap-x-5 gap-y-3">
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

        <SpecimenFields className="mt-6 max-w-[46rem] min-w-0" fields={metadataFields(report)} />
      </header>

      <div className="mt-10 grid grid-cols-[minmax(0,1fr)] gap-12 lg:grid-cols-[minmax(0,46rem)_var(--side)] lg:items-start lg:justify-between">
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
      </div>
    </div>
  );
}
