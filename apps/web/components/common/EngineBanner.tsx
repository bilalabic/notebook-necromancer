import { createClient } from "@supabase/supabase-js";
import { CirclePauseIcon } from "lucide-react";
import { connection } from "next/server";

import { Alert, AlertTitle } from "@/components/ui/alert";
import { publicEnv } from "@/lib/env";
import { cn } from "@/lib/utils";

/** Exact site-wide notice shown when no fresh running worker heartbeat exists (web-panel R17.3). */
export const ENGINE_PAUSED_MESSAGE = "The engine is paused; new requests are queued.";

const ENGINE_STATUS_TIMEOUT_MS = 3_000;

export type EngineStatus = {
  paused: boolean;
};

/** Parse the jsonb payload returned by `public.engine_status()` (`{ paused: boolean }`). */
export function parseEngineStatus(data: unknown): EngineStatus | null {
  const record = Array.isArray(data) ? data[0] : data;
  if (record === null || typeof record !== "object" || !("paused" in record)) {
    return null;
  }
  const paused = (record as { paused?: unknown }).paused;
  return typeof paused === "boolean" ? { paused } : null;
}

function readPublicSupabaseConfig(): { url: string; anonKey: string } | null {
  try {
    return {
      url: publicEnv.supabaseUrl,
      anonKey: publicEnv.supabaseAnonKey,
    };
  } catch {
    return null;
  }
}

async function fetchEngineStatus(): Promise<EngineStatus | null> {
  // Always read live status per request; never bake build-time or cached status into static shells.
  await connection();

  const config = readPublicSupabaseConfig();
  if (!config) return null;

  try {
    const supabase = createClient(config.url, config.anonKey, {
      auth: { persistSession: false, autoRefreshToken: false },
      global: {
        fetch: (input, init) =>
          fetch(input, {
            ...init,
            cache: "no-store",
            signal: init?.signal ?? AbortSignal.timeout(ENGINE_STATUS_TIMEOUT_MS),
          }),
      },
    });
    const { data, error } = await supabase.rpc("engine_status");
    if (error) return null;
    return parseEngineStatus(data);
  } catch {
    return null;
  }
}

/**
 * Engine status banner rendered above `SiteHeader` (web-panel R17.3).
 *
 * Calls `public.engine_status()` on the server and renders only when `paused` is `true`
 * (every worker heartbeat is stopped, stale or absent). Returns `null` when the engine is
 * running or when Supabase is unavailable or unconfigured (for example during an offline build).
 * Pass `paused` explicitly only for static previews or tests.
 */
export async function EngineBanner({
  paused,
  className,
}: {
  paused?: boolean;
  className?: string;
} = {}) {
  const isPaused = paused ?? (await fetchEngineStatus())?.paused ?? false;
  if (!isPaused) return null;

  return (
    <div data-slot="engine-banner" className={cn("border-b border-rule bg-ground", className)}>
      <div className="wrap py-2.5">
        <Alert>
          <CirclePauseIcon aria-hidden="true" />
          <AlertTitle className="min-w-0">{ENGINE_PAUSED_MESSAGE}</AlertTitle>
        </Alert>
      </div>
    </div>
  );
}
