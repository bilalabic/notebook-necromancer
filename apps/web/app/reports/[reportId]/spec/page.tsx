import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { Button } from "@/components/ui/button";
import { isUuid, signResurrectionUrl } from "@/lib/signed-urls";
import { createClient } from "@/lib/supabase/server";

// Dynamic RLS-checked route: block until access is verified so unauthorized/unknown ids return a
// real HTTP 404 rather than a streamed 200 shell (DESIGN.md section 13).
export const instant = false;

export const metadata: Metadata = {
  title: "Resurrection spec",
  description:
    "The requirements, design and tasks documents generated for this run, rendered as plain text.",
};

type PageProps = {
  params: Promise<{ reportId: string }>;
};

type ReportRow = {
  id: string;
  run_id: string;
  paper_id: string;
  checked_at: string;
};

type SpecRow = {
  run_id: string;
  requirements_key: string | null;
  design_key: string | null;
  tasks_key: string | null;
  created_at: string | null;
};

type LoadedDocument = {
  id: string;
  title: string;
  key: string | null;
  content: string | null;
};

async function fetchPlainDocument(
  runId: string,
  id: string,
  title: string,
  key: string | null,
): Promise<LoadedDocument> {
  if (!key) {
    return { id, title, key: null, content: null };
  }
  const signed = await signResurrectionUrl(runId, key);
  if (!signed.ok) {
    return { id, title, key, content: null };
  }
  try {
    const response = await fetch(signed.url, { cache: "no-store" });
    if (!response.ok) {
      return { id, title, key, content: null };
    }
    const content = await response.text();
    return { id, title, key, content };
  } catch {
    return { id, title, key, content: null };
  }
}

/** Resurrection spec viewer (web-panel R11.9): three Markdown files rendered as plain text. */
export default async function ResurrectionSpecPage({ params }: PageProps) {
  const { reportId } = await params;
  if (!isUuid(reportId)) notFound();

  const supabase = await createClient();
  const { data: reportData, error: reportError } = await supabase
    .from("reports")
    .select("id, run_id, paper_id, checked_at")
    .eq("id", reportId)
    .maybeSingle();
  if (reportError || !reportData) notFound();

  const report = reportData as ReportRow;
  const { data: specData, error: specError } = await supabase
    .from("resurrection_specs")
    .select("run_id, requirements_key, design_key, tasks_key, created_at")
    .eq("run_id", report.run_id)
    .maybeSingle();
  if (specError || !specData) notFound();

  const spec = specData as SpecRow;
  const documents = await Promise.all([
    fetchPlainDocument(spec.run_id, "requirements", "Requirements", spec.requirements_key),
    fetchPlainDocument(spec.run_id, "design", "Design", spec.design_key),
    fetchPlainDocument(spec.run_id, "tasks", "Tasks", spec.tasks_key),
  ]);

  const checkedDate = report.checked_at.slice(0, 10);

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="grid gap-4 border-b border-rule pb-6 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold">Resurrection spec</h1>
          <p className="mt-2 max-w-[var(--measure)] text-ink-soft">
            Run <code className="font-mono text-sm text-ink"><BreakableText text={report.run_id} /></code>{" "}
            checked on <time dateTime={report.checked_at}>{checkedDate}</time>. Shown as plain
            text from the stored Markdown documents.
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button asChild variant="outline" size="sm">
            <Link href={`/reports/${report.id}`}>Back to report</Link>
          </Button>
          <Button asChild variant="outline" size="sm">
            <Link href={`/papers/${report.paper_id}/reports`}>Report history</Link>
          </Button>
        </div>
      </header>

      <div className="mt-8 grid gap-10">
        {documents.map((doc) => (
          <section key={doc.id} aria-labelledby={`spec-${doc.id}`} className="min-w-0">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 id={`spec-${doc.id}`} className="text-lg font-semibold">
                {doc.title}
              </h2>
              {doc.key ? (
                <code className="min-w-0 font-mono text-xs text-ink-soft">
                  <BreakableText text={doc.key} />
                </code>
              ) : null}
            </div>

            {doc.content !== null ? (
              <pre
                tabIndex={0}
                aria-label={`${doc.title} document`}
                className="scroll-x mt-3 max-h-[36rem] overflow-auto rounded-md border border-rule bg-well p-4 font-mono text-sm leading-relaxed whitespace-pre-wrap text-ink"
              >
                {doc.content}
              </pre>
            ) : (
              <EmptyState title={`${doc.title} unavailable`} as="h3" className="mt-3">
                This document could not be loaded from storage.
              </EmptyState>
            )}
          </section>
        ))}
      </div>
    </div>
  );
}
