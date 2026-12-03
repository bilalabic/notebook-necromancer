import { cn } from "@/lib/utils";

/** A plain empty state: what is missing and what happens next. No illustration. */
export function EmptyState({
  title,
  children,
  action,
  as: Heading = "h2",
  className,
}: {
  title: string;
  children?: React.ReactNode;
  action?: React.ReactNode;
  as?: "h2" | "h3";
  className?: string;
}) {
  return (
    <div
      className={cn(
        "rounded-md border border-dashed border-rule-strong px-5 py-8 sm:px-8",
        className,
      )}
    >
      <Heading className="text-lg">{title}</Heading>
      {children ? <div className="mt-2 max-w-[60ch] text-ink-soft">{children}</div> : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}
