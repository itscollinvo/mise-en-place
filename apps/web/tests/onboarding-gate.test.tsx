import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OnboardingGate } from "@/components/onboarding/onboarding-gate";

const { createApiClient, getAccessToken } = vi.hoisted(() => ({
  createApiClient: vi.fn(),
  getAccessToken: vi.fn(),
}));
const { replace } = vi.hoisted(() => ({ replace: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ createApiClient, getAccessToken }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }) }));

describe("OnboardingGate", () => {
  beforeEach(() => {
    createApiClient.mockReset();
    getAccessToken.mockReset();
    replace.mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  it("sends a signed-in user with no profile (404) to /onboarding", async () => {
    getAccessToken.mockResolvedValue("token");
    const GET = vi.fn().mockResolvedValue({ error: {}, response: { status: 404 } });
    createApiClient.mockReturnValue({ GET });

    render(<OnboardingGate />);

    await vi.waitFor(() => expect(replace).toHaveBeenCalledWith("/onboarding"));
    expect(GET).toHaveBeenCalledWith("/v1/profile");
  });

  it("leaves a user with a profile on the home page", async () => {
    getAccessToken.mockResolvedValue("token");
    createApiClient.mockReturnValue({
      GET: vi.fn().mockResolvedValue({ data: { id: "x" }, response: { status: 200 } }),
    });

    render(<OnboardingGate />);

    await vi.waitFor(() => expect(createApiClient).toHaveBeenCalled());
    await Promise.resolve();
    expect(replace).not.toHaveBeenCalled();
  });

  it("does nothing for a signed-out visitor", async () => {
    getAccessToken.mockResolvedValue(null);

    render(<OnboardingGate />);

    await vi.waitFor(() => expect(getAccessToken).toHaveBeenCalled());
    expect(createApiClient).not.toHaveBeenCalled();
    expect(replace).not.toHaveBeenCalled();
  });
});
