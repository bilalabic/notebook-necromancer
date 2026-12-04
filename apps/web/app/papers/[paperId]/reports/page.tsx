import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { StatusBadge } from "@/components/status/StatusBadge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { isUuid } from "@/lib/signed-urls";
import { createClient } from "@/lib/supabase/server";

// Dynamic RLS-checked route: block until the paper check resolves so unauthorized/unknown ids
// return a real HTTP 404 rather than a streamed 200 shell (DESIGN.md section 13).
export const instant = false;

export const metadata: Metadata = {
  title: "Report history",
  description:
    "Earlier reports for this paper, ordered newest first, with run type, status, changes and PDF links.",
};

type PageProps = {
  params: Promise<{ paperId: string }>;
};

type PaperRow = {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  confidential: boolean;
};

type ReportHistoryRow = {
  id: string;
  run_id: string;
  run_type: string;
  overall_status: string | null;
  reason_code: string | null;
  public_label: string | null;
  confidential: boolean;
  checked_at: string;
  created_at: string;
  pdf_state: string;
  pdf_key: string | null;
  report: Record<string, unknown> | null;
};

const RUN_TYPE_LABEL: Record<string, string> = {
  link_pulse: "Link pulse",
  code_pulse: "Code pulse",
  full_replication: "Full replication",
};

function formatRunType(runType: string): string {
  return RUN_TYPE_LABEL[runType] ?? runType;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.trim() !== "");
}

function countObjectKeys(value: unknown): number {
  const rec = asRecord(value);
  return rec ? Object.keys(rec).length : 0;
}

/** Extract the stored "changes since the previous report" text from a report JSON document. */
function describeChanges(reportJson: Record<string, unknown> | null): string {
  if (!reportJson) return "No diff recorded";

  const summary = asRecord(reportJson.summary);
  const summaryChanges = summary?.changes_since_previous;
  if (typeof summaryChanges === "string" && summaryChanges.trim() !== "") {
    return summaryChanges.trim();
  }
  const summaryList = asStringArray(summaryChanges);
  if (summaryList.length > 0) {
    return summaryList.join("; ");
  }

  const diff = asRecord(reportJson.diff) ?? asRecord(summaryChanges);
  if (!diff) return "No diff recorded";
  if (diff.first_report === true) return "First report";

  const parts: string[] = [];
  if (Array.isArray(diff.status) && diff.status.length === 2) {
    parts.push(`Status: ${String(diff.status[0])} to ${String(diff.status[1])}`);
  }
  if (Array.isArray(diff.level) && diff.level.length === 2) {
    parts.push(`Level: ${String(diff.level[0])} to ${String(diff.level[1])}`);
  }
  const added = asStringArray(diff.findings_added).length;
  if (added > 0) parts.push(`${added} finding${added === 1 ? "" : "s"} added`);
  const resolved = asStringArray(diff.findings_resolved).length;
  if (resolved > 0) parts.push(`${resolved} finding${resolved === 1 ? "" : "s"} resolved`);
  const links = countObjectKeys(diff.links_changed);
  if (links > 0) parts.push(`${links} link${links === 1 ? "" : "s"} changed`);
  const claims = countObjectKeys(diff.claims_changed);
  if (claims > 0) parts.push(`${claims} claim${claims === 1 ? "" : "s"} changed`);
  const packages = countObjectKeys(diff.packages_changed);
  if (packages > 0) parts.push(`${packages} package${packages === 1 ? "" : "s"} changed`);

  return parts.length > 0 ? parts.join("; ") : "No changes since the previous report";
}

function hasResurrectionSpec(reportJson: Record<string, unknown> | null): boolean {
  if (!reportJson) return false;
  const specId = reportJson.resurrection_spec_id;
  return typeof specId === "string" && specId.trim() !== "";
}

/** Paper report history (web-panel R12.1-R12.4): newest first with PDF and spec links. */
export default async function PaperReportsPage({ params }: PageProps) {
  const { paperId } = await params;
  if (!isUuid(paperId)) notFound();

  const supabase = await createClient();
  const { data: paperData, error: paperError } = await supabase
    .from("papers")
    .select("id, title, doi, arxiv_id, confidential")
    .eq("id", paperId)
    .maybeSingle();
  if (paperError || !paperData) notFound();

  const paper = paperData as PaperRow;
  const { data: reportRows, error: reportsError } = await supabase
    .from("reports")
    .select(
      "id, run_id, run_type, overall_status, reason_code, public_label, confidential, checked_at, created_at, pdf_state, pdf_key, report",
    )
    .eq("paper_id", paper.id)
    .order("checked_at", { ascending: false })
    .order("created_at", { ascending: false });

  if (reportsError) {
    throw new Error(`Failed to load report history: ${reportsError.message}`);
  }

  const reports = (reportRows ?? []) as ReportHistoryRow[];
  const identifier = paper.doi ?? paper.arxiv_id;

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="grid gap-3 border-b border-rule pb-6">
        <h1 className="text-2xl font-semibold">Report history</h1>
        <p className="max-w-[var(--measure)] text-ink">{paper.title}</p>
        {identifier ? (
          <p className="font-mono text-sm text-ink-soft">
            <BreakableText text={identifier} />
          </p>
        ) : null}
      </header>

      {reports.length === 0 ? (
        <EmptyState title="No reports yet" className="mt-8">
          Reports appear here newest first once a link check, code check or full replication ends.
        </EmptyState>
      ) : (
        <div className="mt-8 min-w-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Date</TableHead>
                <TableHead scope="col">Run type</TableHead>
                <TableHead scope="col">Status</TableHead>
                <TableHead scope="col">Changes since previous report</TableHead>
                <TableHead scope="col">Files</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {reports.map((row) => {
                const checkedDate = row.checked_at.slice(0, 10);
                const pdfReady = row.pdf_state === "done" && Boolean(row.pdf_key);
                const showSpec = hasResurrectionSpec(row.report);
                const changes = describeChanges(row.report);

                return (
                  <TableRow key={row.id}>
                    <TableCell className="whitespace-nowrap">
                      <Link className="link" href={`/reports/${row.id}`}>
                        <time dateTime={row.checked_at}>{checkedDate}</time>
                      </Link>
                    </TableCell>
                    <TableCell className="whitespace-nowrap">{formatRunType(row.run_type)}</TableCell>
                    <TableCell className="min-w-[14rem]">
                      {row.public_label ? (
                        <StatusBadge label={row.public_label} size="sm" />
                      ) : (
                        <span className="text-ink-soft">
                          {row.overall_status ?? "No status label"}
                        </span>
                      )}
                      {row.reason_code ? (
                        <p className="mt-1 font-mono text-xs text-ink-soft">
                          <BreakableText text={row.reason_code} />
                        </p>
                      ) : null}
                    </TableCell>
                    <TableCell className="max-w-[28rem] text-ink-soft">{changes}</TableCell>
                    <TableCell className="whitespace-nowrap">
                      <div className="flex flex-wrap items-center gap-2">
                        {pdfReady ? (
                          <Button asChild variant="outline" size="sm">
                            <a href={`/reports/${row.id}/pdf`}>Download PDF</a>
                          </Button>
                        ) : (
                          <Button type="button" variant="outline" size="sm" disabled>
                            PDF not available
                          </Button>
                        )}
                        {showSpec ? (
                          <Button asChild variant="ghost" size="sm">
                            <Link href={`/reports/${row.id}/spec`}>Resurrection spec</Link>
                          </Button>
                        ) : null}
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
