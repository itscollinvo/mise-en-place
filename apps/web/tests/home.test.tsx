import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import HomePage from "@/app/page";

vi.mock("@/lib/api-client", () => ({
  createApiClient: vi.fn(),
  getAccessToken: vi.fn().mockResolvedValue(null),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn() }) }));

describe("home page", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders a disabled 'Paste a video link' input", () => {
    render(<HomePage />);

    const input = screen.getByPlaceholderText("Paste a video link");
    expect(input).toBeInstanceOf(HTMLInputElement);
    expect((input as HTMLInputElement).disabled).toBe(true);
  });
});
