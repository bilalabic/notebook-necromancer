import type { TagField, TargetType } from "@/lib/types";
import { AccessionTag } from "@/components/common/AccessionTag";

/**
 * The intake slip: the specimen tag a new target will get, with every field still empty. It
 * belongs to the accession register framing of the add-target form. The accession number comes
 * from the publication date and the DOI suffix, which only the resolver knows, so until the
 * engine resolves the identifier the number reads "assigned once the engine resolves the
 * identifier". The panel never calls the
 * resolver: the only value shown here is what the user typed, marked as entered.
 */

export const PENDING_ACCESSION = "Assigned once the engine resolves the identifier";
const PENDING_PER_PAPER = "Each paper gets its own once the engine resolves it";
const EMPTY = "Empty until resolved";

export function intakeFields(type: TargetType, entered: string): TagField[] {
  const typed = entered.trim();
  const enteredField: TagField = {
    term: "Entered",
    value: typed === "" ? "Nothing yet" : typed,
    mono: typed !== "",
  };
  if (type === "paper") {
    return [
      enteredField,
      { term: "Published", value: EMPTY },
      { term: "Venue", value: EMPTY },
      { term: "Repository", value: EMPTY },
      { term: "Notebook", value: EMPTY },
      { term: "Condition", value: "Not checked yet." },
    ];
  }
  return [
    enteredField,
    { term: "Papers", value: EMPTY },
    { term: "Condition", value: "Not checked yet." },
  ];
}

export function IntakeSlip({
  type,
  entered,
  as = "h2",
  className,
}: {
  type: TargetType;
  entered: string;
  as?: "h2" | "h3";
  className?: string;
}) {
  return (
    <AccessionTag
      accession={type === "paper" ? PENDING_ACCESSION : PENDING_PER_PAPER}
      accessionPending
      label="Not checked yet"
      fields={intakeFields(type, entered)}
      as={as}
      className={className}
    />
  );
}
