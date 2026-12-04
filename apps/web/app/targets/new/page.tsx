import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { addTarget } from "@/app/targets/new/actions";
import { InstitutionSearchPanel } from "@/app/targets/new/InstitutionSearchPanel";
import { AddTargetTabs } from "@/components/targets/AddTargetTabs";
import {
  detectFormat,
  isFrequency,
  isTargetType,
  tabFor,
} from "@/components/targets/detect-format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { classify } from "@/lib/inputs";
import { getInstitutionSearchState } from "@/lib/queries/institutions";
import { getUnmonitoredLinkedOrcid } from "@/lib/queries/targets";
import { createClient } from "@/lib/supabase/server";
import type { Frequency, TargetType } from "@/lib/types";

export const metadata: Metadata = {
  title: "Add a target",
  description:
    "Add a paper, a person, an institution, or a unit within one. Notebook Necromancer then checks the links and re-runs the notebooks on the schedule you choose.",
};

type SearchParamsInput = Record<string, string | string[] | undefined>;
type PageProps = { searchParams: Promise<SearchParamsInput> };

function firstParam(value: string | string[] | undefined): string {
  if (typeof value === "string") return value.trim();
  if (Array.isArray(value) && typeof value[0] === "string") return value[0].trim();
  return "";
}

function buildReturnPath(typeParam: string, queryParam: string): string {
  const params = new URLSearchParams();
  if (typeParam) params.set("type", typeParam);
  if (queryParam) params.set("q", queryParam);
  const qs = params.toString();
  return qs ? `/targets/new?${qs}` : "/targets/new";
}

function NewTargetSkeleton() {
  return (
    <div
      className="mt-4 grid gap-x-14 gap-y-10 lg:grid-cols-[minmax(0,40rem)_minmax(0,21rem)]"
      aria-busy="true"
    >
      <p role="status" className="sr-only">
        Loading add-target form
      </p>
      <div className="grid gap-6">
        <Skeleton className="h-10 w-80" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-10 w-36" />
      </div>
      <Skeleton className="h-72 w-full" />
    </div>
  );
}

async function NewTargetFormSection({ searchParams }: PageProps) {
  const resolvedParams = await searchParams;
  const rawQuery = firstParam(resolvedParams.q) || firstParam(resolvedParams.query);
  const rawType = firstParam(resolvedParams.type);
  const searchJobId = firstParam(resolvedParams.searchJob);
  const childrenJobId = firstParam(resolvedParams.childrenJob);
  const rawParentRor = firstParam(resolvedParams.parentRor);
  const parentName = firstParam(resolvedParams.parentName) || null;
  const searchDailyLimit = firstParam(resolvedParams.dailyLimit) || null;
  const childrenDailyLimit = firstParam(resolvedParams.childrenDailyLimit) || null;

  const rawLinkFrequency = firstParam(resolvedParams.linkFrequency);
  const rawCodeFrequency = firstParam(resolvedParams.codeFrequency);
  const linkFrequency: Frequency = isFrequency(rawLinkFrequency) ? rawLinkFrequency : "weekly";
  const codeFrequency: Frequency = isFrequency(rawCodeFrequency) ? rawCodeFrequency : "monthly";

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();

  if (!user) {
    const nextPath = buildReturnPath(rawType, rawQuery);
    redirect(`/sign-in?next=${encodeURIComponent(nextPath)}`);
  }

  let initialType: TargetType = "paper";
  if (isTargetType(rawType)) {
    initialType = rawType;
  } else if (rawQuery !== "") {
    const detected = detectFormat(rawQuery);
    initialType = tabFor(detected.kind) ?? "paper";
  }

  const [unmonitoredOrcid, searchState, childrenState] = await Promise.all([
    getUnmonitoredLinkedOrcid(supabase, user.id),
    searchJobId ? getInstitutionSearchState(supabase, searchJobId) : Promise.resolve(null),
    childrenJobId ? getInstitutionSearchState(supabase, childrenJobId) : Promise.resolve(null),
  ]);

  const alreadyPrefillingOrcid =
    unmonitoredOrcid !== null &&
    initialType === "person" &&
    rawQuery.toUpperCase() === unmonitoredOrcid.toUpperCase();

  const parentClassified = rawParentRor ? classify(rawParentRor) : null;
  const parentRor = parentClassified?.kind === "ror" ? parentClassified.value : null;

  const candidateMode: "institution" | "sub_unit" =
    initialType === "sub_unit" || childrenState !== null ? "sub_unit" : "institution";

  return (
    <>
      {unmonitoredOrcid && !alreadyPrefillingOrcid ? (
        <Alert role="status" className="mt-6 max-w-[60rem]">
          <AlertTitle>Monitor your linked ORCID iD</AlertTitle>
          <AlertDescription className="flex flex-wrap items-center justify-between gap-3">
            <span>
              Your account is linked to ORCID iD{" "}
              <code className="font-mono text-ink">{unmonitoredOrcid}</code>, which is not in your
              targets yet.
            </span>
            <Button asChild variant="outline" size="sm">
              <Link href={`/targets/new?type=person&q=${encodeURIComponent(unmonitoredOrcid)}`}>
                Prefill Person target
              </Link>
            </Button>
          </AlertDescription>
        </Alert>
      ) : null}

      <AddTargetTabs
        key={`${initialType}:${rawQuery}:${linkFrequency}:${codeFrequency}`}
        action={addTarget}
        initialType={initialType}
        initialQuery={rawQuery}
        initialLinkFrequency={linkFrequency}
        initialCodeFrequency={codeFrequency}
        className="mt-4"
      />

      {searchState || childrenState ? (
        <InstitutionSearchPanel
          mode={candidateMode}
          originalQuery={rawQuery}
          linkFrequency={linkFrequency}
          codeFrequency={codeFrequency}
          searchState={searchState}
          searchDailyLimit={searchDailyLimit}
          childrenState={childrenState}
          childrenDailyLimit={childrenDailyLimit}
          parentRor={parentRor}
          parentName={parentName}
        />
      ) : null}
    </>
  );
}

/**
 * The submission form, framed as the intake of a new specimen into the register. Server
 * Component: it holds the page text and hands the Server Action to the client form. The panel
 * never calls the resolver, so the form shows nothing the engine has not written.
 */
export default function NewTargetPage({ searchParams }: PageProps) {
  return (
    <div className="wrap pt-5 pb-12 lg:pt-6">
      <div className="flex flex-wrap items-baseline justify-between gap-4">
        <h1 className="text-2xl">Add a target</h1>
        <Link href="/targets" className="link text-sm">
          View your targets
        </Link>
      </div>
      <p className="mt-2 max-w-[var(--measure)] text-sm text-ink-soft">
        A target is a paper, a person, an institution, or a unit within one. After you add it, the
        engine checks the links and re-runs the notebooks underneath, and reports what it found.
      </p>

      <Suspense fallback={<NewTargetSkeleton />}>
        <NewTargetFormSection searchParams={searchParams} />
      </Suspense>

      <section aria-labelledby="after-title" className="mt-14 border-t border-rule pt-8">
        <h2 id="after-title" className="text-lg">
          After you add a target
        </h2>
        <ol className="mt-4 grid max-w-[60rem] gap-x-10 gap-y-5 md:grid-cols-3">
          <li className="border-t border-rule-strong pt-3">
            <p className="font-medium">The engine resolves the identifier</p>
            <p className="text-[0.9375rem] text-ink-soft">
              The slip above stays empty until it has. Then the publication date and the DOI
              suffix give the accession number.
            </p>
          </li>
          <li className="border-t border-rule-strong pt-3">
            <p className="font-medium">The link check and the code check run</p>
            <p className="text-[0.9375rem] text-ink-soft">
              Each on the frequency you chose. The code check re-runs the notebook in a sandbox
              with no network.
            </p>
          </li>
          <li className="border-t border-rule-strong pt-3">
            <p className="font-medium">A report follows each check</p>
            <p className="text-[0.9375rem] text-ink-soft">
              It lists what was tried and what worked. Your channel gets a short note. The
              decision about any fix stays with the author.
            </p>
          </li>
        </ol>
        <p className="mt-6 max-w-[60ch] text-sm text-ink-soft">
          Format detection on this page reads only the shape of what you type. It looks nothing
          up.
        </p>
      </section>
    </div>
  );
}
