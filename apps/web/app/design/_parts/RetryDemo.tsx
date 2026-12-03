"use client";

import { useState } from "react";
import { ErrorState } from "@/components/common/ErrorState";

/**
 * The error state with its retry button, as `app/error.tsx` shows it. It is a client component
 * only because the retry button takes an event handler; pressing it here just says so.
 */
export function RetryDemo() {
  const [tries, setTries] = useState(0);
  return (
    <ErrorState
      level={2}
      title="This page could not be loaded"
      onRetry={() => setTries((n) => n + 1)}
      homeHref="/explore"
      className="px-0 py-6 sm:py-6"
    >
      <p>
        The board could not be read just now. Nothing you added was lost.
        {tries > 0 ? ` Try again was pressed ${tries} ${tries === 1 ? "time" : "times"}.` : ""}
      </p>
    </ErrorState>
  );
}
