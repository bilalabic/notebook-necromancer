// Supabase client for the browser: the URL and the anon key only (R5.1). Used by live.ts and the
// sign-in buttons.
import { createBrowserClient } from "@supabase/ssr";
import type { SupabaseClient } from "@supabase/supabase-js";

import { publicEnv } from "@/lib/env";

export function createClient(): SupabaseClient {
  return createBrowserClient(publicEnv.supabaseUrl, publicEnv.supabaseAnonKey);
}
