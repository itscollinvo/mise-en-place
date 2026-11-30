import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createApiClient } from "@/lib/api-client";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";

vi.mock("@/lib/supabase/client", () => ({
  createSupabaseBrowserClient: vi.fn(),
}));

function mockSession(session: { access_token: string } | null) {
  const getSession = vi.fn().mockResolvedValue({ data: { session }, error: null });
  vi.mocked(createSupabaseBrowserClient).mockReturnValue({
    auth: { getSession },
  } as unknown as ReturnType<typeof createSupabaseBrowserClient>);
}

describe("createApiClient", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    vi.stubEnv("NEXT_PUBLIC_API_URL", "http://api.test/");
    fetchMock.mockReset().mockResolvedValue(
      new Response(JSON.stringify({ id: "x" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    // openapi-fetch reads the global fetch when the client is created, so stub it first.
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.mocked(createSupabaseBrowserClient).mockReset();
  });

  it("sends the Supabase access token as a Bearer header and the JSON body on PUT /v1/profile", async () => {
    mockSession({ access_token: "token-123" });

    const body = {
      household_size: 2,
      zip: "10001",
      weekly_budget_cents: 8500,
      diet: [],
      allergies: ["peanut" as const],
      dislikes: [],
      cuisine_prefs: { liked: [], avoid: [] },
      units: "imperial" as const,
    };
    await createApiClient().PUT("/v1/profile", { body });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const request = fetchMock.mock.calls[0]?.[0] as Request;
    expect(request.url).toBe("http://api.test/v1/profile");
    expect(request.method).toBe("PUT");
    expect(request.headers.get("Authorization")).toBe("Bearer token-123");
    expect(await request.json()).toEqual(body);
  });

  it("omits the Authorization header when there is no session", async () => {
    mockSession(null);

    await createApiClient().GET("/v1/profile");

    const request = fetchMock.mock.calls[0]?.[0] as Request;
    expect(request.headers.has("Authorization")).toBe(false);
  });
});
