import type { Metadata } from "next";
import Link from "next/link";

import { SpecimenFields } from "@/components/common/SpecimenFields";
import { StatusBadge } from "@/components/status/StatusBadge";
import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { BADGE_CRITERIA_PATH, BADGE_ISSUER, DEFAULT_BADGE_TEXT } from "@/lib/badge";
import { LABEL_ORDER, LABELS, LEVELS } from "@/lib/labels";
import type { LabelKey, VerificationLevel } from "@/lib/types";

export const metadata: Metadata = {
  title: "Badge criteria",
  description:
    "Public status labels, verification levels and issuance rules for Notebook Necromancer reproducibility badges.",
};

const LABEL_CRITERIA: Record<LabelKey, string> = {
  reproducible:
    "The paper's notebook ran as published in an isolated sandbox without code repairs.",
  reproducible_fixed:
    "The notebook runs after a plumbing repair that was tried and verified in the sandbox. The authors' repository is never changed.",
  unavailable:
    "Code or data required by the notebook could not be found. Missing data is never fabricated and never receives a reproducible label.",
  not_repairable:
    "The notebook did not run and no automatic plumbing repair succeeded, or the only change needed touches a scientific cell.",
  not_checked:
    "No code-pulse or full-replication check has finished for this paper yet. Shown with no check date.",
};

const LEVEL_ROWS: {
  level: VerificationLevel;
  reportLabel: string;
  description: string;
}[] = [
  {
    level: 0,
    reportLabel: "Ready to run (or missing: ...)",
    description:
      "Packages, data links and file paths are scanned without executing notebook code.",
  },
  {
    level: 1,
    reportLabel: "Code runs",
    description:
      "The notebook executes end to end on a small data sample inside an offline sandbox.",
  },
  {
    level: 2,
    reportLabel: "Replicated on critical cells",
    description:
      "Cells behind the paper's main figures and tables execute on the full data within time and download limits, and outputs are compared against the paper.",
  },
  {
    level: 3,
    reportLabel: "Fully replicated",
    description:
      "The entire notebook executes on request in the night queue with checkpoints, and outputs are compared against the paper.",
  },
];

export default function BadgeCriteriaPage() {
  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <header className="max-w-[var(--measure)]">
        <h1 className="text-2xl font-semibold">Badge criteria</h1>
        <p className="mt-3 text-ink-soft">
          Each badge states the latest public status recorded for a paper alongside the date of the
          check that produced it. Labels come verbatim from stored reports and never judge the
          scientific validity of a paper.
        </p>
      </header>

      <section aria-labelledby="issuer-title" className="mt-10 max-w-[46rem]">
        <h2 id="issuer-title" className="text-xl">
          Issuer and record
        </h2>
        <SpecimenFields
          className="mt-4"
          labelWidth="8.5rem"
          fields={[
            { label: "Issuer", value: BADGE_ISSUER },
            { label: "Badge address", value: "/badge/<paper-id>", mono: true },
            { label: "Criteria page", value: BADGE_CRITERIA_PATH, mono: true },
            { label: "Image format", value: "image/svg+xml", mono: true },
          ]}
        />
      </section>

      <section aria-labelledby="labels-title" className="mt-12">
        <h2 id="labels-title" className="text-xl">
          Public status labels
        </h2>
        <p className="mt-2 max-w-[var(--measure)] text-ink-soft">
          Every badge carries one of five verbatim public labels with its matching shape, so status
          never depends on colour alone.
        </p>
        <div className="mt-4 max-w-[58rem]">
          <Table>
            <TableCaption>
              The five public status labels assigned from stored code-pulse and full-replication
              reports.
            </TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Label</TableHead>
                <TableHead scope="col">Criteria</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {LABEL_ORDER.map((key) => (
                <TableRow key={key}>
                  <TableHead scope="row" className="h-auto py-3 align-top font-normal text-ink">
                    <StatusBadge label={LABELS[key].text} size="sm" />
                  </TableHead>
                  <TableCell className="py-3 whitespace-normal text-ink">
                    {LABEL_CRITERIA[key]}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </section>

      <section aria-labelledby="levels-title" className="mt-12">
        <h2 id="levels-title" className="text-xl">
          Verification levels
        </h2>
        <p className="mt-2 max-w-[var(--measure)] text-ink-soft">
          Reports record the highest verification level completed during a check. Scheduled code
          pulses run at level 1; levels 2 and 3 run on request.
        </p>
        <div className="mt-4 max-w-[58rem]">
          <Table>
            <TableCaption>
              Verification levels and the achieved-level labels recorded in stored reports.
            </TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Level</TableHead>
                <TableHead scope="col">Report label</TableHead>
                <TableHead scope="col">What is checked</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {LEVEL_ROWS.map((row) => (
                <TableRow key={row.level}>
                  <TableHead
                    scope="row"
                    className="h-auto py-3 align-top font-normal whitespace-nowrap text-ink"
                  >
                    Level {row.level}, {LEVELS[row.level]}
                  </TableHead>
                  <TableCell className="py-3 whitespace-nowrap text-ink">
                    {row.reportLabel}
                  </TableCell>
                  <TableCell className="py-3 whitespace-normal text-ink">
                    {row.description}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </section>

      <section aria-labelledby="issuance-title" className="mt-12 max-w-[var(--measure)]">
        <h2 id="issuance-title" className="text-xl">
          Dates, updates and visibility
        </h2>
        <ul className="mt-3 grid list-disc gap-2.5 pl-5 text-ink">
          <li>
            The badge shows the date of the completed check that produced the current label (for
            example, Dec 3, 2026). A public paper with no completed check shows{" "}
            &ldquo;{DEFAULT_BADGE_TEXT}&rdquo; with no date.
          </li>
          <li>
            If a later check does not finish due to an infrastructure problem, the badge keeps its
            previous label and date unchanged.
          </li>
          <li>
            Repairs are restricted to plumbing (dependencies, paths, platform calls, cell order and
            hardware fallbacks), tried in an isolated sandbox and never pushed to an author&rsquo;s
            repository. Scientific cells are never edited.
          </li>
          <li>
            Badges are served for public papers only. Confidential submissions and papers removed
            at an author&rsquo;s or operator&rsquo;s request return HTTP 404.
          </li>
        </ul>
        <p className="mt-6 text-sm text-ink-soft">
          <Link className="link" href="/explore">
            Browse the public board
          </Link>
        </p>
      </section>
    </div>
  );
}
