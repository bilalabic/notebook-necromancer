"use client";

import { useState } from "react";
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

/**
 * "Request removal": one click opens a short confirmation. No reason is asked. Without a signed-in
 * author a contact e-mail is needed, so the operator can answer. This stub records nothing; the
 * later web-panel step calls the `request_removal` Server Action.
 */
export function RemovalRequest({
  headingId = "removal-title",
}: {
  headingId?: string;
}) {
  const [open, setOpen] = useState(false);
  const [sent, setSent] = useState(false);
  const [email, setEmail] = useState("");
  const [invalid, setInvalid] = useState(false);

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setSent(true);
  }

  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="text-lg">
        Are you an author?
      </h3>
      <p className="mt-2 text-[0.9375rem] text-ink-soft">
        Ask to have this page removed. One click, no reason needed.
      </p>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) {
            setSent(false);
            setInvalid(false);
          }
        }}
      >
        <DialogTrigger asChild>
          <Button type="button" variant="outline" className="mt-3">
            Request removal
          </Button>
        </DialogTrigger>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Request removal of this page</DialogTitle>
            <DialogDescription>
              {sent
                ? "Request noted in this sample. Nothing was sent: no engine or database is connected yet."
                : "Give an e-mail address so we can answer. The page stays up until the request is decided."}
            </DialogDescription>
          </DialogHeader>
          {sent ? null : (
            <form onSubmit={submit} noValidate className="grid gap-2" id="removal-form">
              <Label htmlFor="removal-email">E-mail address</Label>
              <Input
                id="removal-email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                aria-invalid={invalid}
                aria-describedby={invalid ? "removal-email-error" : undefined}
              />
              {invalid ? (
                <p id="removal-email-error" className="text-sm text-rose">
                  Enter an address like name@example.org.
                </p>
              ) : null}
            </form>
          )}
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline">
                {sent ? "Close" : "Cancel"}
              </Button>
            </DialogClose>
            {sent ? null : (
              <Button type="submit" form="removal-form">
                Send request
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
