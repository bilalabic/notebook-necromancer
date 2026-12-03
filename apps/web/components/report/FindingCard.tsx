import { TriangleAlertIcon } from "lucide-react";
import type { Finding } from "@/lib/types";
import { cn } from "@/lib/utils";
import { CopyButton } from "@/components/common/CopyButton";
import { DiffView, diffToText } from "@/components/report/DiffView";
import { LabelGlyph } from "@/components/status/StatusBadge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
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
 * One finding of a report: what broke, what the engine read, the tested fix. It is an article
 * with a heading, not a card. A scientific finding is never repaired; it is flagged for the
 * author. A fix is shown as working only when the report says it ran in the sandbox.
 */
export function FindingCard({ finding, className }: { finding: Finding; className?: string }) {
  const titleId = `finding-${finding.id}`;
  const fix = finding.fix;
  return (
    <article aria-labelledby={titleId} className={cn("max-w-[var(--measure)] min-w-0", className)}>
      <h3 id={titleId} className="text-lg">
        {finding.title}
      </h3>
      <p className="mt-2 flex flex-wrap items-center gap-2 text-sm text-ink-soft">
        <Badge variant="secondary">{finding.kind === "plumbing" ? "Plumbing" : "Scientific"}</Badge>
        <span>{finding.classNote}</span>
      </p>

      {finding.needsAuthorAttention ? (
        <Alert className="mt-4">
          <TriangleAlertIcon aria-hidden="true" />
          <AlertTitle>Needs the author&rsquo;s attention</AlertTitle>
          <AlertDescription>
            This touches the science. Necromancer does not change formulas, parameters or data
            rules, so it tried no fix here.
          </AlertDescription>
        </Alert>
      ) : null}

      <h4 className="mt-6 text-base">What broke</h4>
      {finding.whatBroke.map((p) => (
        <p key={p} className="mt-2">
          {p}
        </p>
      ))}

      {finding.evidence ? (
        <>
          <h4 className="mt-6 text-base">What the engine read</h4>
          <Table className="mt-1">
            <TableCaption>{finding.evidence.caption}</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{finding.evidence.head[0]}</TableHead>
                <TableHead scope="col">{finding.evidence.head[1]}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {finding.evidence.rows.map((r) => (
                <TableRow key={r.key}>
                  <TableHead scope="row" className="h-auto py-2.5 align-top font-normal whitespace-nowrap text-ink">
                    <code>{r.key}</code>
                  </TableHead>
                  <TableCell className="py-2.5 whitespace-normal">{r.value}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </>
      ) : null}

      {fix ? (
        <>
          <h4 className="mt-6 text-base">Tested fix</h4>
          <p className="mt-2">{fix.description}</p>
          <DiffView lines={fix.diff} target={fix.target} />
          <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2">
            <p
              className={cn(
                "inline-flex items-center gap-2.5 font-medium",
                fix.status === "tried_works" ? "text-verdigris" : "text-ink",
              )}
            >
              {fix.status === "tried_works" ? <LabelGlyph glyph="fix" size="md" /> : null}
              {fix.statusText}
            </p>
            <CopyButton text={diffToText(fix.diff)} label="Copy diff" className="sm:ml-auto" />
          </div>
          <p className="mt-3 text-sm text-ink-soft">{fix.footnote}</p>
        </>
      ) : null}
    </article>
  );
}
