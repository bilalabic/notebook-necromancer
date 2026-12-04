import { Skeleton } from "@/components/ui/skeleton";

/** Own pulse board skeleton: header, filters and five paper rows. */
export default function Loading() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10" aria-busy="true">
      <p role="status" className="sr-only">
        Loading your pulse board
      </p>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="grid gap-3">
          <Skeleton className="h-9 w-56" />
          <Skeleton className="h-5 w-full max-w-[40rem]" />
          <Skeleton className="h-5 w-full max-w-[34rem]" />
        </div>
        <Skeleton className="h-10 w-28" />
      </div>
      <div className="mt-8 grid gap-4">
        <div className="flex flex-wrap gap-4">
          <Skeleton className="h-16 w-full max-w-[22rem]" />
          <Skeleton className="h-16 w-48" />
        </div>
        <div className="flex flex-wrap gap-2">
          <Skeleton className="h-10 w-28" />
          <Skeleton className="h-10 w-32" />
          <Skeleton className="h-10 w-52" />
          <Skeleton className="h-10 w-48" />
        </div>
      </div>
      <div className="mt-8 grid gap-0">
        {Array.from({ length: 5 }, (_, i) => (
          <div key={i} className="border-b border-rule py-5">
            <Skeleton className="h-5 w-full max-w-[34rem]" />
            <Skeleton className="mt-3 h-4 w-72 max-w-full" />
          </div>
        ))}
      </div>
    </div>
  );
}
