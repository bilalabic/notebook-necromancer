"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { CheckIcon, CopyIcon } from "lucide-react";
import { Button } from "@/components/ui/button";

/**
 * Copies `text` to the clipboard. It renders only where the clipboard API exists, so it never
 * shows a button that cannot work. The label changes to the copied label for 1.6 seconds, and a
 * polite live region says so for screen readers.
 */

const subscribe = (): (() => void) => () => {};
const clipboardAvailable = (): boolean =>
  typeof navigator !== "undefined" && Boolean(navigator.clipboard);

export interface CopyButtonProps {
  text: string;
  label: string;
  copiedLabel?: string;
  variant?: "default" | "outline" | "secondary" | "ghost" | "link";
  size?: "default" | "xs" | "sm" | "lg";
  className?: string;
}

export function CopyButton({
  text,
  label,
  copiedLabel = "Copied",
  variant = "outline",
  size = "sm",
  className,
}: CopyButtonProps) {
  const supported = useSyncExternalStore(subscribe, clipboardAvailable, () => false);
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  if (!supported) return null;

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setState("idle"), 1600);
  }

  return (
    <span className="inline-flex">
      <Button type="button" variant={variant} size={size} className={className} onClick={copy}>
        {state === "copied" ? <CheckIcon aria-hidden="true" /> : <CopyIcon aria-hidden="true" />}
        {state === "copied" ? copiedLabel : state === "failed" ? "Copy failed" : label}
      </Button>
      <span role="status" className="sr-only">
        {state === "copied" ? copiedLabel : state === "failed" ? "Copy failed" : ""}
      </span>
    </span>
  );
}
