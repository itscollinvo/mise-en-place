import { describe, expect, it } from "vitest";

import {
  LIBRARY_PAGE_SIZE,
  QUERY_MAX_LENGTH,
  buildRecipeListQuery,
  cuisineLabel,
  parseFilters,
  toSearchParams,
} from "@/lib/library/filters";

const params = (init: Record<string, string>) => new URLSearchParams(init);

describe("parseFilters", () => {
  it("reads q, cuisine, and source from the URL", () => {
    expect(parseFilters(params({ q: " soup ", cuisine: "thai", source: "ai" }))).toEqual({
      q: "soup",
      cuisine: "thai",
      source: "ai",
    });
  });

  it("drops cuisine and source values the schema does not list", () => {
    expect(parseFilters(params({ cuisine: "atlantis", source: "tiktok" }))).toEqual({
      q: "",
      cuisine: null,
      source: null,
    });
  });

  it("caps q at the API limit", () => {
    expect(parseFilters(params({ q: "x".repeat(500) })).q).toHaveLength(QUERY_MAX_LENGTH);
  });
});

describe("toSearchParams", () => {
  it("leaves out empty filters", () => {
    expect(toSearchParams({ q: "", cuisine: null, source: null }).toString()).toBe("");
  });

  it("round-trips through parseFilters", () => {
    const filters = { q: "miso", cuisine: "japanese" as const, source: "video" as const };
    expect(parseFilters(toSearchParams(filters))).toEqual(filters);
  });
});

describe("buildRecipeListQuery", () => {
  it("sends only the page size when nothing is set", () => {
    expect(buildRecipeListQuery({ q: "", cuisine: null, source: null })).toEqual({
      limit: LIBRARY_PAGE_SIZE,
    });
  });

  it("maps filters to the API parameter names and adds the cursor", () => {
    expect(
      buildRecipeListQuery({ q: "pie", cuisine: "american", source: "url" }, "abc"),
    ).toEqual({ limit: 20, q: "pie", cuisine: "american", source_type: "url", cursor: "abc" });
  });
});

describe("cuisineLabel", () => {
  it("uses the schema label for known cuisines and the raw text otherwise", () => {
    expect(cuisineLabel("cajun_creole")).toBe("Cajun and Creole");
    expect(cuisineLabel("Thai")).toBe("Thai");
    expect(cuisineLabel("Nordic")).toBe("Nordic");
  });
});
