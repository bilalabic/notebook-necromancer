import { Skeleton } from "@/components/ui/skeleton";

/** Board skeleton: header, counters, filters and five rows. */
export default function Loading() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <p role="status" className="sr-only">
        Loading the board
      </p>
      <div className="grid gap-x-12 gap-y-6 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-end">
        <div className="grid gap-3">
          <Skeleton className="h-9 w-56" />
          <Skeleton className="h-5 w-full max-w-[40rem]" />
          <Skeleton className="h-5 w-full max-w-[34rem]" />
        </div>
        <div className="grid grid-cols-3 gap-x-6 lg:min-w-[30rem]">
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
        </div>
      </div>
      <div className="mt-8 grid gap-4">
        <Skeleton className="h-16 w-full max-w-[22rem]" />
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
