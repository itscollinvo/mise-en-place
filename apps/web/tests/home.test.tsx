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

  it("links to the recipe import flow", () => {
    render(<HomePage />);

    expect(screen.getByRole("link", { name: "Import a recipe" }).getAttribute("href")).toBe("/import");
  });
});
