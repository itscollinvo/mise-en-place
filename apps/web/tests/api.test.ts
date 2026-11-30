import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFetch } from "@/lib/api";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";

vi.mock("@/lib/supabase/client", () => ({
  createSupabaseBrowserClient: vi.fn(),
}));

function mockSession(session: { access_token: string } | null) {
  const getSession = vi.fn().mockResolvedValue({ data: { session }, error: null });
  vi.mocked(createSupabaseBrowserClient).mockReturnValue({
    auth: { getSession },
  } as unknown as ReturnType<typeof createSupabaseBrowserClient>);
  return getSession;
}

describe("apiFetch", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    vi.stubEnv("NEXT_PUBLIC_API_URL", "http://api.test/");
    fetchMock.mockReset().mockResolvedValue(new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.mocked(createSupabaseBrowserClient).mockReset();
  });

  it("sends the Supabase access token as a Bearer header", async () => {
    mockSession({ access_token: "token-123" });

    await apiFetch("/me");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("http://api.test/me");
    expect(new Headers(init.headers).get("Authorization")).toBe("Bearer token-123");
  });

  it("omits the Authorization header when there is no session", async () => {
    mockSession(null);

    await apiFetch("/me");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(new Headers(init.headers).has("Authorization")).toBe(false);
  });

  it("keeps caller headers and method, and adds the token", async () => {
    mockSession({ access_token: "token-abc" });

    await apiFetch("plans", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("http://api.test/plans");
    expect(init.method).toBe("POST");
    const headers = new Headers(init.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.get("Authorization")).toBe("Bearer token-abc");
  });
});
