"use client";

import { useId, useState, type FormEvent } from "react";
import { CircleAlertIcon } from "lucide-react";
import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { classify, type ClassifiedInput } from "@/lib/inputs";
import {
  findMatchingPublicPaper,
  fetchPublicPaperRefsWithClient,
  type PublicPaperRef,
} from "@/lib/queries/public-board";
import { createClient } from "@/lib/supabase/browser";
import { cn } from "@/lib/utils";

export interface LinkBoxProps {
  /** Public paper identifiers from the initial server render for fast matching. */
  initialPapers?: readonly PublicPaperRef[];
  className?: string;
}

const ACCEPTED_FORMATS_MESSAGE =
  "Enter a DOI, an arXiv ID, an ORCID iD or a notebook URL (GitHub, Colab or Kaggle).";

const INVALID_ORCID_MESSAGE =
  "That ORCID iD check digit does not match. Enter a DOI, an arXiv ID, a valid ORCID iD or a notebook URL (GitHub, Colab or Kaggle).";

function isLandingAccepted(
  result: ReturnType<typeof classify>,
): result is Extract<ClassifiedInput, { kind: "doi" | "arxiv" | "orcid" | "notebook" }> {
  return (
    result.kind === "doi" ||
    result.kind === "arxiv" ||
    result.kind === "orcid" ||
    result.kind === "notebook"
  );
}

function canonicalValue(
  classified: Extract<ClassifiedInput, { kind: "doi" | "arxiv" | "orcid" | "notebook" }>,
): string {
  return classified.kind === "notebook" ? classified.url : classified.value;
}

/**
 * Landing page link box (web-panel R1.1-R1.5): classifies a DOI, arXiv ID, ORCID iD or notebook
 * URL, opens a matching public paper directly, or sends other valid inputs through sign-in to the
 * prefilled add-target form.
 */
export function LinkBox({ initialPapers = [], className }: LinkBoxProps) {
  const router = useRouter();
  const id = useId();
  const inputId = `${id}-input`;
  const errorId = `${id}-error`;
  const hintId = `${id}-hint`;

  const [value, setValue] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const classified = classify(value);
    if (!isLandingAccepted(classified)) {
      setProblem(
        classified.kind === "invalid" && classified.reason === "invalid_orcid"
          ? INVALID_ORCID_MESSAGE
          : ACCEPTED_FORMATS_MESSAGE,
      );
      return;
    }

    setProblem(null);
    setSubmitting(true);

    try {
      let matchedPaperId = findMatchingPublicPaper(initialPapers, classified);

      let hasSession = false;
      try {
        const supabase = createClient();
        if (!matchedPaperId && classified.kind !== "orcid") {
          const liveRefs = await fetchPublicPaperRefsWithClient(supabase);
          matchedPaperId = findMatchingPublicPaper(liveRefs, classified);
        }
        if (!matchedPaperId) {
          const { data } = await supabase.auth.getSession();
          hasSession = Boolean(data.session);
        }
      } catch {
        // Offline or unconfigured Supabase falls back to the initial server paper list.
      }

      if (matchedPaperId) {
        router.push(`/p/${matchedPaperId}`);
        return;
      }

      const prefill = `/targets/new?q=${encodeURIComponent(canonicalValue(classified))}`;
      if (hasSession) {
        router.push(prefill);
      } else {
        router.push(`/sign-in?next=${encodeURIComponent(prefill)}`);
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form
      noValidate
      onSubmit={(event) => void handleSubmit(event)}
      className={cn("grid max-w-[44rem] gap-2", className)}
    >
      <Label htmlFor={inputId}>Paste a paper, notebook or ORCID</Label>
      <div className="grid gap-2.5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start">
        <div className="grid min-w-0 gap-1.5">
          <Input
            id={inputId}
            name="input"
            type="text"
            value={value}
            onChange={(event) => {
              setValue(event.target.value);
              if (problem) setProblem(null);
            }}
            placeholder="10.1038/..., 2401.00001, 0000-0002-1825-0097 or notebook URL"
            autoComplete="off"
            aria-invalid={problem ? true : undefined}
            aria-describedby={problem ? `${errorId} ${hintId}` : hintId}
            disabled={submitting}
          />
          {problem ? (
            <p id={errorId} role="alert" className="flex items-start gap-2 text-sm text-rose">
              <CircleAlertIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
              <span>{problem}</span>
            </p>
          ) : null}
          <p id={hintId} className="text-xs text-ink-soft">
            Accepts a DOI, an arXiv ID, an ORCID iD or a GitHub, Colab or Kaggle notebook URL.
          </p>
        </div>

        <Button type="submit" size="default" disabled={submitting} className="w-full sm:w-auto">
          {submitting ? "Checking..." : "Check paper"}
        </Button>
      </div>
    </form>
  );
}
