import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { connection } from "next/server";

import { decideRemovalRequest } from "@/app/operator/removals/actions";
import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorState } from "@/components/common/ErrorState";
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
import { createClient } from "@/lib/supabase/server";

export const instant = false;

export const metadata: Metadata = {
  title: "Removal requests",
  description: "Operator review queue for pending public-board removal requests.",
  robots: { index: false },
};

type PendingRemovalRow = {
  id: string;
  paper_id: string;
  requester_user_id: string | null;
  contact_email: string | null;
  status: string;
  created_at: string;
};

type PaperSummaryRow = {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
};

function formatIsoDate(iso: string): string {
  return iso.slice(0, 10);
}

/**
 * Operator removal review queue (`/operator/removals`, web-panel R10.6, R10.7).
 *
 * Accessible only when `users.is_operator = true`; non-operators and signed-out visitors receive
 * HTTP 404. Reads and writes run under the operator's session so RLS and grants apply directly.
 */
export default async function OperatorRemovalsPage() {
  await connection();

  let supabase;
  try {
    supabase = await createClient();
  } catch {
    notFound();
  }

  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();

  if (authError || !user) {
    notFound();
  }

  const { data: profile, error: profileError } = await supabase
    .from("users")
    .select("is_operator")
    .eq("id", user.id)
    .maybeSingle<{ is_operator: boolean }>();

  if (profileError || !profile?.is_operator) {
    notFound();
  }

  const { data: rows, error: listError } = await supabase
    .from("removal_requests")
    .select("id, paper_id, requester_user_id, contact_email, status, created_at")
    .eq("status", "pending")
    .order("created_at", { ascending: true })
    .returns<PendingRemovalRow[]>();

  if (listError) {
    return (
      <div className="wrap pt-8 pb-12 lg:pt-10">
        <h1 className="text-2xl font-semibold">Removal requests</h1>
        <ErrorState
          level={2}
          title="Could not load pending removal requests"
          homeHref="/explore"
          homeLabel="Back to the board"
          className="px-0 py-8 sm:py-10"
        >
          <p>The removal review queue could not be read right now. Reload the page to try again.</p>
        </ErrorState>
      </div>
    );
  }

  const pending = rows ?? [];
  const paperMap = new Map<string, PaperSummaryRow>();

  if (pending.length > 0) {
    const paperIds = [...new Set(pending.map((r) => r.paper_id))];
    const { data: papers } = await supabase
      .from("papers")
      .select("id, title, doi, arxiv_id")
      .in("id", paperIds)
      .returns<PaperSummaryRow[]>();

    for (const paper of papers ?? []) {
      paperMap.set(paper.id, paper);
    }
  }

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="max-w-[var(--measure)]">
        <h1 className="text-2xl font-semibold">Removal requests</h1>
        <p className="mt-3 text-ink-soft">
          Pending requests submitted from public paper pages. Accepting removes the paper from the
          public board, its public page and its badge; rejecting leaves it public.
        </p>
      </header>

      <section aria-labelledby="pending-queue-title" className="mt-10">
        <h2 id="pending-queue-title" className="mb-4 text-xl">
          Pending review
        </h2>

        {pending.length === 0 ? (
          <EmptyState title="No pending removal requests" as="h3" className="max-w-[46rem]">
            <p>All removal requests have been decided.</p>
          </EmptyState>
        ) : (
          <Table>
            <TableCaption>
              Pending removal requests ordered oldest first.
            </TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Paper</TableHead>
                <TableHead scope="col">Requester</TableHead>
                <TableHead scope="col">Requested</TableHead>
                <TableHead scope="col">Decision</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {pending.map((req) => {
                const paper = paperMap.get(req.paper_id);
                const identifier = paper?.doi ?? paper?.arxiv_id ?? req.paper_id;
                const requestedDate = formatIsoDate(req.created_at);
                return (
                  <TableRow key={req.id}>
                    <TableHead
                      scope="row"
                      className="h-auto py-3 align-top font-normal whitespace-normal text-ink"
                    >
                      <Link className="link font-medium" href={`/p/${req.paper_id}`}>
                        {paper?.title ?? req.paper_id}
                      </Link>
                      <span className="mt-1 block font-mono text-xs text-ink-soft">
                        <BreakableText text={identifier} />
                      </span>
                    </TableHead>
                    <TableCell className="py-3 whitespace-normal text-ink">
                      {req.contact_email ? (
                        <code className="break-all">{req.contact_email}</code>
                      ) : (
                        <span className="text-ink-soft">Signed-in account</span>
                      )}
                    </TableCell>
                    <TableCell className="py-3 whitespace-nowrap text-ink-soft">
                      <time dateTime={req.created_at}>{requestedDate}</time>
                    </TableCell>
                    <TableCell className="py-3 whitespace-nowrap">
                      <div className="flex flex-wrap items-center gap-2">
                        <form action={decideRemovalRequest}>
                          <input type="hidden" name="requestId" value={req.id} />
                          <input type="hidden" name="decision" value="accepted_operator" />
                          <Button type="submit" size="sm">
                            Accept
                          </Button>
                        </form>
                        <form action={decideRemovalRequest}>
                          <input type="hidden" name="requestId" value={req.id} />
                          <input type="hidden" name="decision" value="rejected" />
                          <Button type="submit" size="sm" variant="outline">
                            Reject
                          </Button>
                        </form>
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        )}
      </section>
    </div>
  );
}
