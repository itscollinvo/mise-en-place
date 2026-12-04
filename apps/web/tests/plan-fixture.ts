import type { PlanMeal, PlanOut, PlanSummary } from "@/lib/plan/requests";

export const WEEK_START = "2026-12-07"; // a Monday

export function summary(overrides: Partial<PlanSummary> = {}): PlanSummary {
  return {
    id: "plan-1",
    week_start: WEEK_START,
    status: "ready",
    budget_cents: 10000,
    total_est_cents: 8750,
    solver: "cpsat",
    relaxed_constraints: [],
    explanation: "This week lands about $12.50 under budget with four cuisines.",
    notes_source: "llm",
    variety_score: 0.8,
    infeasible_reason: null,
    min_feasible_budget_cents: null,
    feasible_budget_cents: null,
    error_code: null,
    error: null,
    created_at: "2026-12-06T10:00:00Z",
    updated_at: "2026-12-06T10:00:30Z",
    ...overrides,
  };
}

export function meal(day: number, overrides: Partial<PlanMeal> = {}): PlanMeal {
  return {
    id: `meal-${day}`,
    day,
    slot: "dinner",
    recipe_id: `recipe-${day}`,
    title: `Dinner ${day}`,
    cuisine: "Thai",
    source_type: "manual",
    image_path: null,
    cook_minutes: 30,
    servings: 2,
    is_leftover_of: null,
    leftover_from_day: null,
    transformation_note: null,
    est_cost_cents: 1200,
    locked: false,
    ...overrides,
  };
}

/** Seven dinners: Monday roast chicken feeds Tuesday's tacos, Thursday is AI-suggested. */
export function weekMeals(): PlanMeal[] {
  return [
    meal(0, { title: "Roast chicken", recipe_id: "recipe-chicken", cuisine: "American" }),
    meal(1, {
      title: "Chicken tinga tacos",
      leftover_from_day: 0,
      is_leftover_of: "recipe-chicken",
      transformation_note: "Shred the chicken and simmer it in chipotle tomato sauce.",
      est_cost_cents: 600,
    }),
    meal(2, { title: "Pad see ew" }),
    meal(3, { title: "Lemon orzo", source_type: "ai", cook_minutes: null, servings: 1 }),
    meal(4, { title: "Veggie curry", est_cost_cents: null, locked: true }),
    meal(5, { title: "Pizza night" }),
    meal(6, { title: "Miso soup", recipe_id: "recipe-miso" }),
  ];
}

export function plan(overrides: Partial<PlanOut> = {}): PlanOut {
  return { ...summary(), meals: weekMeals(), ...overrides };
}
