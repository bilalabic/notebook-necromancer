import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { DEMO_TODAY, getPaper, getPaperIds } from "@/lib/demo";
import { levelText } from "@/lib/labels";
import { accessionNumber, plural } from "@/lib/format";
import type { FinalState, PaperRecord, TagField } from "@/lib/types";
import { AccessionTag } from "@/components/common/AccessionTag";
import { EmptyState } from "@/components/common/EmptyState";
import { IllustrativeNote } from "@/components/common/IllustrativeNote";
import { BadgePreview } from "@/components/report/BadgePreview";
import { ClaimTable } from "@/components/report/ClaimTable";
import { CurrentVersion } from "@/components/report/CurrentVersion";
import { EnvironmentList } from "@/components/report/EnvironmentList";
import { FindingCard } from "@/components/report/FindingCard";
import { LinksSection } from "@/components/report/LinksSection";
import { RemovalRequest } from "@/components/report/RemovalRequest";
import { FailedCheckNote } from "@/components/status/FailedCheckNote";
import { PulseHistory } from "@/components/status/PulseHistory";
import { Timeline } from "@/components/timeline/Timeline";
import { Button } from "@/components/ui/button";

type PageParams = { params: Promise<{ paperId: string }> };

export function generateStaticParams(): { paperId: string }[] {
  return getPaperIds().map((paperId) => ({ paperId }));
}

export async function generateMetadata({ params }: PageParams): Promise<Metadata> {
  const { paperId } = await params;
  const paper = getPaper(paperId);
  // An unknown id is a 404 in metadata too, so no part of the response can start as a 200.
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

/** Readable text for the link to the paper's own page. */
function paperLinkText(paper: PaperRecord): string {
  if (paper.dataKind === "synthetic") return "Sample page";
  if (new URL(paper.paperUrl).hostname === "arxiv.org") return "arXiv page";
  if (paper.doi.startsWith("10.5281/zenodo")) return "Zenodo record";
  return "Journal page";
}

function tagFields(paper: PaperRecord): TagField[] {
  const collected = paper.publishedNote
    ? `${paper.publishedOn} (${paper.publishedNote})`
    : paper.publishedOn;
  const condition =
    paper.levelReached === null || paper.checkedAt === null
      ? "Not checked yet."
      : `Level ${levelText(paper.levelReached)}. Checked ${paper.checkedAt}.`;
  return [
    { term: "Collected", value: collected },
    { term: "Venue", value: paper.venue },
    { term: "Repository", value: paper.repository.url.replace(/^https?:\/\//, ""), mono: true, path: true },
    { term: "Notebook", value: paper.notebook, mono: true, path: true },
    { term: "Condition", value: condition },
  ];
}

/**
 * Status code of an unknown id. With Cache Components a notFound() that runs after the shell has
 * streamed keeps its 200 (Next.js 16 docs: file-conventions/loading.md, "Status codes"). This
 * route therefore has no loading.js and no Suspense boundary above the check: the known ids come
 * from generateStaticParams, and the id is checked first, before any other content renders.
 * When the data comes from Supabase, keep the existence check ahead of any Suspense boundary
 * (or in proxy.ts) so the 404 stays a real 404. `PaperSkeleton` is ready for the parts below it.
 */
export default async function PaperPage({ params }: PageParams) {
  const { paperId } = await params;
  const paper = getPaper(paperId);
  if (!paper) notFound();

  const report = paper.report;
  const repo = paper.repository;

  return (
    <div className="wrap pt-8 pb-4 lg:pt-10">
      <section
        aria-labelledby="paper-title"
        className="grid gap-x-12 gap-y-5 lg:grid-cols-[minmax(0,1fr)_var(--side)]"
      >
        <h1 id="paper-title" className="text-2xl max-w-[25em] font-semibold lg:col-start-1">
          {paper.title}
        </h1>

        <div className="grid gap-3 self-start lg:col-start-2 lg:row-span-3 lg:row-start-1">
          <AccessionTag
            accession={accessionNumber(paper.publishedOn, paper.doi)}
            label={paper.label}
            fields={tagFields(paper)}
          />
          {paper.lastCheckFailedAt ? <FailedCheckNote date={paper.lastCheckFailedAt} /> : null}
        </div>

        <dl className="grid max-w-[46rem] gap-y-2 lg:col-start-1">
          <div className="grid grid-cols-[6.25rem_minmax(0,1fr)] gap-x-3">
            <dt className="pt-0.5 text-sm text-ink-soft">DOI</dt>
            <dd className="m-0 wrap-anywhere">
              <a className="link font-mono text-[0.9375rem]" href={paper.doiUrl}>
                {paper.doi}
              </a>
            </dd>
          </div>
          <div className="grid grid-cols-[6.25rem_minmax(0,1fr)] gap-x-3">
            <dt className="pt-0.5 text-sm text-ink-soft">Paper</dt>
            <dd className="m-0 wrap-anywhere">
              <a className="link" href={paper.paperUrl}>
                {paperLinkText(paper)}
              </a>
            </dd>
          </div>
          <div className="grid grid-cols-[6.25rem_minmax(0,1fr)] gap-x-3">
            <dt className="pt-0.5 text-sm text-ink-soft">Repository</dt>
            <dd className="m-0 wrap-anywhere">
              <a className="link font-mono text-[0.9375rem]" href={repo.url}>
                {repo.url.replace(/^https?:\/\//, "")}
              </a>
              <span className="text-ink-soft">
                {" "}
                {repo.license ?? "no license file"}, last push {repo.lastPush},{" "}
                {plural(repo.notebookCount, "notebook")}
              </span>
            </dd>
          </div>
        </dl>

        <IllustrativeNote
          kind={paper.dataKind === "synthetic" ? "synthetic" : "illustrative"}
          className="lg:col-start-1"
        />
      </section>

      <PulseHistory
        className="mt-10"
        checks={paper.checks}
        running={paper.running}
        asOf={DEMO_TODAY}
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
                Check {report.checkNumber}, <time dateTime={report.checkedAt}>{report.checkedAt}</time>.
                Final state: {finalStateText[report.finalState]}. Level reached:{" "}
                {levelText(report.levelReached)}.
              </p>
              <div className="flex items-center gap-4 sm:ml-auto">
                <a className="link" href="#timeline-title">
                  Run timeline
                </a>
                <Button type="button" variant="outline" disabled>
                  PDF not available
                </Button>
              </div>
            </div>

            <div className="grid gap-12 lg:grid-cols-[minmax(0,46rem)_var(--side)] lg:justify-between lg:items-start">
              <div className="min-w-0">
                {report.findings.length > 0 ? (
                  <div className="grid gap-12">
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
                  <ClaimTable claims={report.claims} emptyNote={report.claimsNote} />
                </section>

                <div className="mt-12">
                  <LinksSection links={report.links} />
                </div>
              </div>

              <aside
                aria-label="Record of this check"
                className="rounded-md border border-rule bg-surface px-5 [&>*]:border-t [&>*]:border-rule [&>*]:py-5 [&>*:first-child]:border-t-0"
              >
                <EnvironmentList entries={report.environment} />
                <CurrentVersion info={report.currentVersion} />
                <Timeline stages={report.stages} />
                <BadgePreview label={report.label} date={report.badgeDate} />
                <RemovalRequest />
              </aside>
            </div>
          </>
        ) : (
          <>
            <h2 id="report-title" className="mb-4 text-xl">
              Latest report
            </h2>
            <EmptyState title="No report to show for this paper" as="h3">
              {paper.checks.length === 0 ? (
                <p>No check has finished yet. The first report appears after a check has finished.</p>
              ) : (
                <p>
                  The full sample report is written for one paper only, the{" "}
                  <Link className="link" href="/p/emogi">
                    EMOGI paper
                  </Link>
                  . The pulse history above holds this paper&rsquo;s illustrative checks.
                </p>
              )}
            </EmptyState>
            <div className="mt-10 grid max-w-[48rem] gap-10 sm:grid-cols-2">
              <BadgePreview label={paper.label} date={paper.checkedAt} />
              <RemovalRequest />
            </div>
          </>
        )}
      </section>
    </div>
  );
}
