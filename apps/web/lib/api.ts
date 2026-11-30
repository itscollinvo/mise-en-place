import { createSupabaseBrowserClient } from "@/lib/supabase/client";

/** Base URL of the FastAPI service, from NEXT_PUBLIC_API_URL. */
export function getApiBaseUrl(): string {
  const base = process.env.NEXT_PUBLIC_API_URL;
  if (!base) {
    throw new Error("Missing NEXT_PUBLIC_API_URL. See apps/web/README.md.");
  }
  return base.replace(/\/+$/, "");
}

/**
 * fetch() against the API with the current Supabase access token as a Bearer
 * header. Temporary: JYR-9 replaces this with the generated client.
 */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const { data } = await createSupabaseBrowserClient().auth.getSession();
  const headers = new Headers(init.headers);
  const token = data.session?.access_token;
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const url = `${getApiBaseUrl()}${path.startsWith("/") ? path : `/${path}`}`;
  return fetch(url, { ...init, headers });
}
