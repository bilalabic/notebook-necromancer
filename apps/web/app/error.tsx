"use client";

import { useEffect } from "react";
import { ErrorState } from "@/components/common/ErrorState";

/** Route error boundary. `retry` re-renders the segment (Next.js 16 error.js contract). */
export default function Error({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <ErrorState title="This page could not be shown" onRetry={retry}>
      <p>
        Something went wrong on our side while building the page. Nothing about the papers has
        changed. Try again, or go back to the board.
      </p>
    </ErrorState>
  );
}
