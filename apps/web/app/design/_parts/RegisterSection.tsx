import { accessionNumber } from "@/lib/format";
import type { PaperRecord } from "@/lib/types";
import { tagFieldsFor } from "@/app/design/_parts/fixtures";
import { Specimen } from "@/app/design/_parts/Section";
import { AccessionTag } from "@/components/common/AccessionTag";
import { IntakeSlip, PENDING_ACCESSION } from "@/components/targets/IntakeSlip";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

/**
 * The accession register framing: a new target is taken in as a specimen. Until the engine
 * resolves the identifier its tag has a pending number and empty slots; once it has, the engine
 * has written the fields and the number is derived from the publication date and the DOI suffix.
 */

const RULES: { rule: string; text: React.ReactNode }[] = [
  {
    rule: "Format",
    text: (
      <>
        <code>YYYY.MMDD-suffix</code>: the publication year, a dot, the month and day, a hyphen,
        then everything after the first slash of the DOI.
      </>
    ),
  },
  {
    rule: "Derived from",
    text: "Two recorded facts about the paper: its publication date and its DOI. There is no counter and no random part, so anyone holding the paper can rebuild the number.",
  },
  {
    rule: "Before the identifier is resolved",
    text: (
      <>
        The slot reads &ldquo;{PENDING_ACCESSION}&rdquo;. The resolver writes the date and the
        DOI; the panel never builds the number from what was typed.
      </>
    ),
  },
  {
    rule: "Stays the same",
    text: "A later check, a new label or a new report never changes the number. A new check adds to the paper's history; it does not make a new number.",
  },
  {
    rule: "What it is not",
    text: "Not a database id, not a check or run number, not a count of papers in the register, not a label and not a score.",
  },
  {
    rule: "Papers and others",
    text: "Only a paper has a number. A person, an institution or a unit within one shows that each paper it lists gets its own once the engine resolves it.",
  },
  {
    rule: "A paper with no DOI",
    text: "Not designed yet. Until it is, the tag would show no number rather than a made-up one.",
  },
];

const FIELDS: { field: string; from: string; before: string }[] = [
  { field: "Entered", from: "What was typed in the form, shown as typed. It is not a resolved value.", before: "Nothing yet" },
  { field: "Published", from: "The publication date the resolver wrote, with where it comes from.", before: "Empty until resolved" },
  { field: "Venue", from: "The journal or archive in the resolver's record.", before: "Empty until resolved" },
  { field: "Repository", from: "The repository address the paper links to.", before: "Empty until resolved" },
  { field: "Notebook", from: "The notebook path the engine checks.", before: "Empty until resolved" },
  { field: "Condition", from: "The level reached plus the date of the latest finished check.", before: "Not checked yet." },
];

export function RegisterSection({ paper }: { paper: PaperRecord | null }) {
  return (
    <>
      <Specimen
        title="Intake and after"
        note="The add-target form shows the left tag. Once the engine has resolved the identifier and checked the paper, the paper page shows the right one. The title never appears on either until a job has written it."
      >
        <div className="grid items-start gap-8 md:grid-cols-2 lg:grid-cols-[22rem_22rem]">
          <IntakeSlip type="paper" entered="10.5555/synthetic-6" as="h3" />
          {paper ? (
            <AccessionTag
              accession={accessionNumber(paper.publishedOn, paper.doi)}
              label={paper.label}
              fields={[
                { term: "Entered", value: paper.doi, mono: true },
                ...tagFieldsFor(paper),
              ]}
              as="h3"
            />
          ) : null}
        </div>
      </Specimen>

      <Specimen title="Intake for a person" note="A person has no number of its own; the papers it lists do.">
        <div className="max-w-[22rem]">
          <IntakeSlip type="person" entered="0000-0002-1825-0097" as="h3" />
        </div>
      </Specimen>

      {paper ? (
        <Specimen title="Worked example" note="The real paper behind the filled tag above.">
          <dl className="grid max-w-[46rem] gap-y-2">
            <div className="grid grid-cols-[9rem_minmax(0,1fr)] gap-x-3">
              <dt className="text-sm text-ink-soft">Publication date</dt>
              <dd className="m-0">
                <code>{paper.publishedOn}</code>
              </dd>
            </div>
            <div className="grid grid-cols-[9rem_minmax(0,1fr)] gap-x-3">
              <dt className="text-sm text-ink-soft">DOI</dt>
              <dd className="m-0 wrap-anywhere">
                <code>{paper.doi}</code>
              </dd>
            </div>
            <div className="grid grid-cols-[9rem_minmax(0,1fr)] gap-x-3">
              <dt className="text-sm text-ink-soft">Accession number</dt>
              <dd className="m-0 wrap-anywhere">
                <code>{accessionNumber(paper.publishedOn, paper.doi)}</code>
              </dd>
            </div>
          </dl>
        </Specimen>
      ) : null}

      <Table>
        <TableCaption>Accession number rules.</TableCaption>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Rule</TableHead>
            <TableHead scope="col">Statement</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {RULES.map((r) => (
            <TableRow key={r.rule}>
              <TableHead scope="row" className="h-auto py-3 align-top font-medium whitespace-nowrap text-ink">
                {r.rule}
              </TableHead>
              <TableCell className="py-3 align-top whitespace-normal">{r.text}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>

      <Table>
        <TableCaption>Specimen fields: where each is filled from.</TableCaption>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Field</TableHead>
            <TableHead scope="col">Filled from</TableHead>
            <TableHead scope="col">At intake</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {FIELDS.map((f) => (
            <TableRow key={f.field}>
              <TableHead scope="row" className="h-auto py-3 align-top font-medium whitespace-nowrap text-ink">
                {f.field}
              </TableHead>
              <TableCell className="py-3 align-top whitespace-normal">{f.from}</TableCell>
              <TableCell className="py-3 align-top whitespace-normal">{f.before}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </>
  );
}
