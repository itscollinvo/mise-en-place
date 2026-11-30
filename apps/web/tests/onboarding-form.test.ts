import { describe, expect, it } from "vitest";

import type { components } from "@mise/api-client";

import {
  BLANK_FORM,
  BUDGET_MAX_CENTS,
  CUISINE_LABELS,
  HOUSEHOLD_MAX,
  firstInvalidStep,
  formFromProfile,
  isValidZip,
  parseBudgetDollars,
  toProfileBody,
  validateStep,
  type OnboardingForm,
} from "@/lib/onboarding/profile-form";

type ProfileOut = components["schemas"]["ProfileOut"];

const savedProfile: ProfileOut = {
  id: "5b1f3c1e-7a0e-4a8e-9d55-1f0f0c2a9a11",
  display_name: "Riley",
  household_size: 4,
  zip: "94103",
  diet: ["vegetarian"],
  allergies: ["peanut", "egg"],
  dislikes: ["0f9b1d2e-3c4d-4e5f-8a6b-7c8d9e0f1a2b"],
  cuisine_prefs: { liked: ["thai"], avoid: ["other"] },
  weekly_budget_cents: 15050,
  max_cook_minutes: 40,
  units: "metric",
  onboarded_at: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-02T00:00:00Z",
};

function filledForm(overrides: Partial<OnboardingForm> = {}): OnboardingForm {
  return {
    ...BLANK_FORM,
    zip: "10001",
    budgetDollars: "85",
    ...overrides,
  };
}

describe("ZIP validation", () => {
  it("accepts exactly five digits", () => {
    expect(isValidZip("10001")).toBe(true);
    expect(validateStep("zip", filledForm({ zip: "10001" }))).toEqual({});
  });

  it.each(["", "1234", "123456", "12a45", " 1234", "1234-"])("rejects %j", (zip) => {
    expect(isValidZip(zip)).toBe(false);
    expect(validateStep("zip", filledForm({ zip })).zip).toBe("Enter a 5-digit ZIP code.");
  });
});

describe("household and budget validation", () => {
  it("accepts household sizes 1 to 12 and rejects 0, 13, and fractions", () => {
    expect(validateStep("household", filledForm({ householdSize: 1 }))).toEqual({});
    expect(validateStep("household", filledForm({ householdSize: HOUSEHOLD_MAX }))).toEqual({});
    expect(validateStep("household", filledForm({ householdSize: 0 })).householdSize).toBeDefined();
    expect(validateStep("household", filledForm({ householdSize: 13 })).householdSize).toBeDefined();
    expect(validateStep("household", filledForm({ householdSize: 2.5 })).householdSize).toBeDefined();
  });

  it("converts dollars to integer cents", () => {
    expect(parseBudgetDollars("85")).toEqual({ cents: 8500 });
    expect(parseBudgetDollars("85.5")).toEqual({ cents: 8550 });
    expect(parseBudgetDollars("$1,250.07")).toEqual({ cents: 125007 });
    expect(parseBudgetDollars("0.01")).toEqual({ cents: 1 });
  });

  it("enforces the API minimum of one cent", () => {
    expect(parseBudgetDollars("0")).toEqual({ error: "The budget must be at least $0.01." });
    expect(parseBudgetDollars("0.00")).toEqual({ error: "The budget must be at least $0.01." });
    expect(validateStep("household", filledForm({ budgetDollars: "0" })).budgetDollars).toBe(
      "The budget must be at least $0.01.",
    );
  });

  it("enforces the API maximum", () => {
    expect(parseBudgetDollars("100000")).toEqual({ cents: BUDGET_MAX_CENTS });
    expect(parseBudgetDollars("100000.01")).toEqual({
      error: "The budget must be $100,000 or less.",
    });
  });

  it("rejects empty and malformed budgets", () => {
    expect(parseBudgetDollars("")).toEqual({ error: "Enter your weekly dinner budget." });
    expect(parseBudgetDollars("abc")).toEqual({ error: "Enter dollars and cents, like 85 or 85.50." });
    expect(parseBudgetDollars("1.234")).toEqual({ error: "Enter dollars and cents, like 85 or 85.50." });
    expect(parseBudgetDollars("-5")).toEqual({ error: "Enter dollars and cents, like 85 or 85.50." });
  });
});

describe("preferences and disclaimer validation", () => {
  it("rejects a cuisine that is both liked and avoided", () => {
    const errors = validateStep(
      "preferences",
      filledForm({ likedCuisines: ["thai", "greek"], avoidCuisines: ["thai"] }),
    );
    expect(errors.cuisines).toBe(`Pick each cuisine in only one list: ${CUISINE_LABELS.thai}.`);
  });

  it("requires the disclaimer to be acknowledged", () => {
    expect(validateStep("disclaimer", filledForm({ acknowledged: false })).acknowledged).toBeDefined();
    expect(validateStep("disclaimer", filledForm({ acknowledged: true }))).toEqual({});
  });

  it("reports the first invalid step, so a save can jump back to it", () => {
    const invalid = firstInvalidStep(filledForm({ zip: "123", acknowledged: false }));
    expect(invalid?.step).toBe("zip");
  });

  it("returns null when every step is valid", () => {
    expect(firstInvalidStep(filledForm({ acknowledged: true }))).toBeNull();
  });
});

describe("profile mapping", () => {
  it("prefills the form from a saved profile, showing the budget in dollars", () => {
    const form = formFromProfile(savedProfile);
    expect(form).toEqual({
      householdSize: 4,
      budgetDollars: "150.50",
      zip: "94103",
      diet: ["vegetarian"],
      allergies: ["peanut", "egg"],
      likedCuisines: ["thai"],
      avoidCuisines: ["other"],
      acknowledged: false,
    });
  });

  it("builds the PUT body in API units and keeps fields this flow does not edit", () => {
    const form = filledForm({
      householdSize: 3,
      budgetDollars: "125.50",
      zip: "10001",
      diet: ["halal"],
      allergies: ["sesame"],
      likedCuisines: ["indian"],
      avoidCuisines: ["french"],
      acknowledged: true,
    });

    expect(toProfileBody(form, savedProfile)).toEqual({
      household_size: 3,
      zip: "10001",
      weekly_budget_cents: 12550,
      diet: ["halal"],
      allergies: ["sesame"],
      cuisine_prefs: { liked: ["indian"], avoid: ["french"] },
      dislikes: savedProfile.dislikes,
      display_name: "Riley",
      max_cook_minutes: 40,
      units: "metric",
    });
  });

  it("uses API defaults for a new user", () => {
    const body = toProfileBody(filledForm({ acknowledged: true }), null);
    expect(body).toMatchObject({
      household_size: 2,
      weekly_budget_cents: 8500,
      dislikes: [],
      display_name: null,
      max_cook_minutes: null,
      units: "imperial",
    });
  });

  it("refuses to build a body from an invalid budget", () => {
    expect(() => toProfileBody(filledForm({ budgetDollars: "" }), null)).toThrow();
  });
});
