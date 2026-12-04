"use client";

// Realtime subscription with automatic polling fallback (web-panel design.md, Run timeline and
// Boards; R1.6, R13.2, R19.7). Reused by the landing counter and the run timeline.
import type { RealtimeChannel, SupabaseClient } from "@supabase/supabase-js";

import { createClient } from "@/lib/supabase/browser";

export type LiveMode = "connecting" | "realtime" | "polling";

export interface LivePostgresFilter {
  schema?: string;
  table: string;
  event?: "*" | "INSERT" | "UPDATE" | "DELETE";
  filter?: string;
}

export interface LiveSubscriptionOptions<T> {
  /** Unique Realtime channel name. */
  channelName: string;
  /** Optional `postgres_changes` filter. When omitted, runs in polling mode directly. */
  postgresChanges?: LivePostgresFilter;
  /** Reads the latest snapshot whenever Realtime notifies or a polling tick fires. */
  fetchLatest: () => Promise<T>;
  /** Receives each refreshed snapshot. */
  onData: (snapshot: T) => void;
  /** Polling interval in milliseconds when Realtime is unavailable or when `alwaysPoll` is true. */
  pollIntervalMs: number;
  /** Keep polling on `pollIntervalMs` even when Realtime connects (for views/RPCs not in Realtime). */
  alwaysPoll?: boolean;
  /** How long to wait for `SUBSCRIBED` before falling back to polling (default: min(poll, 2500ms)). */
  connectTimeoutMs?: number;
  /** Optional observer for the active transport mode. */
  onModeChange?: (mode: LiveMode) => void;
  /** Optional client override (defaults to the browser Supabase client). */
  client?: SupabaseClient;
}

export interface LiveHandle {
  stop: () => void;
  refreshNow: () => Promise<void>;
}

const DEFAULT_CONNECT_TIMEOUT_MS = 2_500;

export function subscribeLive<T>(options: LiveSubscriptionOptions<T>): LiveHandle {
  const {
    channelName,
    postgresChanges,
    fetchLatest,
    onData,
    pollIntervalMs,
    alwaysPoll = false,
    onModeChange,
  } = options;

  const safeIntervalMs = Math.max(500, pollIntervalMs);
  const connectTimeoutMs =
    options.connectTimeoutMs ?? Math.min(safeIntervalMs, DEFAULT_CONNECT_TIMEOUT_MS);

  let stopped = false;
  let inFlight = false;
  let mode: LiveMode = postgresChanges ? "connecting" : "polling";
  let pollTimer: ReturnType<typeof setInterval> | null = null;
  let connectTimer: ReturnType<typeof setTimeout> | null = null;
  let channel: RealtimeChannel | null = null;
  let supabase: SupabaseClient | null = null;

  function setMode(next: LiveMode): void {
    if (mode === next) return;
    mode = next;
    onModeChange?.(next);
  }

  async function refreshNow(): Promise<void> {
    if (stopped || inFlight) return;
    inFlight = true;
    try {
      const snapshot = await fetchLatest();
      if (!stopped) onData(snapshot);
    } catch {
      // Transient fetch failures wait for the next event or polling tick.
    } finally {
      inFlight = false;
    }
  }

  function startPolling(): void {
    if (stopped || pollTimer !== null) return;
    pollTimer = setInterval(() => {
      void refreshNow();
    }, safeIntervalMs);
  }

  function stopPolling(): void {
    if (pollTimer === null) return;
    clearInterval(pollTimer);
    pollTimer = null;
  }

  function clearConnectTimer(): void {
    if (connectTimer === null) return;
    clearTimeout(connectTimer);
    connectTimer = null;
  }

  if (alwaysPoll || !postgresChanges) {
    startPolling();
  }

  if (postgresChanges) {
    onModeChange?.("connecting");
    try {
      supabase = options.client ?? createClient();
      const filterConfig: {
        event: "*" | "INSERT" | "UPDATE" | "DELETE";
        schema: string;
        table: string;
        filter?: string;
      } = {
        event: postgresChanges.event ?? "*",
        schema: postgresChanges.schema ?? "public",
        table: postgresChanges.table,
      };
      if (postgresChanges.filter) {
        filterConfig.filter = postgresChanges.filter;
      }

      connectTimer = setTimeout(() => {
        if (stopped || mode === "realtime") return;
        setMode("polling");
        startPolling();
        void refreshNow();
      }, connectTimeoutMs);

      channel = supabase
        .channel(channelName)
        .on("postgres_changes", filterConfig, () => {
          void refreshNow();
        })
        .subscribe((status) => {
          if (stopped) return;
          if (status === "SUBSCRIBED") {
            clearConnectTimer();
            setMode("realtime");
            if (!alwaysPoll) stopPolling();
            return;
          }
          if (status === "CHANNEL_ERROR" || status === "TIMED_OUT" || status === "CLOSED") {
            clearConnectTimer();
            setMode("polling");
            startPolling();
            void refreshNow();
          }
        });
    } catch {
      clearConnectTimer();
      setMode("polling");
      startPolling();
    }
  } else {
    onModeChange?.("polling");
  }

  return {
    stop() {
      if (stopped) return;
      stopped = true;
      clearConnectTimer();
      stopPolling();
      if (channel && supabase) {
        void supabase.removeChannel(channel);
      }
      channel = null;
      supabase = null;
    },
    refreshNow,
  };
}
