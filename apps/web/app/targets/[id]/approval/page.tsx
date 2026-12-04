import type { Metadata } from "next";
import Link from "next/link";
import { notFound, redirect } from "next/navigation";
import { Suspense } from "react";

import { decideSubunitApproval } from "@/app/targets/[id]/approval/actions";
import { ApprovalScreen } from "@/components/targets/ApprovalScreen";
import { Skeleton } from "@/components/ui/skeleton";
import { getSubunitApprovalData } from "@/lib/queries/institutions";
import { createClient } from "@/lib/supabase/server";

export const instant = false;

export const metadata: Metadata = {
  title: "Sub-unit approval",
  description:
    "Review the matched author list written by the resolver for a sub-unit without a ROR ID, and approve or reject it once.",
};

type PageProps = {
  params: Promise<{ id: string }>;
};

function ApprovalSkeleton() {
  return (
    <div className="mt-8 grid max-w-[44rem] gap-6" aria-busy="true">
      <p role="status" className="sr-only">
        Loading sub-unit author matches
      </p>
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-12 w-64" />
      <Skeleton className="h-44 w-full" />
    </div>
  );
}

async function ApprovalSection({ params }: PageProps) {
  const { id } = await params;

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();

  if (!user) {
    redirect(`/sign-in?next=${encodeURIComponent(`/targets/${id}/approval`)}`);
  }

  const data = await getSubunitApprovalData(supabase, id, user.id);
  if (!data) {
    notFound();
  }

  return <ApprovalScreen data={data} action={decideSubunitApproval} className="mt-8" />;
}

/**
 * Approval page for a non-ROR sub-unit target (web-panel R7.5-R7.10).
 * Reads stored author matches from `public.subunit_author_matches` under the owner's RLS session
 * and never calls the resolver synchronously.
 */
export default function SubunitApprovalPage({ params }: PageProps) {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <div className="flex flex-wrap items-baseline justify-between gap-4">
        <h1 className="text-2xl">Sub-unit approval</h1>
        <Link href="/targets" className="link text-sm">
          View your targets
        </Link>
      </div>
      <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
        Review the authors the resolver matched to this sub-unit. You can approve or reject the
        whole list once.
      </p>

      <Suspense fallback={<ApprovalSkeleton />}>
        <ApprovalSection params={params} />
      </Suspense>
    </div>
  );
}
