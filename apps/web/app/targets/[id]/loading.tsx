import { Skeleton } from "@/components/ui/skeleton";

/** Skeleton for a person or institution page: name, monitoring panel and paper rows. */
export default function Loading() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <p role="status" className="sr-only">
        Loading this page
      </p>
      <div className="grid gap-x-12 gap-y-5 lg:grid-cols-[minmax(0,1fr)_var(--side)]">
        <div className="grid content-start gap-3">
          <Skeleton className="h-4 w-20" />
          <Skeleton className="h-9 w-72 max-w-full" />
          <Skeleton className="h-5 w-64 max-w-full" />
          <Skeleton className="h-5 w-40" />
        </div>
        <Skeleton className="h-40 w-full" />
      </div>
      <div className="mt-12 grid gap-4">
        <Skeleton className="h-7 w-24" />
        <Skeleton className="h-16 w-full max-w-[22rem]" />
        <div className="flex flex-wrap gap-2">
          <Skeleton className="h-10 w-28" />
          <Skeleton className="h-10 w-32" />
          <Skeleton className="h-10 w-52" />
        </div>
      </div>
      <div className="mt-8 grid gap-0">
        {Array.from({ length: 3 }, (_, i) => (
          <div key={i} className="border-b border-rule py-5">
            <Skeleton className="h-5 w-full max-w-[34rem]" />
            <Skeleton className="mt-3 h-4 w-72 max-w-full" />
          </div>
        ))}
      </div>
    </div>
  );
}
