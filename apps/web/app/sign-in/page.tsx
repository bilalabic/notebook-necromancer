import { Suspense } from "react";
import type { Metadata } from "next";

import {
  parseSignInError,
  sanitizeNextPath,
} from "@/app/sign-in/auth-redirect";
import { SignInForm } from "@/app/sign-in/SignInForm";
import { Skeleton } from "@/components/ui/skeleton";

export const metadata: Metadata = {
  title: "Sign in",
  description:
    "Sign in with ORCID, GitHub, Google or a one-time email link to monitor papers and receive check reports.",
};

type SearchParams = Record<string, string | string[] | undefined>;
type PageProps = { searchParams: Promise<SearchParams> };

function firstParam(value: string | string[] | undefined): string | null {
  if (typeof value === "string") return value;
  if (Array.isArray(value) && value.length > 0) return value[0] ?? null;
  return null;
}

async function SignInCard({ searchParams }: PageProps) {
  const params = await searchParams;
  const nextPath = sanitizeNextPath(firstParam(params.next));
  const initialError = parseSignInError(firstParam(params.error));
  return <SignInForm nextPath={nextPath} initialError={initialError} />;
}

function SignInFallback() {
  return (
    <div className="mt-6 grid max-w-[30rem] gap-3 rounded-md border border-rule bg-surface p-5">
      <Skeleton className="h-6 w-48" />
      <Skeleton className="h-10 w-full" />
      <Skeleton className="h-10 w-full" />
      <Skeleton className="h-10 w-full" />
      <Skeleton className="mt-2 h-10 w-full" />
      <Skeleton className="h-10 w-full" />
    </div>
  );
}

/** Sign-in screen (web-panel R2): ORCID, GitHub, Google and one-time email link. */
export default function SignInPage({ searchParams }: PageProps) {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <h1 className="text-2xl font-semibold">Sign in</h1>
      <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
        Sign in to monitor papers, people or institutions and receive reports when code or links
        change.
      </p>

      <Suspense fallback={<SignInFallback />}>
        <SignInCard searchParams={searchParams} />
      </Suspense>
    </div>
  );
}
