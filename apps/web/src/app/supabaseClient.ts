import { createClient, type SupabaseClient } from "@supabase/supabase-js";

let cached: SupabaseClient | null = null;

/**
 * Shared Supabase client. Session persistence and auto-refresh come from
 * `@supabase/supabase-js` itself; the app mirrors the session into the
 * engine session store (`src/app/auth.tsx`) for the API client and guards.
 */
export function getSupabase(): SupabaseClient {
  if (cached !== null) return cached;
  const url = import.meta.env["VITE_SUPABASE_URL"] as string | undefined;
  const anonKey = import.meta.env["VITE_SUPABASE_ANON_KEY"] as string | undefined;
  if (url === undefined || url === "" || anonKey === undefined || anonKey === "") {
    throw new Error(
      "Missing VITE_SUPABASE_URL or VITE_SUPABASE_ANON_KEY. Copy them from .env.example.",
    );
  }
  cached = createClient(url, anonKey);
  return cached;
}

/** For tests: drop the cached client so env changes take effect. */
export function resetSupabaseForTests(): void {
  cached = null;
}
