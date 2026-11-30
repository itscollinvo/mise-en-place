import { createClient } from "@mise/api-client";

import { getApiBaseUrl } from "@/lib/api";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";

/** The current Supabase access token, or null when signed out. */
export async function getAccessToken(): Promise<string | null> {
  const { data } = await createSupabaseBrowserClient().auth.getSession();
  return data.session?.access_token ?? null;
}

/**
 * Typed API client (packages/api-client) that sends the Supabase access token as
 * a Bearer header on every request. Create it inside handlers or effects, not at
 * module load, so the base URL and session are read when they are needed.
 */
export function createApiClient() {
  return createClient({ baseUrl: getApiBaseUrl(), getToken: getAccessToken });
}
