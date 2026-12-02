// Library list model: URL <-> filter mapping and the GET /v1/recipes query. No React
// imports, so it is unit-testable. Enum values come from the generated client.

import type { components, operations } from "@mise/api-client";

import { CUISINE_OPTIONS, type Cuisine } from "@/lib/onboarding/profile-form";

export type RecipeSource = components["schemas"]["RecipeSummary"]["source_type"];
export type RecipeListQuery = NonNullable<operations["listRecipes"]["parameters"]["query"]>;

/** Page size sent to the API (its default is 20, max 100). */
export const LIBRARY_PAGE_SIZE = 20;

// Limits mirror apps/api/src/mise/routers/recipes.py (list_recipes).
export const QUERY_MAX_LENGTH = 100;

export const SOURCE_LABELS: Record<RecipeSource, string> = {
  video: "Video",
  url: "Link",
  manual: "Manual",
  ai: "AI suggestion",
};

export const SOURCE_OPTIONS = Object.keys(SOURCE_LABELS) as RecipeSource[];

export interface LibraryFilters {
  q: string;
  cuisine: Cuisine | null;
  source: RecipeSource | null;
}

export const NO_FILTERS: LibraryFilters = { q: "", cuisine: null, source: null };

const CUISINE_VALUES = new Set<string>(CUISINE_OPTIONS.map((o) => o.value));
const SOURCE_VALUES = new Set<string>(SOURCE_OPTIONS);

/** Reads filters from URL search params. Unknown cuisine or source values are dropped. */
export function parseFilters(params: { get(name: string): string | null }): LibraryFilters {
  const q = (params.get("q") ?? "").trim().slice(0, QUERY_MAX_LENGTH);
  const cuisine = params.get("cuisine");
  const source = params.get("source");
  return {
    q,
    cuisine: cuisine && CUISINE_VALUES.has(cuisine) ? (cuisine as Cuisine) : null,
    source: source && SOURCE_VALUES.has(source) ? (source as RecipeSource) : null,
  };
}

/** Search params for the filters. Empty filters are left out so the URL stays short. */
export function toSearchParams(filters: LibraryFilters): URLSearchParams {
  const params = new URLSearchParams();
  const q = filters.q.trim();
  if (q) params.set("q", q);
  if (filters.cuisine) params.set("cuisine", filters.cuisine);
  if (filters.source) params.set("source", filters.source);
  return params;
}

export function hasActiveFilters(filters: LibraryFilters): boolean {
  return Boolean(filters.q || filters.cuisine || filters.source);
}

/** The GET /v1/recipes query for one page. Keys with no value are omitted. */
export function buildRecipeListQuery(filters: LibraryFilters, cursor?: string): RecipeListQuery {
  const query: RecipeListQuery = { limit: LIBRARY_PAGE_SIZE };
  if (filters.q.trim()) query.q = filters.q.trim();
  if (filters.cuisine) query.cuisine = filters.cuisine;
  if (filters.source) query.source_type = filters.source;
  if (cursor) query.cursor = cursor;
  return query;
}

/** Display label for a recipe's stored cuisine (free text in the API). */
export function cuisineLabel(raw: string): string {
  const match = CUISINE_OPTIONS.find((o) => o.value === raw.trim().toLowerCase());
  return match ? match.label : raw;
}
