import type { RecipeOut } from "@/lib/recipes/recipe-form";

export const RECIPE_ID = "11111111-1111-4111-8111-111111111111";

/** A saved recipe as GET /v1/recipes/{id} returns it. Shared by the model and screen tests. */
export function makeRecipe(overrides: Partial<RecipeOut> = {}): RecipeOut {
  return {
    id: RECIPE_ID,
    title: "Lemon chicken",
    source_type: "url",
    source_url: "https://example.com/lemon-chicken",
    platform: "web",
    author_handle: "chefsam",
    servings: 4,
    cuisine: "greek",
    flavor_tags: ["lemony"],
    texture_tags: ["crispy"],
    cook_minutes: 30,
    yields_leftovers: false,
    leftover_servings: null,
    leftover_base_tag: null,
    consumes_leftover_tag: null,
    image_path: null,
    extraction_confidence: null,
    notes: null,
    est_cost_cents: 1250,
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
    ingredients: [
      {
        id: "aaaaaaaa-0000-4000-8000-000000000001",
        position: 0,
        raw_text: "2 chicken thighs",
        qty: 2,
        unit: "each",
        prep_note: null,
        optional: false,
        ingredient_id: "bbbbbbbb-0000-4000-8000-000000000001",
        canonical_name: "chicken thigh",
        match_status: "matched",
      },
      {
        id: "aaaaaaaa-0000-4000-8000-000000000002",
        position: 1,
        raw_text: "1 tsp salt",
        qty: 1,
        unit: "tsp",
        prep_note: "fine",
        optional: false,
        ingredient_id: null,
        canonical_name: null,
        match_status: "unmatched",
      },
      {
        id: "aaaaaaaa-0000-4000-8000-000000000003",
        position: 2,
        raw_text: "parsley",
        qty: null,
        unit: null,
        prep_note: "chopped",
        optional: true,
        ingredient_id: null,
        canonical_name: null,
        match_status: "unmatched",
      },
    ],
    steps: [
      { id: "cccccccc-0000-4000-8000-000000000001", position: 0, text: "Season the chicken.", timer_seconds: null },
      { id: "cccccccc-0000-4000-8000-000000000002", position: 1, text: "Roast for 25 minutes.", timer_seconds: 1500 },
    ],
    ...overrides,
  };
}
