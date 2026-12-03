import type { Metadata } from "next";
import { ErrorState } from "@/components/common/ErrorState";

export const metadata: Metadata = { title: "Page not found" };

export default function NotFound() {
  return (
    <ErrorState title="This page is not on the board">
      <p>
        The address may be wrong, or the page may have been removed at an author&rsquo;s request.
        The papers on the board are still there.
      </p>
    </ErrorState>
  );
}
