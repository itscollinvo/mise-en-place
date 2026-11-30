import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { components } from "@mise/api-client";

import { OnboardingFlow } from "@/components/onboarding/onboarding-flow";
import { ALLERGY_DISCLAIMER } from "@/lib/onboarding/profile-form";

const { createApiClient } = vi.hoisted(() => ({ createApiClient: vi.fn() }));
const { replace } = vi.hoisted(() => ({ replace: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ createApiClient }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }) }));

type ProfileOut = components["schemas"]["ProfileOut"];

const savedProfile: ProfileOut = {
  id: "5b1f3c1e-7a0e-4a8e-9d55-1f0f0c2a9a11",
  display_name: "Riley",
  household_size: 4,
  zip: "94103",
  diet: ["vegetarian"],
  allergies: ["peanut"],
  dislikes: ["0f9b1d2e-3c4d-4e5f-8a6b-7c8d9e0f1a2b"],
  cuisine_prefs: { liked: ["thai"], avoid: [] },
  weekly_budget_cents: 15050,
  max_cook_minutes: null,
  units: "imperial",
  onboarded_at: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-02T00:00:00Z",
};

const notFound = () => ({ error: { detail: "Profile not found" }, response: { status: 404 } });
const serverError = () => ({ error: { detail: "boom" }, response: { status: 500 } });

function mockApi(get: unknown, put: unknown = { data: savedProfile, response: { status: 200 } }) {
  const GET = vi.fn().mockResolvedValue(get);
  const PUT = vi.fn().mockResolvedValue(put);
  createApiClient.mockReturnValue({ GET, PUT });
  return { GET, PUT };
}

async function renderFlow() {
  render(<OnboardingFlow />);
  // The first step heading appears once the load has finished.
  await screen.findByRole("heading", { name: "Your household and budget" });
}

function clickNext() {
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
}

function budgetInput() {
  return screen.getByLabelText("Weekly dinner budget (USD)") as HTMLInputElement;
}

function zipInput() {
  return screen.getByLabelText("ZIP code") as HTMLInputElement;
}

function isDisabled(element: HTMLElement): boolean {
  return (element as HTMLButtonElement).disabled;
}

/** Moves from the household step to the zip step with a valid budget and ZIP. */
async function goToDietStep(zip: string, budget: string) {
  fireEvent.change(budgetInput(), { target: { value: budget } });
  clickNext();
  await screen.findByRole("heading", { name: "Where you shop" });
  fireEvent.change(zipInput(), { target: { value: zip } });
  clickNext();
  await screen.findByRole("heading", { name: "Diet and allergies" });
}

describe("OnboardingFlow", () => {
  beforeEach(() => {
    createApiClient.mockReset();
    replace.mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  describe("prefill", () => {
    it("prefills nothing when GET /v1/profile returns 404 (new user)", async () => {
      mockApi(notFound());
      await renderFlow();

      expect(screen.getByText("2").tagName).toBe("OUTPUT");
      expect(budgetInput().value).toBe("100.00");

      clickNext();
      await screen.findByRole("heading", { name: "Where you shop" });
      expect(zipInput().value).toBe("");
    });

    it("prefills the form from an existing profile", async () => {
      const { GET } = mockApi({ data: savedProfile, response: { status: 200 } });
      await renderFlow();

      expect(GET).toHaveBeenCalledWith("/v1/profile");
      expect(screen.getByText("4").tagName).toBe("OUTPUT");
      expect(budgetInput().value).toBe("150.50");

      clickNext();
      await screen.findByRole("heading", { name: "Where you shop" });
      expect(zipInput().value).toBe("94103");
    });

    it("shows a load error and does not render the form when the profile cannot be read", async () => {
      mockApi(serverError());
      render(<OnboardingFlow />);

      const alert = await screen.findByText("We could not load your profile.");
      expect(alert).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
    });
  });

  describe("step validation", () => {
    it("blocks Next on a ZIP that is not five digits", async () => {
      mockApi(notFound());
      await renderFlow();
      clickNext();
      await screen.findByRole("heading", { name: "Where you shop" });

      fireEvent.change(zipInput(), { target: { value: "123" } });
      clickNext();

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain("Enter a 5-digit ZIP code.");
      expect(screen.getByRole("heading", { name: "Where you shop" })).toBeTruthy();
    });

    it("strips non-digits from the ZIP and caps it at five digits", async () => {
      mockApi(notFound());
      await renderFlow();
      clickNext();
      await screen.findByRole("heading", { name: "Where you shop" });

      fireEvent.change(zipInput(), { target: { value: "9410a3-22" } });
      expect(zipInput().value).toBe("94103");
    });

    it("keeps household size between 1 and 12", async () => {
      mockApi(notFound());
      await renderFlow();

      const add = screen.getByRole("button", { name: "Add one person" });
      const remove = screen.getByRole("button", { name: "Use one fewer person" });
      for (let i = 0; i < 15; i += 1) fireEvent.click(add);
      expect(screen.getByText("12").tagName).toBe("OUTPUT");
      expect(isDisabled(add)).toBe(true);

      for (let i = 0; i < 15; i += 1) fireEvent.click(remove);
      expect(screen.getByText("1").tagName).toBe("OUTPUT");
      expect(isDisabled(remove)).toBe(true);
    });

    it("blocks Next when the budget is below the API minimum", async () => {
      mockApi(notFound());
      await renderFlow();

      fireEvent.change(budgetInput(), { target: { value: "0" } });
      clickNext();

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain("The budget must be at least $0.01.");
      expect(screen.getByRole("heading", { name: "Your household and budget" })).toBeTruthy();
    });

    it("blocks Next when the budget is not a number", async () => {
      mockApi(notFound());
      await renderFlow();

      fireEvent.change(budgetInput(), { target: { value: "lots" } });
      clickNext();

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain("Enter dollars and cents");
    });
  });

  describe("disclaimer and save", () => {
    it("shows the exact disclaimer and does not save until it is acknowledged", async () => {
      const { PUT } = mockApi(notFound());
      await renderFlow();
      await goToDietStep("10001", "125.50");
      fireEvent.click(screen.getByLabelText("Halal"));
      clickNext();
      await screen.findByRole("heading", { name: "Dislikes and cuisines" });
      clickNext();
      await screen.findByRole("heading", { name: "Check your labels" });

      expect(screen.getByText(ALLERGY_DISCLAIMER)).toBeTruthy();

      const save = screen.getByRole("button", { name: "Save profile" });
      expect(isDisabled(save)).toBe(true);
      fireEvent.click(save);
      expect(PUT).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole("checkbox", { name: /I understand/ }));
      expect(isDisabled(save)).toBe(false);
    });

    it("PUTs the converted body and routes to / on success", async () => {
      const { PUT } = mockApi(notFound());
      await renderFlow();
      await goToDietStep("10001", "125.50");
      fireEvent.click(screen.getByLabelText("Halal"));
      fireEvent.click(screen.getByLabelText("Peanuts"));
      clickNext();
      await screen.findByRole("heading", { name: "Dislikes and cuisines" });
      fireEvent.click(document.getElementById("liked-thai") as HTMLElement);
      clickNext();
      await screen.findByRole("heading", { name: "Check your labels" });
      fireEvent.click(screen.getByRole("checkbox", { name: /I understand/ }));
      fireEvent.click(screen.getByRole("button", { name: "Save profile" }));

      await waitFor(() => expect(replace).toHaveBeenCalledWith("/"));
      expect(PUT).toHaveBeenCalledTimes(1);
      expect(PUT).toHaveBeenCalledWith("/v1/profile", {
        body: {
          household_size: 2,
          zip: "10001",
          weekly_budget_cents: 12550,
          diet: ["halal"],
          allergies: ["peanut"],
          cuisine_prefs: { liked: ["thai"], avoid: [] },
          dislikes: [],
          display_name: null,
          max_cook_minutes: null,
          units: "imperial",
        },
      });
    });

    it("keeps the form and shows an error when the save fails", async () => {
      mockApi(notFound(), serverError());
      await renderFlow();
      await goToDietStep("10001", "100");
      clickNext();
      await screen.findByRole("heading", { name: "Dislikes and cuisines" });
      clickNext();
      await screen.findByRole("heading", { name: "Check your labels" });
      fireEvent.click(screen.getByRole("checkbox", { name: /I understand/ }));
      fireEvent.click(screen.getByRole("button", { name: "Save profile" }));

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain("We could not save your profile.");
      expect(replace).not.toHaveBeenCalled();
      expect(isDisabled(screen.getByRole("button", { name: "Save profile" }))).toBe(false);
    });
  });
});
