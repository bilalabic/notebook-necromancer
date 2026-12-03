import "server-only";

// Service role client: it bypasses RLS, so it exists only on the server (R5.3). Use it for the
// ORCID session and link, channel destinations, removals and signed Storage URLs.
import { createClient as createSupabaseClient } from "@supabase/supabase-js";
import type { SupabaseClient } from "@supabase/supabase-js";

import { publicEnv, serverEnv } from "@/lib/env";

export function createAdminClient(): SupabaseClient {
  return createSupabaseClient(publicEnv.supabaseUrl, serverEnv().supabaseServiceRoleKey, {
    auth: { persistSession: false, autoRefreshToken: false },
  });
}
