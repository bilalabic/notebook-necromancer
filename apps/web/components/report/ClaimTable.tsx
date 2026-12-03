import {
  CheckIcon,
  CircleDashedIcon,
  CircleQuestionMarkIcon,
  MinusIcon,
  XIcon,
} from "lucide-react";
import type { ClaimRow, ClaimVerdict } from "@/lib/types";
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
 * Claims with their verdicts. Verdicts are lowercase words with an icon; the word carries the
 * meaning. Qualitative claims carry "LLM assessment, low confidence" and a human makes the final
 * call. With no claims the table is replaced by the note the report gives (for example: claims
 * are compared at level 2).
 */

const verdictIcon: Record<ClaimVerdict, React.ReactNode> = {
  replicated: <CheckIcon aria-hidden="true" className="size-4" />,
  partial: <CircleDashedIcon aria-hidden="true" className="size-4" />,
  "not replicated": <XIcon aria-hidden="true" className="size-4" />,
  "could not be checked": <CircleQuestionMarkIcon aria-hidden="true" className="size-4" />,
  "not compared yet": <MinusIcon aria-hidden="true" className="size-4" />,
};

export function ClaimTable({
  claims,
  emptyNote,
}: {
  claims: ClaimRow[];
  /** Said when there are no claims. */
  emptyNote: string;
}) {
  if (claims.length === 0) {
    return (
      <div className="max-w-[var(--measure)]">
        <p>{emptyNote}</p>
        <p className="mt-2 text-sm text-ink-soft">
          When claims are compared, each gets one verdict: replicated, partial, not replicated or
          could not be checked. Qualitative claims carry &ldquo;LLM assessment, low confidence&rdquo;.
        </p>
      </div>
    );
  }
  return (
    <Table>
      <TableCaption>Claims compared in this check, with one verdict each.</TableCaption>
      <TableHeader>
        <TableRow>
          <TableHead scope="col">Claim</TableHead>
          <TableHead scope="col">Verdict</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {claims.map((c) => (
          <TableRow key={c.id}>
            <TableHead scope="row" className="h-auto py-3 align-top font-normal whitespace-normal text-ink">
              {c.text}
              {c.kind === "qualitative" ? (
                <span className="mt-1 block text-sm text-ink-soft">
                  LLM assessment, low confidence. A human makes the final call.
                </span>
              ) : null}
            </TableHead>
            <TableCell className="whitespace-nowrap">
              <span className="inline-flex items-center gap-2">
                {verdictIcon[c.verdict]}
                {c.verdict}
              </span>
              {c.reason ? (
                <span className="mt-1 block text-sm whitespace-normal text-ink-soft">{c.reason}</span>
              ) : null}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
