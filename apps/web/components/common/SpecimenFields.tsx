import { cn } from "@/lib/utils";

/**
 * Specimen fields on the page: a term and its value on one row, in two aligned columns, with
 * spacing between rows instead of rules. Values may be text or links; set `mono` for
 * identifiers, paths and DOIs (use `BreakableText` inside the value so they break at `/`, `-`,
 * `.` and `_`). The tag has its own version of this list in `AccessionTag`.
 *
 * Terms are shared across the product (`SPECIMEN_TERMS` in lib/labels.ts): Published is the
 * publication date; Condition is the level reached plus the latest finished check
 * (`conditionText`). Never "Collected".
 *
 * Props
 * - fields: { label: string; value: React.ReactNode; mono?: boolean }[]
 * - labelWidth: width of the term column, default "6.25rem"
 * - className: classes for the `dl`
 */
export interface SpecimenField {
  label: string;
  value: React.ReactNode;
  mono?: boolean;
}

export function SpecimenFields({
  fields,
  labelWidth = "6.25rem",
  className,
}: {
  fields: SpecimenField[];
  labelWidth?: string;
  className?: string;
}) {
  return (
    <dl className={cn("grid gap-y-2", className)}>
      {fields.map((f) => (
        <div
          key={f.label}
          className="grid gap-x-3"
          style={{ gridTemplateColumns: `${labelWidth} minmax(0, 1fr)` }}
        >
          <dt className="pt-0.5 text-sm text-ink-soft">{f.label}</dt>
          <dd className={cn("m-0 min-w-0 break-words", f.mono && "font-mono text-[0.875rem]")}>
            {f.value}
          </dd>
        </div>
      ))}
    </dl>
  );
}
