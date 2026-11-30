import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import HomePage from "@/app/page";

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
