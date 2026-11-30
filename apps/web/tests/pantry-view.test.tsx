import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { PantryView } from "@/components/pantry/pantry-view";
import type { PantryAmount, PantryItem } from "@/lib/pantry/requests";

const { createApiClient, createSupabaseBrowserClient } = vi.hoisted(() => ({
  createApiClient: vi.fn(),
  createSupabaseBrowserClient: vi.fn(),
}));
vi.mock("@/lib/api-client", () => ({ createApiClient }));
vi.mock("@/lib/supabase/client", () => ({ createSupabaseBrowserClient }));

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

it("loads catalog staples and saves pantry changes through the typed API", async () => {
  const salt = { id: "ingredient-1", name: "Salt", is_staple: true };
  const catalog = {
    select: vi.fn().mockReturnThis(),
    eq: vi.fn().mockReturnThis(),
    order: vi.fn().mockReturnThis(),
    limit: vi.fn().mockReturnThis(),
    abortSignal: vi.fn().mockResolvedValue({ data: [salt], error: null }),
  };
  const from = vi.fn().mockReturnValue(catalog);
  createSupabaseBrowserClient.mockReturnValue({ from });

  const baseItem: PantryItem = {
    id: "pantry-1",
    ingredient_id: salt.id,
    name: salt.name,
    is_staple: true,
    quantity: null,
    unit: null,
    updated_at: "2026-11-30T00:00:00Z",
  };
  let items: PantryItem[] = [];
  const GET = vi.fn(async () => ({ data: { items, next_cursor: null } }));
  const POST = vi.fn(async () => {
    items = [baseItem];
    return { response: { ok: true } };
  });
  const PATCH = vi.fn(async (_path: string, input: { body: Partial<PantryAmount> }) => {
    items = [{ ...baseItem, ...input.body }];
    return { response: { ok: true } };
  });
  const DELETE = vi.fn(async () => {
    items = [];
    return { response: { ok: true } };
  });
  createApiClient.mockReturnValue({ GET, POST, PATCH, DELETE });

  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <PantryView />
    </QueryClientProvider>,
  );

  await screen.findByText(/your pantry is empty/i);
  fireEvent.click(await screen.findByRole("button", { name: "Salt" }));
  const onHand = screen.getByRole("region", { name: "On hand" });
  await within(onHand).findByText("Added Salt.");
  expect(from).toHaveBeenCalledWith("ingredients");
  expect(catalog.eq).toHaveBeenCalledWith("is_staple", true);
  expect(POST).toHaveBeenCalledWith("/v1/pantry", {
    body: { ingredient_id: salt.id, quantity: null, unit: null },
  });
  expect(within(onHand).getByText("Staple")).toBeTruthy();

  fireEvent.click(within(onHand).getByRole("button", { name: "Edit Salt" }));
  fireEvent.change(within(onHand).getByRole("spinbutton", { name: "Quantity (optional)" }), {
    target: { value: "1.5" },
  });
  fireEvent.change(within(onHand).getByRole("textbox", { name: "Unit (optional)" }), {
    target: { value: "cups" },
  });
  fireEvent.click(within(onHand).getByRole("button", { name: "Save changes" }));
  await within(onHand).findByText("Updated Salt.");
  expect(PATCH).toHaveBeenCalledWith("/v1/pantry/{item_id}", {
    params: { path: { item_id: baseItem.id } },
    body: { quantity: 1.5, unit: "cups" },
  });

  fireEvent.click(within(onHand).getByRole("button", { name: "Remove Salt" }));
  fireEvent.click(within(onHand).getByRole("button", { name: "Confirm removal" }));
  await within(onHand).findByText("Removed Salt.");
  expect(DELETE).toHaveBeenCalledWith("/v1/pantry/{item_id}", {
    params: { path: { item_id: baseItem.id } },
  });
  expect(within(onHand).getByText(/your pantry is empty/i)).toBeTruthy();
});
