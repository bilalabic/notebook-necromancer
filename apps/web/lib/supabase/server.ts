// Supabase client for Server Components, Route Handlers and Server Actions: it carries the
// signed-in user's session from the request cookies, so RLS applies (design.md, Supabase access).
import { createServerClient } from "@supabase/ssr";
import type { SupabaseClient } from "@supabase/supabase-js";
import { cookies } from "next/headers";

import { publicEnv } from "@/lib/env";

/** A new client per request: never share one across requests. */
export async function createClient(): Promise<SupabaseClient> {
  const cookieStore = await cookies();
  return createServerClient(publicEnv.supabaseUrl, publicEnv.supabaseAnonKey, {
    cookies: {
      getAll() {
        return cookieStore.getAll();
      },
      setAll(cookiesToSet) {
        try {
          for (const { name, value, options } of cookiesToSet) {
            cookieStore.set(name, value, options);
          }
        } catch {
          // Called from a Server Component, where cookies are read-only. Session refreshes are
          // written by Route Handlers and Server Actions, which can set cookies.
        }
      },
    },
  });
}
