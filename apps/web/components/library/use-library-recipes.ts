"use client";

import { useInfiniteQuery } from "@tanstack/react-query";

import { createApiClient } from "@/lib/api-client";
import { buildRecipeListQuery, type LibraryFilters } from "@/lib/library/filters";

/**
 * Pages through GET /v1/recipes. Each page's next_cursor feeds the next request.
 * The query key holds the filters, so a filter change starts a fresh list.
 */
export function useLibraryRecipes(filters: LibraryFilters) {
  return useInfiniteQuery({
    queryKey: ["library", "recipes", filters.q, filters.cuisine, filters.source],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) => {
      const { data, error } = await createApiClient().GET("/v1/recipes", {
        params: { query: buildRecipeListQuery(filters, pageParam) },
      });
      if (error || !data) {
        throw new Error("Could not load recipes.");
      }
      return data;
    },
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}
