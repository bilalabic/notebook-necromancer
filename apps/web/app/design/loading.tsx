import { Skeleton } from "@/components/ui/skeleton";

/** Showcase skeleton. The page reads `searchParams` (form state, beat replay), so it streams. */
export default function Loading() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <p role="status" className="sr-only">
        Loading the design system
      </p>
      <div className="grid gap-3">
        <Skeleton className="h-9 w-64" />
        <Skeleton className="h-5 w-full max-w-[40rem]" />
      </div>
      <div className="mt-10 grid gap-8">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="grid gap-3 border-t border-rule pt-6">
            <Skeleton className="h-6 w-48" />
            <Skeleton className="h-24 w-full" />
          </div>
        ))}
      </div>
    </div>
  );
}
