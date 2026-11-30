// Onboarding form model: option lists, validation, and the mapping to and from
// the API profile. No React and no Next runtime imports, so it is unit-testable.
//
// Value types come from the generated client (packages/api-client), so an enum
// change in apps/api shows up as a type error here, not as a silent mismatch.

import type { components } from "@mise/api-client";

type ProfileIn = components["schemas"]["ProfileIn"];
type ProfileOut = components["schemas"]["ProfileOut"];

export type Diet = NonNullable<ProfileIn["diet"]>[number];
export type Allergen = NonNullable<ProfileIn["allergies"]>[number];
export type Cuisine = NonNullable<NonNullable<ProfileIn["cuisine_prefs"]>["liked"]>[number];

/** Shown verbatim on the last step (docs/SSD.md section 6, docs/PRD.md US-3). */
export const ALLERGY_DISCLAIMER = "Allergy filtering depends on extracted ingredients. Always verify labels.";

// Limits mirror apps/api/src/mise/schemas/profile.py.
export const HOUSEHOLD_MIN = 1;
export const HOUSEHOLD_MAX = 12;
export const BUDGET_MIN_CENTS = 1; // API: gt=0
export const BUDGET_MAX_CENTS = 10_000_000; // API: le=10_000_000
export const DEFAULT_BUDGET_CENTS = 10_000;

// Labels are typed Records, so a value missing from the schema is a compile error.
export const DIET_LABELS: Record<Diet, string> = {
  vegetarian: "Vegetarian",
  pescatarian: "Pescatarian",
  halal: "Halal",
  kosher: "Kosher",
  gluten_free: "Gluten-free",
  dairy_free: "Dairy-free",
};

export const ALLERGEN_LABELS: Record<Allergen, string> = {
  peanut: "Peanuts",
  tree_nut: "Tree nuts",
  shellfish: "Shellfish",
  fish: "Fish",
  egg: "Egg",
  milk: "Milk",
  soy: "Soy",
  wheat: "Wheat",
  sesame: "Sesame",
};

export const CUISINE_LABELS: Record<Cuisine, string> = {
  american: "American",
  mexican: "Mexican",
  italian: "Italian",
  french: "French",
  spanish: "Spanish",
  greek: "Greek",
  mediterranean: "Mediterranean",
  middle_eastern: "Middle Eastern",
  turkish: "Turkish",
  moroccan: "Moroccan",
  ethiopian: "Ethiopian",
  west_african: "West African",
  indian: "Indian",
  pakistani: "Pakistani",
  thai: "Thai",
  vietnamese: "Vietnamese",
  chinese: "Chinese",
  japanese: "Japanese",
  korean: "Korean",
  filipino: "Filipino",
  indonesian: "Indonesian",
  malaysian: "Malaysian",
  caribbean: "Caribbean",
  brazilian: "Brazilian",
  peruvian: "Peruvian",
  cajun_creole: "Cajun and Creole",
  german: "German",
  british: "British",
  eastern_european: "Eastern European",
  other: "Other",
};

export interface Option<T extends string> {
  value: T;
  label: string;
}

function optionsFrom<T extends string>(labels: Record<T, string>): Option<T>[] {
  return (Object.keys(labels) as T[]).map((value) => ({ value, label: labels[value] }));
}

export const DIET_OPTIONS = optionsFrom(DIET_LABELS);
export const ALLERGEN_OPTIONS = optionsFrom(ALLERGEN_LABELS);
export const CUISINE_OPTIONS = optionsFrom(CUISINE_LABELS);

export const STEP_IDS = ["household", "zip", "diet", "preferences", "disclaimer"] as const;
export type StepId = (typeof STEP_IDS)[number];

/** Form state. Lives in React state only (never storage or logs). */
export interface OnboardingForm {
  householdSize: number;
  /** Dollars as typed, e.g. "85" or "85.50". Converted to cents on save. */
  budgetDollars: string;
  zip: string;
  diet: Diet[];
  allergies: Allergen[];
  likedCuisines: Cuisine[];
  avoidCuisines: Cuisine[];
  /** Explicit acknowledgement of ALLERGY_DISCLAIMER. Asked again on every save. */
  acknowledged: boolean;
}

export const BLANK_FORM: OnboardingForm = {
  householdSize: 2,
  budgetDollars: centsToDollarsInput(DEFAULT_BUDGET_CENTS),
  zip: "",
  diet: [],
  allergies: [],
  likedCuisines: [],
  avoidCuisines: [],
  acknowledged: false,
};

/** Errors keyed by the field that failed. */
export interface FieldErrors {
  householdSize?: string;
  budgetDollars?: string;
  zip?: string;
  cuisines?: string;
  acknowledged?: string;
}

export function centsToDollarsInput(cents: number): string {
  return (cents / 100).toFixed(2);
}

export function isValidZip(zip: string): boolean {
  return /^\d{5}$/.test(zip);
}

export function isValidHouseholdSize(size: number): boolean {
  return Number.isInteger(size) && size >= HOUSEHOLD_MIN && size <= HOUSEHOLD_MAX;
}

/** Parses a dollar amount typed by the user into integer cents, or returns the reason it is invalid. */
export function parseBudgetDollars(input: string): { cents: number } | { error: string } {
  const cleaned = input.trim().replace(/^\$/, "").replace(/,/g, "");
  if (cleaned === "") {
    return { error: "Enter your weekly dinner budget." };
  }
  if (!/^\d+(\.\d{1,2})?$/.test(cleaned)) {
    return { error: "Enter dollars and cents, like 85 or 85.50." };
  }
  const cents = Math.round(Number(cleaned) * 100);
  if (cents < BUDGET_MIN_CENTS) {
    return { error: "The budget must be at least $0.01." };
  }
  if (cents > BUDGET_MAX_CENTS) {
    return { error: "The budget must be $100,000 or less." };
  }
  return { cents };
}

export function hasErrors(errors: FieldErrors): boolean {
  return Object.values(errors).some((message) => message !== undefined);
}

/** Validates one step. Returns an empty object when the step is valid. */
export function validateStep(step: StepId, form: OnboardingForm): FieldErrors {
  switch (step) {
    case "household": {
      const errors: FieldErrors = {};
      if (!isValidHouseholdSize(form.householdSize)) {
        errors.householdSize = `Household size must be between ${HOUSEHOLD_MIN} and ${HOUSEHOLD_MAX}.`;
      }
      const budget = parseBudgetDollars(form.budgetDollars);
      if ("error" in budget) {
        errors.budgetDollars = budget.error;
      }
      return errors;
    }
    case "zip":
      return isValidZip(form.zip) ? {} : { zip: "Enter a 5-digit ZIP code." };
    case "diet":
      return {};
    case "preferences": {
      const both = form.likedCuisines.filter((cuisine) => form.avoidCuisines.includes(cuisine));
      if (both.length === 0) {
        return {};
      }
      const names = both.map((cuisine) => CUISINE_LABELS[cuisine]).join(", ");
      return { cuisines: `Pick each cuisine in only one list: ${names}.` };
    }
    case "disclaimer":
      return form.acknowledged
        ? {}
        : { acknowledged: "Confirm that you will verify labels before saving." };
  }
}

/** The first step with an error, or null when every step is valid. */
export function firstInvalidStep(form: OnboardingForm): { step: StepId; errors: FieldErrors } | null {
  for (const step of STEP_IDS) {
    const errors = validateStep(step, form);
    if (hasErrors(errors)) {
      return { step, errors };
    }
  }
  return null;
}

/** Form state from a saved profile. Used only for prefill. */
export function formFromProfile(profile: ProfileOut): OnboardingForm {
  return {
    householdSize: profile.household_size,
    budgetDollars: centsToDollarsInput(profile.weekly_budget_cents ?? DEFAULT_BUDGET_CENTS),
    zip: profile.zip ?? "",
    diet: profile.diet ?? [],
    allergies: profile.allergies ?? [],
    likedCuisines: profile.cuisine_prefs?.liked ?? [],
    avoidCuisines: profile.cuisine_prefs?.avoid ?? [],
    acknowledged: false,
  };
}

/**
 * The PUT body. The API replaces the whole profile, so fields this flow does not
 * edit (ingredient dislikes, display name, cook time, units) are copied from the
 * saved profile so that saving onboarding does not erase them.
 */
export function toProfileBody(form: OnboardingForm, existing: ProfileOut | null): ProfileIn {
  const budget = parseBudgetDollars(form.budgetDollars);
  if (!("cents" in budget)) {
    throw new Error("toProfileBody called with an invalid budget; validate the form first.");
  }
  return {
    household_size: form.householdSize,
    zip: form.zip,
    weekly_budget_cents: budget.cents,
    diet: form.diet,
    allergies: form.allergies,
    cuisine_prefs: { liked: form.likedCuisines, avoid: form.avoidCuisines },
    dislikes: existing?.dislikes ?? [],
    display_name: existing?.display_name ?? null,
    max_cook_minutes: existing?.max_cook_minutes ?? null,
    units: existing?.units ?? "imperial",
  };
}
