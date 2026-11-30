// Recipe calls through the generated typed client. Each function throws RecipeRequestError on a
// non-2xx response or a network failure, so TanStack Query and the UI can branch on the status.

import type { createApiClient } from "@/lib/api-client";

import type { RecipeOut, RecipePatch } from "./recipe-form";

export type RecipeClient = ReturnType<typeof createApiClient>;

/** status is 0 when the request never got a response. */
export class RecipeRequestError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(`Recipe request failed with status ${status}`);
    this.name = "RecipeRequestError";
    this.status = status;
  }
}

/**
 * The API answers 404 for a recipe that is not the caller's. A malformed id in the path
 * (not a UUID) is a 422 from validation. Both mean "no such recipe" to this user.
 */
export function isRecipeNotFound(error: unknown): boolean {
  return error instanceof RecipeRequestError && (error.status === 404 || error.status === 422);
}

async function unwrap<T>(
  run: () => Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  let result: { data?: T; error?: unknown; response: Response };
  try {
    result = await run();
  } catch {
    throw new RecipeRequestError(0);
  }
  if (result.data === undefined) {
    throw new RecipeRequestError(result.response.status);
  }
  return result.data;
}

/** GET /v1/recipes/{id}. With `servings`, the API returns scaled quantities and saves nothing. */
export function getRecipe(client: RecipeClient, id: string, servings?: number): Promise<RecipeOut> {
  return unwrap(() =>
    client.GET("/v1/recipes/{recipe_id}", {
      params: {
        path: { recipe_id: id },
        ...(servings === undefined ? {} : { query: { servings } }),
      },
    }),
  );
}

/** PATCH /v1/recipes/{id}. Sends only the fields in `patch`. */
export function patchRecipe(client: RecipeClient, id: string, patch: RecipePatch): Promise<RecipeOut> {
  return unwrap(() =>
    client.PATCH("/v1/recipes/{recipe_id}", {
      params: { path: { recipe_id: id } },
      body: patch,
    }),
  );
}

/** DELETE /v1/recipes/{id}. 204 on success, 409 when a meal plan uses the recipe. */
export async function deleteRecipe(client: RecipeClient, id: string): Promise<void> {
  let response: Response;
  try {
    ({ response } = await client.DELETE("/v1/recipes/{recipe_id}", {
      params: { path: { recipe_id: id } },
    }));
  } catch {
    throw new RecipeRequestError(0);
  }
  if (!response.ok) {
    throw new RecipeRequestError(response.status);
  }
}
