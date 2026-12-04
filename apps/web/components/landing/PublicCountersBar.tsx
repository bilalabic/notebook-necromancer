"use client";

import { useEffect, useState } from "react";

import { LiveCounter } from "@/components/landing/LiveCounter";
import { subscribeLive } from "@/lib/live";
import {
  fetchPublicCountersWithClient,
  type PublicCounters,
} from "@/lib/queries/public-board";
import { createClient } from "@/lib/supabase/browser";
import { cn } from "@/lib/utils";

export interface PublicCountersBarProps {
  initial: PublicCounters;
  /** Refresh interval in seconds (`PANEL_LANDING_COUNTER_REFRESH_S`, default 30). */
  refreshIntervalS: number;
  className?: string;
}

/**
 * Three live counters (web-panel R1.6, R1.8, R10.11, R19.7): public papers, notebooks re-run
 * this week, and tested fixes. Uses `lib/live.ts` (Realtime with polling fallback) and delegates
 * rendering and ticker motion to the existing `LiveCounter` component unchanged.
 */
export function PublicCountersBar({
  initial,
  refreshIntervalS,
  className,
}: PublicCountersBarProps) {
  const [liveCounters, setLiveCounters] = useState<PublicCounters | null>(null);
  const counters = liveCounters ?? initial;

  useEffect(() => {
    const intervalMs = Math.max(1, refreshIntervalS) * 1000;
    const handle = subscribeLive<PublicCounters>({
      channelName: "public-board-counters",
      postgresChanges: { schema: "public", table: "run_stages", event: "*" },
      alwaysPoll: true,
      pollIntervalMs: intervalMs,
      fetchLatest: async () => {
        const supabase = createClient();
        return fetchPublicCountersWithClient(supabase);
      },
      onData: (next) => {
        setLiveCounters((prev) => {
          const current = prev ?? initial;
          return current.publicPapers === next.publicPapers &&
            current.notebooksRerunWeek === next.notebooksRerunWeek &&
            current.testedFixes === next.testedFixes
            ? prev
            : next;
        });
      },
    });
    return () => handle.stop();
  }, [initial, refreshIntervalS]);

  return (
    <dl
      data-slot="public-counters"
      className={cn(
        "grid grid-cols-1 gap-x-6 gap-y-4 border-t border-rule pt-4 sm:grid-cols-3 lg:min-w-[30rem] lg:border-t-0 lg:pt-0",
        className,
      )}
    >
      <LiveCounter value={counters.publicPapers} label="Public papers" />
      <LiveCounter value={counters.notebooksRerunWeek} label="Notebooks re-run this week" />
      <LiveCounter value={counters.testedFixes} label="Tested fixes" />
    </dl>
  );
}
