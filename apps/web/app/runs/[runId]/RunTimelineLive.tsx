"use client";

// Live run timeline view (web-panel design.md, Run timeline and stage logs; R13, R13.8, R19).
// Reuses `Timeline`, `Collapsible`, `EmptyState`, `BreakableText`, `Button` and `lib/live.ts`
// unchanged. Subscribes to `run_stages` via Supabase Realtime with automatic polling fallback.
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown } from "lucide-react";

import { BreakableText } from "@/components/common/BreakableText";
import { EmptyState } from "@/components/common/EmptyState";
import { Timeline } from "@/components/timeline/Timeline";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import { subscribeLive, type LiveMode } from "@/lib/live";
import {
  fetchRunDataWithClient,
  formatCostUsd,
  formatDuration,
  formatRunOutcome,
  formatRunType,
  formatTimestampUtc,
  stageLogCacheKey,
  type RunTimelineSnapshot,
  type RunTimelineStageDetail,
} from "@/lib/queries/run";
import { createClient } from "@/lib/supabase/browser";
import { cn } from "@/lib/utils";

export interface StageLogTailEntry {
  status: "ok" | "deleted" | "unavailable" | "pending";
  tail: string | null;
  totalLines: number;
  truncated: boolean;
}

export interface RunTimelineLiveProps {
  initial: RunTimelineSnapshot;
  /** Pre-fetched server-side log tails keyed by `stageLogCacheKey(stage)`. */
  initialTails: Record<string, StageLogTailEntry>;
  pollIntervalMs: number;
  maxLogLines: number;
}

const STAGE_STATE_WORD: Record<RunTimelineStageDetail["state"], string> = {
  done: "done",
  running: "running",
  waiting: "waiting",
  skipped: "skipped",
};

function isStageLogTailEntry(value: unknown): value is StageLogTailEntry {
  if (!value || typeof value !== "object") return false;
  const obj = value as Record<string, unknown>;
  const status = obj.status;
  if (
    status !== "ok" &&
    status !== "deleted" &&
    status !== "unavailable" &&
    status !== "pending"
  ) {
    return false;
  }
  return (
    (obj.tail === null || typeof obj.tail === "string") &&
    typeof obj.totalLines === "number" &&
    typeof obj.truncated === "boolean"
  );
}

export function RunTimelineLive({
  initial,
  initialTails,
  pollIntervalMs,
  maxLogLines,
}: RunTimelineLiveProps) {
  const [liveSnapshot, setLiveSnapshot] = useState<RunTimelineSnapshot | null>(null);
  const [fetchedTails, setFetchedTails] = useState<Record<string, StageLogTailEntry>>({});
  const [loadingKeys, setLoadingKeys] = useState<Record<string, boolean>>({});
  const [openStages, setOpenStages] = useState<Record<string, boolean>>({});
  const [liveMode, setLiveMode] = useState<LiveMode>("connecting");

  const inFlightKeysRef = useRef<Set<string>>(new Set());
  const snapshot = liveSnapshot ?? initial;
  const runId = snapshot.run.id;

  useEffect(() => {
    const browserClient = createClient();
    const handle = subscribeLive<RunTimelineSnapshot | null>({
      channelName: `run-stages-${initial.run.id}`,
      postgresChanges: {
        schema: "public",
        table: "run_stages",
        event: "*",
        filter: `run_id=eq.${initial.run.id}`,
      },
      client: browserClient,
      pollIntervalMs,
      onModeChange: setLiveMode,
      fetchLatest: () => fetchRunDataWithClient(browserClient, initial.run.id),
      onData: (next) => {
        if (next) {
          setLiveSnapshot(next);
        }
      },
    });
    return () => {
      handle.stop();
    };
  }, [initial.run.id, pollIntervalMs]);

  const loadTailForStage = useCallback(
    async (stage: RunTimelineStageDetail) => {
      if (stage.logStatus !== "available" || !stage.recordId) return;
      const cacheKey = stageLogCacheKey(stage);
      if (!cacheKey) return;
      if (initialTails[cacheKey] || fetchedTails[cacheKey] || inFlightKeysRef.current.has(cacheKey)) {
        return;
      }

      inFlightKeysRef.current.add(cacheKey);
      setLoadingKeys((prev) => ({ ...prev, [cacheKey]: true }));
      try {
        const response = await fetch(`/runs/${runId}/logs/${stage.recordId}?tail=1`, {
          cache: "no-store",
        });
        if (!response.ok) {
          setFetchedTails((prev) => ({
            ...prev,
            [cacheKey]: { status: "unavailable", tail: null, totalLines: 0, truncated: false },
          }));
          return;
        }
        const json: unknown = await response.json();
        if (isStageLogTailEntry(json)) {
          setFetchedTails((prev) => ({ ...prev, [cacheKey]: json }));
        } else {
          setFetchedTails((prev) => ({
            ...prev,
            [cacheKey]: { status: "unavailable", tail: null, totalLines: 0, truncated: false },
          }));
        }
      } catch {
        setFetchedTails((prev) => ({
          ...prev,
          [cacheKey]: { status: "unavailable", tail: null, totalLines: 0, truncated: false },
        }));
      } finally {
        inFlightKeysRef.current.delete(cacheKey);
        setLoadingKeys((prev) => {
          const next = { ...prev };
          delete next[cacheKey];
          return next;
        });
      }
    },
    [fetchedTails, initialTails, runId],
  );

  // If a stage is already expanded when a live update populates its log key, fetch its tail.
  useEffect(() => {
    for (const stage of snapshot.stages) {
      if (!openStages[stage.stageId]) continue;
      if (stage.logStatus !== "available" || !stage.recordId) continue;
      const cacheKey = stageLogCacheKey(stage);
      if (!cacheKey) continue;
      if (initialTails[cacheKey] || fetchedTails[cacheKey] || inFlightKeysRef.current.has(cacheKey)) {
        continue;
      }
      void loadTailForStage(stage);
    }
  }, [fetchedTails, initialTails, loadTailForStage, openStages, snapshot.stages]);

  const handleOpenChange = (stage: RunTimelineStageDetail, open: boolean) => {
    setOpenStages((prev) => ({ ...prev, [stage.stageId]: open }));
    if (open) {
      void loadTailForStage(stage);
    }
  };

  const { run, paper, reportId } = snapshot;
  const recordedStages = snapshot.stages.filter((stage) => stage.recordId !== null);
  const identifier = paper?.doi ?? paper?.arxiv_id ?? null;
  const failedAtText = formatTimestampUtc(run.failedAt);
  const pollSeconds = Math.max(1, Math.round(pollIntervalMs / 1000));

  let runStatusText: string;
  if (run.isCheckFailed) {
    runStatusText = "Check failed";
  } else if (run.closedReason === "reported") {
    runStatusText = run.outcome ? formatRunOutcome(run.outcome) : "Reported";
  } else {
    runStatusText = "In progress";
  }

  let liveStatusNote: string;
  if (liveMode === "realtime") {
    liveStatusNote = "Live updates connected.";
  } else if (liveMode === "polling") {
    liveStatusNote = `Polling every ${pollSeconds} s.`;
  } else {
    liveStatusNote = "Connecting for live updates.";
  }

  return (
    <div className="wrap pt-6 pb-12 lg:pt-8">
      <header className="grid gap-4 border-b border-rule pb-5">
        <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start">
          <div className="min-w-0">
            <h1 className="text-2xl font-semibold">Run timeline</h1>
            {paper ? (
              <p className="mt-1.5 max-w-[var(--measure)] text-ink">{paper.title}</p>
            ) : null}
            <p className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-sm text-ink-soft">
              <span>
                Run{" "}
                <code className="font-mono text-ink">
                  <BreakableText text={run.id} />
                </code>
              </span>
              {identifier ? (
                <span>
                  Identifier{" "}
                  <code className="font-mono text-ink">
                    <BreakableText text={identifier} />
                  </code>
                </span>
              ) : null}
            </p>
          </div>

          <div className="flex flex-wrap gap-2">
            {reportId ? (
              <Button asChild variant="outline" size="sm">
                <Link href={`/reports/${reportId}`}>Open report</Link>
              </Button>
            ) : null}
            {paper ? (
              <Button asChild variant="outline" size="sm">
                <Link href={`/papers/${paper.id}/reports`}>Report history</Link>
              </Button>
            ) : null}
          </div>
        </div>

        <dl
          aria-label="Run summary"
          className="grid grid-cols-2 gap-x-6 gap-y-3 border-t border-rule pt-4 sm:grid-cols-4"
        >
          <div className="min-w-0">
            <dt className="text-xs text-ink-soft">Run type</dt>
            <dd className="mt-0.5 text-sm font-medium text-ink">{formatRunType(run.runType)}</dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs text-ink-soft">Status</dt>
            <dd className="mt-0.5 text-sm font-medium text-ink">{runStatusText}</dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs text-ink-soft">Total duration</dt>
            <dd className="mt-0.5 text-sm font-medium tabular-nums text-ink">
              {formatDuration(run.totalDurationS)}
            </dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs text-ink-soft">Total cost</dt>
            <dd className="mt-0.5 text-sm font-medium tabular-nums text-ink">
              {formatCostUsd(run.totalCostUsd)}
            </dd>
          </div>
        </dl>

        {run.isCheckFailed ? (
          <div
            role="status"
            className="rounded-md border border-rule-strong bg-surface px-4 py-3 text-sm"
          >
            <p className="font-semibold text-ink">Check failed</p>
            <dl className="mt-1.5 flex flex-wrap gap-x-6 gap-y-1 text-ink-soft">
              {run.failedAt && failedAtText ? (
                <div className="flex gap-2">
                  <dt>Ended</dt>
                  <dd className="tabular-nums text-ink">
                    <time dateTime={run.failedAt}>{failedAtText}</time>
                  </dd>
                </div>
              ) : null}
              <div className="flex gap-2">
                <dt>Retries</dt>
                <dd className="tabular-nums text-ink">{run.retryCount}</dd>
              </div>
            </dl>
          </div>
        ) : null}
      </header>

      <div className="mt-6 grid grid-cols-[minmax(0,1fr)] gap-8 lg:grid-cols-[20rem_minmax(0,1fr)] lg:items-start">
        <div className="min-w-0">
          <h2 className="sr-only">Stage overview</h2>
          <Timeline stages={snapshot.timelineStages} headingId="run-timeline-stages" />
          <p className="mt-4 text-xs text-ink-soft" role="status" aria-live="polite">
            {liveStatusNote}
          </p>
        </div>

        <section aria-labelledby="stage-details-heading" className="min-w-0">
          <h2 id="stage-details-heading" className="text-lg font-semibold">
            Stage logs and metrics
          </h2>

          {recordedStages.length === 0 ? (
            <EmptyState title="No stage records yet" as="h3" className="mt-4">
              <p>
                Stage duration, cost and log output will appear here as soon as the run records its
                first stage.
              </p>
            </EmptyState>
          ) : (
            <ol className="mt-4 grid gap-3">
              {recordedStages.map((stage) => {
                const isOpen = Boolean(openStages[stage.stageId]);
                const cacheKey = stageLogCacheKey(stage);
                const tailEntry = cacheKey
                  ? (fetchedTails[cacheKey] ?? initialTails[cacheKey] ?? null)
                  : null;
                const isLoading = cacheKey ? Boolean(loadingKeys[cacheKey]) : false;

                // Resolve effective log status: cleared/refused DB state always takes precedence.
                let effectiveLogStatus = stage.logStatus;
                if (effectiveLogStatus === "available" && tailEntry) {
                  if (tailEntry.status === "deleted") effectiveLogStatus = "deleted";
                  else if (tailEntry.status === "unavailable") effectiveLogStatus = "unavailable";
                }

                const showFullLogLink =
                  effectiveLogStatus === "available" && stage.recordId !== null;

                return (
                  <li
                    key={stage.stageId}
                    data-stage={stage.stageId}
                    className="min-w-0 rounded-md border border-rule bg-surface"
                  >
                    <Collapsible
                      open={isOpen}
                      onOpenChange={(nextOpen) => handleOpenChange(stage, nextOpen)}
                    >
                      <CollapsibleTrigger className="flex w-full items-center justify-between gap-4 rounded-md px-4 py-3 text-left">
                        <span className="min-w-0">
                          <span className="block font-medium text-ink">{stage.label}</span>
                          <span className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-sm text-ink-soft">
                            <span>{STAGE_STATE_WORD[stage.state]}</span>
                            {stage.durationS !== null ? (
                              <span className="tabular-nums">
                                Duration {formatDuration(stage.durationS)}
                              </span>
                            ) : null}
                            {stage.costUsd !== null ? (
                              <span className="tabular-nums">
                                Cost {formatCostUsd(stage.costUsd)}
                              </span>
                            ) : null}
                            {effectiveLogStatus === "deleted" ? (
                              <span>log deleted</span>
                            ) : effectiveLogStatus === "unavailable" ? (
                              <span>log unavailable</span>
                            ) : null}
                          </span>
                        </span>

                        <span className="flex shrink-0 items-center gap-2 text-sm text-ink-soft">
                          <span>{isOpen ? "Hide log" : "Show log"}</span>
                          <ChevronDown
                            aria-hidden="true"
                            className={cn(
                              "size-4 transition-transform duration-[var(--dur-hover)] ease-[var(--ease-out)]",
                              isOpen ? "rotate-180" : undefined,
                            )}
                          />
                        </span>
                      </CollapsibleTrigger>

                      <CollapsibleContent className="border-t border-rule px-4 py-3">
                        <dl className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
                          <div>
                            <dt className="text-xs text-ink-soft">Duration</dt>
                            <dd className="tabular-nums text-ink">
                              {formatDuration(stage.durationS)}
                            </dd>
                          </div>
                          <div>
                            <dt className="text-xs text-ink-soft">Cost</dt>
                            <dd className="tabular-nums text-ink">
                              {formatCostUsd(stage.costUsd)}
                            </dd>
                          </div>
                          {!run.isCheckFailed && stage.outcome ? (
                            <div>
                              <dt className="text-xs text-ink-soft">Outcome</dt>
                              <dd className="text-ink">{stage.outcome}</dd>
                            </div>
                          ) : null}
                          {stage.logKey && effectiveLogStatus === "available" ? (
                            <div className="min-w-0">
                              <dt className="text-xs text-ink-soft">Log path</dt>
                              <dd className="min-w-0 font-mono text-xs text-ink-soft">
                                <BreakableText text={stage.logKey} />
                              </dd>
                            </div>
                          ) : null}
                        </dl>

                        <div className="mt-3">
                          {effectiveLogStatus === "deleted" ? (
                            <p className="text-sm text-ink-soft">log deleted</p>
                          ) : effectiveLogStatus === "unavailable" ? (
                            <p className="text-sm text-ink-soft">log unavailable</p>
                          ) : effectiveLogStatus === "pending" ? (
                            <p className="text-sm text-ink-soft">
                              Log pending while this stage runs.
                            </p>
                          ) : (
                            <div>
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <p className="text-xs text-ink-soft">
                                  {tailEntry?.truncated
                                    ? `Showing last ${maxLogLines} of ${tailEntry.totalLines} lines.`
                                    : tailEntry
                                      ? `Showing last ${maxLogLines} lines (${tailEntry.totalLines} total).`
                                      : `Last ${maxLogLines} lines`}
                                </p>
                                {showFullLogLink ? (
                                  <Button asChild variant="outline" size="sm">
                                    <a href={`/runs/${run.id}/logs/${stage.recordId}`}>
                                      Full log
                                    </a>
                                  </Button>
                                ) : null}
                              </div>

                              {isLoading ? (
                                <p className="mt-2 text-sm text-ink-soft">Loading log tail...</p>
                              ) : tailEntry?.status === "ok" ? (
                                <pre
                                  tabIndex={0}
                                  aria-label={`${stage.label} log tail`}
                                  className="scroll-x mt-2 max-h-[28rem] overflow-auto rounded-md border border-rule bg-well p-3 font-mono text-xs leading-relaxed text-ink"
                                  style={
                                    { "--scroll-cover": "var(--well)" } as React.CSSProperties
                                  }
                                >
                                  {tailEntry.tail === "" ? "Log is empty." : tailEntry.tail}
                                </pre>
                              ) : (
                                <p className="mt-2 text-sm text-ink-soft">log unavailable</p>
                              )}
                            </div>
                          )}
                        </div>
                      </CollapsibleContent>
                    </Collapsible>
                  </li>
                );
              })}
            </ol>
          )}
        </section>
      </div>
    </div>
  );
}
