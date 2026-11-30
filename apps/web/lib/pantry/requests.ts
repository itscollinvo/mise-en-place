import type { components } from "@mise/api-client";

import { createApiClient } from "@/lib/api-client";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";

export type PantryItem = components["schemas"]["PantryItemOut"];
export type PantryList = components["schemas"]["PantryList"];
export type PantryAmount = Pick<PantryItem, "quantity" | "unit">;
export type CatalogIngredient = { id: string; name: string; is_staple: boolean };
export type PantryChange =
  | { kind: "add"; ingredientId: string; amount: PantryAmount }
  | { kind: "edit"; id: string; amount: Partial<PantryAmount> }
  | { kind: "remove"; id: string };

export class PantryChangeError extends Error {}

export async function listPantry(cursor: string | undefined, signal: AbortSignal): Promise<PantryList> {
  const { data } = await createApiClient().GET("/v1/pantry", {
    params: { query: { cursor } },
    signal,
  });
  if (!data) throw new Error("Could not load your pantry.");
  return data;
}

export async function changePantry(change: PantryChange) {
  const client = createApiClient();
  if (change.kind === "add") {
    const { response } = await client.POST("/v1/pantry", {
      body: { ingredient_id: change.ingredientId, ...change.amount },
    });
    if (response.status === 409) throw new PantryChangeError("This ingredient is already in your pantry.");
    if (response.status === 404) throw new PantryChangeError("This ingredient is no longer in the catalog.");
    if (!response.ok) throw new PantryChangeError("Could not add this ingredient. Try again.");
    return;
  }

  const params = { path: { item_id: change.id } };
  const { response } = change.kind === "edit"
    ? await client.PATCH("/v1/pantry/{item_id}", { params, body: change.amount })
    : await client.DELETE("/v1/pantry/{item_id}", { params });
  if (response.status === 404) throw new PantryChangeError("This item is no longer in your pantry.");
  if (!response.ok) {
    throw new PantryChangeError(
      change.kind === "edit" ? "Could not save this item. Try again." : "Could not remove this item. Try again.",
    );
  }
}

// Pantry writes use the API. The catalog is readable by authenticated users
// under its existing RLS policy and has no ingredient picker endpoint yet.
export async function listCatalog(search: string, signal: AbortSignal): Promise<CatalogIngredient[]> {
  const catalog = createSupabaseBrowserClient().from("ingredients").select("id,name,is_staple");
  const pattern = search.replace(/[\\%_*]/g, "\\$&");
  const query = search ? catalog.ilike("name", `%${pattern}%`) : catalog.eq("is_staple", true);
  const { data, error } = await query.order("name").limit(search ? 20 : 12).abortSignal(signal);
  if (error) throw new Error("Could not load ingredients.");
  return (data as CatalogIngredient[] | null) ?? [];
}
