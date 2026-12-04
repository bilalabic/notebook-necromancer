import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { RunTimelineLive, type StageLogTailEntry } from "@/app/runs/[runId]/RunTimelineLive";
import { serverEnv } from "@/lib/env";
import { fetchRunDataWithClient, stageLogCacheKey } from "@/lib/queries/run";
import { fetchStageLogTail, isUuid } from "@/lib/signed-urls";
import { createClient } from "@/lib/supabase/server";

// Dynamic RLS-checked route: block until the run read resolves so unknown or unauthorized ids
// return a real HTTP 404 rather than a streamed 200 shell (DESIGN.md section 13).
export const instant = false;

export const metadata: Metadata = {
  title: "Run timeline",
  description:
    "Live stage progress, duration, cost and signed stage logs for a Notebook Necromancer run.",
};

type PageProps = {
  params: Promise<{ runId: string }>;
};

/** Run timeline page (web-panel R13, R13.8, R19). */
export default async function RunTimelinePage({ params }: PageProps) {
  const { runId } = await params;
  if (!isUuid(runId)) notFound();

  const supabase = await createClient();
  const snapshot = await fetchRunDataWithClient(supabase, runId);
  if (!snapshot) notFound();

  const env = serverEnv();
  const initialTails: Record<string, StageLogTailEntry> = {};

  // Pre-fetch tails server-side through `signLogUrl` (RLS check + strict key-prefix validation).
  // Include any stage with a non-null `logKey` so invalid keys are checked and logged server-side.
  const stagesToFetch = snapshot.stages.filter(
    (stage) => stage.recordId !== null && stage.logKey !== null,
  );
  const fetched = await Promise.all(
    stagesToFetch.map(async (stage) => {
      const cacheKey = stageLogCacheKey(stage);
      if (!cacheKey || !stage.recordId) return null;
      const result = await fetchStageLogTail(snapshot.run.id, stage.recordId, {
        client: supabase,
        maxLines: env.timelineLogLines,
      });
      if (result.status === "not_found") return null;
      return [
        cacheKey,
        {
          status: result.status,
          tail: result.tail,
          totalLines: result.totalLines,
          truncated: result.truncated,
        } satisfies StageLogTailEntry,
      ] as const;
    }),
  );

  for (const item of fetched) {
    if (item) {
      initialTails[item[0]] = item[1];
    }
  }

  return (
    <RunTimelineLive
      initial={snapshot}
      initialTails={initialTails}
      pollIntervalMs={env.timelineRefreshS * 1000}
      maxLogLines={env.timelineLogLines}
    />
  );
}
