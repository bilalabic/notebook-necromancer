"use client";

import { useParams, useRouter } from "next/navigation";
import { useState, useTransition } from "react";

import {
  checkRemovalEligibility,
  requestRemovalAction,
  type RemovalActionResult,
} from "@/app/p/[paperId]/actions";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * "Request removal": one click opens a short confirmation. No reason is asked.
 * A signed-in author whose verified ORCID matches the paper's authorships can confirm in one
 * click (`accepted_author`); any other requester gives a contact e-mail (`pending`), subject to
 * the daily IP rate limit (web-panel R10.3-R10.5, R10.9). Outside `/p/[paperId]` (for example on
 * `/design`), the dialog keeps a local sample preview.
 */
export function RemovalRequest({
  headingId = "removal-title",
  paperId,
}: {
  headingId?: string;
  /** Optional explicit paper UUID; defaults to the active `/p/[paperId]` route parameter. */
  paperId?: string;
}) {
  const params = useParams<{ paperId?: string | string[] }>();
  const router = useRouter();
  const routePaperId = typeof params?.paperId === "string" ? params.paperId : undefined;
  const activePaperId = paperId ?? routePaperId;
  const isLivePaper = Boolean(activePaperId && UUID_PATTERN.test(activePaperId));

  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [isVerifiedAuthor, setIsVerifiedAuthor] = useState(false);
  const [result, setResult] = useState<RemovalActionResult | null>(null);
  const [sampleSent, setSampleSent] = useState(false);
  const [isPending, startTransition] = useTransition();

  const completed =
    sampleSent || result?.status === "accepted_author" || result?.status === "pending";

  function handleOpenChange(next: boolean) {
    setOpen(next);
    if (next) {
      if (isLivePaper && activePaperId) {
        void checkRemovalEligibility(activePaperId).then((eligibility) => {
          setIsVerifiedAuthor(eligibility.isVerifiedAuthor);
        });
      }
      return;
    }

    const removedNow = result?.status === "accepted_author";
    setSampleSent(false);
    setResult(null);
    setInvalid(false);
    setIsVerifiedAuthor(false);
    if (removedNow) {
      router.refresh();
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();

    if (!isLivePaper || !activePaperId) {
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
        setInvalid(true);
        return;
      }
      setInvalid(false);
      setSampleSent(true);
      return;
    }

    setInvalid(false);
    setResult(null);
    const targetPaperId = activePaperId;
    startTransition(async () => {
      const response = await requestRemovalAction(targetPaperId, email);
      if (response.status === "invalid_email") {
        setInvalid(true);
        setResult(response);
        return;
      }
      setInvalid(false);
      setResult(response);
    });
  }

  const descriptionText = sampleSent
    ? "Request noted in this sample. Nothing was sent: no engine or database is connected yet."
    : result?.status === "accepted_author" || result?.status === "pending"
      ? result.message
      : isVerifiedAuthor
        ? "Your verified ORCID matches an author of this paper. Confirming will remove this page from the public board right away."
        : "Give an e-mail address so we can answer. The page stays up until the request is decided.";

  const errorMessage =
    result &&
    (result.status === "rate_limited" ||
      result.status === "not_found" ||
      result.status === "error")
      ? result.message
      : null;

  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="text-lg">
        Are you an author?
      </h3>
      <p className="mt-2 text-[0.9375rem] text-ink-soft">
        Ask to have this page removed. One click, no reason needed.
      </p>
      <Dialog open={open} onOpenChange={handleOpenChange}>
        <DialogTrigger asChild>
          <Button type="button" variant="outline" className="mt-3">
            Request removal
          </Button>
        </DialogTrigger>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Request removal of this page</DialogTitle>
            <DialogDescription>{descriptionText}</DialogDescription>
          </DialogHeader>
          {completed ? null : (
            <form onSubmit={submit} noValidate className="grid gap-2" id="removal-form">
              {isVerifiedAuthor ? null : (
                <>
                  <Label htmlFor="removal-email">E-mail address</Label>
                  <Input
                    id="removal-email"
                    type="email"
                    autoComplete="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    disabled={isPending}
                    aria-invalid={invalid}
                    aria-describedby={invalid ? "removal-email-error" : undefined}
                  />
                  {invalid ? (
                    <p id="removal-email-error" className="text-sm text-rose">
                      Enter an address like name@example.org.
                    </p>
                  ) : null}
                </>
              )}
              {errorMessage ? (
                <p role="alert" className="text-sm text-rose">
                  {errorMessage}
                </p>
              ) : null}
            </form>
          )}
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline" disabled={isPending}>
                {completed ? "Close" : "Cancel"}
              </Button>
            </DialogClose>
            {completed ? null : (
              <Button type="submit" form="removal-form" disabled={isPending}>
                {isPending
                  ? "Sending..."
                  : isVerifiedAuthor
                    ? "Confirm removal"
                    : "Send request"}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
