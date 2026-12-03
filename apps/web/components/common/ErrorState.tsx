import Link from "next/link";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/**
 * An error or not-found state in plain words: what happened, what still works, what to do.
 * `level` 1 is for whole-page states (not-found, error) and renders the page's one h1.
 */
export function ErrorState({
  title,
  children,
  onRetry,
  homeHref = "/explore",
  homeLabel = "Back to the board",
  level = 1,
  className,
}: {
  title: string;
  children?: React.ReactNode;
  onRetry?: () => void;
  homeHref?: string | null;
  homeLabel?: string;
  level?: 1 | 2;
  className?: string;
}) {
  const Heading = level === 1 ? "h1" : "h2";
  return (
    <div className={cn("wrap py-16 sm:py-24", className)}>
      <div className="max-w-[60ch]">
        <Heading className="text-2xl">{title}</Heading>
        {children ? <div className="mt-3 text-ink-soft">{children}</div> : null}
        <div className="mt-6 flex flex-wrap items-center gap-3">
          {onRetry ? (
            <Button type="button" onClick={onRetry}>
              Try again
            </Button>
          ) : null}
          {homeHref ? (
            <Button asChild variant={onRetry ? "outline" : "default"}>
              <Link href={homeHref}>{homeLabel}</Link>
            </Button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
