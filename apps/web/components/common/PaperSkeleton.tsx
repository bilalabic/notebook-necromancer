import { Skeleton } from "@/components/ui/skeleton";

/**
 * Placeholder with the same blocks as the paper page: title, tag, pulse history, report.
 * Use it as the fallback of a Suspense boundary around the data-dependent parts. It is not a
 * `loading.js` on `/p/[paperId]`: that boundary would start the response with a 200 before an
 * unknown id could return its 404 (see the note in app/p/[paperId]/page.tsx).
 */
export function PaperSkeleton() {
  return (
    <div className="wrap pt-8 pb-4 lg:pt-10" aria-busy="true">
      <p role="status" className="sr-only">
        Loading the paper page
      </p>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-x-12 gap-y-5 lg:grid-cols-[minmax(0,1fr)_var(--side)]">
        <div className="grid content-start gap-3">
          <Skeleton className="h-9 w-full max-w-xl" />
          <Skeleton className="h-9 w-4/5 max-w-lg" />
          <Skeleton className="mt-3 h-5 w-full max-w-md" />
          <Skeleton className="h-5 w-full max-w-md" />
          <Skeleton className="h-5 w-3/4 max-w-md" />
        </div>
        <Skeleton className="h-72 w-full" />
      </div>
      <div className="mt-10">
        <Skeleton className="mb-4 h-7 w-44" />
        <Skeleton className="h-64 w-full" />
      </div>
      <div className="mt-14">
        <Skeleton className="mb-4 h-7 w-44" />
        <div className="grid grid-cols-[minmax(0,1fr)] gap-12 lg:grid-cols-[minmax(0,46rem)_var(--side)] lg:justify-between">
          <div className="grid gap-3">
            <Skeleton className="h-6 w-2/3" />
            <Skeleton className="h-5 w-full" />
            <Skeleton className="h-5 w-full" />
            <Skeleton className="h-32 w-full" />
          </div>
          <Skeleton className="h-80 w-full" />
        </div>
      </div>
    </div>
  );
}
