import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RECIPE_IN_MEAL_PLAN, RecipeScreen } from "@/components/recipes/recipe-screen";

import { RECIPE_ID, makeRecipe } from "./recipe-fixture";

const { createApiClient } = vi.hoisted(() => ({ createApiClient: vi.fn() }));
const { push } = vi.hoisted(() => ({ push: vi.fn() }));

vi.mock("@/lib/api-client", () => ({ createApiClient }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }) }));

const PATH = "/v1/recipes/{recipe_id}";

type Client = { GET: ReturnType<typeof vi.fn>; PATCH: ReturnType<typeof vi.fn>; DELETE: ReturnType<typeof vi.fn> };

function ok(data: unknown) {
  return { data, error: undefined, response: { status: 200, ok: true } };
}

function fail(status: number) {
  return { data: undefined, error: { error: { code: "x", message: "x" } }, response: { status, ok: false } };
}

function makeClient(): Client {
  const client: Client = { GET: vi.fn(), PATCH: vi.fn(), DELETE: vi.fn() };
  createApiClient.mockReturnValue(client);
  return client;
}

function renderScreen() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <RecipeScreen recipeId={RECIPE_ID} />
    </QueryClientProvider>,
  );
}

/** Waits for the saved recipe to load and returns its title heading. */
async function loaded(title = "Lemon chicken") {
  return screen.findByRole("heading", { level: 1, name: title });
}

describe("RecipeScreen", () => {
  let client: Client;

  beforeEach(() => {
    push.mockReset();
    client = makeClient();
    client.GET.mockResolvedValue(ok(makeRecipe()));
  });

  afterEach(() => {
    cleanup();
    createApiClient.mockReset();
  });

  it("renders the read view from the mocked client", async () => {
    renderScreen();
    await loaded();

    expect(client.GET).toHaveBeenCalledWith(PATH, { params: { path: { recipe_id: RECIPE_ID } } });
    expect(screen.getByText("Serves 4")).toBeTruthy();
    expect(screen.getByText("Matched")).toBeTruthy();
    expect(screen.getAllByText("Unmatched")).toHaveLength(2);
    expect(screen.getByText("Optional")).toBeTruthy();
    expect(screen.getByText("Season the chicken.")).toBeTruthy();
    expect(screen.getByText("Roast for 25 minutes.")).toBeTruthy();
    expect(screen.getByText("lemony")).toBeTruthy();
    expect(screen.getByText("crispy")).toBeTruthy();
    expect(screen.getByText("Created by chefsam on the web")).toBeTruthy();
    expect(screen.getByRole("link", { name: "View the original" }).getAttribute("href")).toBe(
      "https://example.com/lemon-chicken",
    );
  });

  it("the servings stepper calls GET with the servings param and shows scaled quantities", async () => {
    renderScreen();
    await loaded();

    // What the API returns for ?servings=5: the same recipe with scaled quantities.
    const scaled = makeRecipe({ servings: 5, scaled_from_servings: 4 });
    scaled.ingredients[0]!.qty = 2.5;
    client.GET.mockResolvedValueOnce(ok(scaled));
    fireEvent.click(screen.getByRole("button", { name: "Increase servings" }));

    await waitFor(() =>
      expect(client.GET).toHaveBeenLastCalledWith(PATH, {
        params: { path: { recipe_id: RECIPE_ID }, query: { servings: 5 } },
      }),
    );
    // 2 thighs scaled from 4 servings to 5 is 2.5, shown as 2 1/2.
    expect(await screen.findByText(/^2 1\/2 each/)).toBeTruthy();
    // The scaled view is read only: nothing is saved.
    expect(client.PATCH).not.toHaveBeenCalled();
  });

  it("blocks save for a quantity of -1 and does not call PATCH", async () => {
    renderScreen();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));

    fireEvent.change(screen.getAllByLabelText("Quantity")[0]!, { target: { value: "-1" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Quantity cannot be negative.")).toBeTruthy();
    expect(client.PATCH).not.toHaveBeenCalled();
  });

  it("blocks save for 4 decimal places and does not call PATCH", async () => {
    renderScreen();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));

    fireEvent.change(screen.getAllByLabelText("Quantity")[0]!, { target: { value: "1.2345" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("Use at most 3 decimal places.")).toBeTruthy();
    expect(client.PATCH).not.toHaveBeenCalled();
  });

  it("PATCH sends only the changed field", async () => {
    client.PATCH.mockResolvedValue(ok(makeRecipe({ title: "Lemon roast chicken" })));
    renderScreen();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));

    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Lemon roast chicken" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(client.PATCH).toHaveBeenCalledWith(PATH, {
        params: { path: { recipe_id: RECIPE_ID } },
        body: { title: "Lemon roast chicken" },
      }),
    );
    expect(await loaded("Lemon roast chicken")).toBeTruthy();
  });

  it("sends the full ingredient list with ids when a line changes, and no other fields", async () => {
    client.PATCH.mockResolvedValue(ok(makeRecipe()));
    renderScreen();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));

    fireEvent.change(screen.getAllByLabelText("Ingredient line")[1]!, {
      target: { value: "1/2 tsp salt" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(client.PATCH).toHaveBeenCalledTimes(1));
    const [, options] = client.PATCH.mock.calls[0]!;
    expect(Object.keys(options.body)).toEqual(["ingredients"]);
    expect(options.body.ingredients).toHaveLength(3);
    expect(options.body.ingredients[0].id).toBe("aaaaaaaa-0000-4000-8000-000000000001");
    expect(options.body.ingredients[1].raw_text).toBe("1/2 tsp salt");
  });

  it("keeps the user's edits and shows an error when save fails", async () => {
    client.PATCH.mockResolvedValue(fail(500));
    renderScreen();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));

    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Unsaved title" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText(/We could not save your changes/)).toBeTruthy();
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Unsaved title");
  });

  it("shows a saving state while PATCH is in flight", async () => {
    let finish: (value: unknown) => void = () => undefined;
    client.PATCH.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    renderScreen();
    await loaded();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "New" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    const saving = (await screen.findByRole("button", { name: "Saving..." })) as HTMLButtonElement;
    expect(saving.disabled).toBe(true);
    finish(ok(makeRecipe({ title: "New" })));
    expect(await loaded("New")).toBeTruthy();
  });

  it("shows 'Recipe not found.' with a library link for a 404, and does not retry", async () => {
    client.GET.mockReset();
    client.GET.mockResolvedValue(fail(404));
    renderScreen();

    expect(await screen.findByText("Recipe not found.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Back to library" }).getAttribute("href")).toBe("/library");
    expect(client.GET).toHaveBeenCalledTimes(1);
  });

  it("delete asks for confirmation before calling DELETE", async () => {
    client.DELETE.mockResolvedValue({ data: undefined, error: undefined, response: { status: 204, ok: true } });
    renderScreen();
    await loaded();

    fireEvent.click(screen.getByRole("button", { name: "Delete recipe" }));
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByText("Delete this recipe?")).toBeTruthy();
    expect(client.DELETE).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(client.DELETE).not.toHaveBeenCalled();
  });

  it("confirmed delete calls DELETE and returns to the library", async () => {
    client.DELETE.mockResolvedValue({ data: undefined, error: undefined, response: { status: 204, ok: true } });
    renderScreen();
    await loaded();

    fireEvent.click(screen.getByRole("button", { name: "Delete recipe" }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, delete" }));

    await waitFor(() => expect(push).toHaveBeenCalledWith("/library"));
    expect(client.DELETE).toHaveBeenCalledWith(PATH, { params: { path: { recipe_id: RECIPE_ID } } });
  });

  it("shows the meal plan message on a 409 and stays on the page", async () => {
    client.DELETE.mockResolvedValue(fail(409));
    renderScreen();
    await loaded();

    fireEvent.click(screen.getByRole("button", { name: "Delete recipe" }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, delete" }));

    expect(await screen.findByText(RECIPE_IN_MEAL_PLAN)).toBeTruthy();
    expect(RECIPE_IN_MEAL_PLAN).toBe("This recipe is in a meal plan. Remove it from the plan first.");
    expect(push).not.toHaveBeenCalled();
  });
});
