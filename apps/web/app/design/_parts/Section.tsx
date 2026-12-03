import { cn } from "@/lib/utils";

/** One titled block of the design page. The title is the section's h2. */
export function Section({
  id,
  title,
  intro,
  children,
}: {
  id: string;
  title: string;
  intro?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-6 border-t border-rule pt-8">
      <h2 id={`${id}-title`} className="text-xl">
        {title}
      </h2>
      {intro ? <div className="mt-2 max-w-[var(--measure)] text-ink-soft">{intro}</div> : null}
      <div className="mt-6 grid gap-10">{children}</div>
    </section>
  );
}

/** A labelled example inside a section: a short caption, then the thing itself. */
export function Specimen({
  title,
  note,
  children,
  className,
}: {
  title: string;
  note?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div role="group" aria-label={title} className={cn("min-w-0", className)}>
      <p className="font-medium text-ink">{title}</p>
      {note ? <p className="mt-1 max-w-[var(--measure)] text-sm text-ink-soft">{note}</p> : null}
      <div className="mt-3">{children}</div>
    </div>
  );
}
