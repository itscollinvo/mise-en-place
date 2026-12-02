import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { components } from "@mise/api-client";

import { LibraryView } from "@/components/library/library-view";

type RecipeSummary = components["schemas"]["RecipeSummary"];
type RecipeList = components["schemas"]["RecipeList"];

const { createApiClient } = vi.hoisted(() => ({ createApiClient: vi.fn() }));
vi.mock("@/lib/api-client", () => ({ createApiClient }));

// A fake URL bar: router.replace updates it and notifies useSearchParams subscribers.
const nav = vi.hoisted(() => ({
  search: "",
  listeners: new Set<() => void>(),
}));
vi.mock("next/navigation", async () => {
  const React = await import("react");
  return {
    usePathname: () => "/library",
    useRouter: () => ({
      replace: (url: string) => {
        const at = url.indexOf("?");
        nav.search = at >= 0 ? url.slice(at + 1) : "";
        nav.listeners.forEach((listen) => listen());
      },
    }),
    useSearchParams: () => {
      const search = React.useSyncExternalStore(
        (listen) => {
          nav.listeners.add(listen);
          return () => nav.listeners.delete(listen);
        },
        () => nav.search,
      );
      return React.useMemo(() => new URLSearchParams(search), [search]);
    },
  };
});

function recipe(id: string, overrides: Partial<RecipeSummary> = {}): RecipeSummary {
  return {
    id,
    title: `Recipe ${id}`,
    source_type: "manual",
    servings: 4,
    cuisine: "thai",
    cook_minutes: 25,
    image_path: null,
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-02T00:00:00Z",
    ...overrides,
  };
}

const ok = (data: RecipeList) => ({ data, response: { status: 200 } });

function renderView() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <LibraryView />
    </QueryClientProvider>,
  );
}

/** The params of the most recent GET /v1/recipes call. */
function lastQuery(GET: ReturnType<typeof vi.fn>) {
  const [, init] = GET.mock.lastCall as [string, { params: { query: unknown } }];
  return init.params.query;
}

describe("LibraryView", () => {
  let GET: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    nav.search = "";
    nav.listeners.clear();
    createApiClient.mockReset();
    GET = vi.fn().mockResolvedValue(ok({ items: [], next_cursor: null }));
    createApiClient.mockReturnValue({ GET });
  });

  afterEach(() => {
    cleanup();
  });

  it("renders the items from the client", async () => {
    GET.mockResolvedValue(
      ok({
        items: [
          recipe("a", { title: "Miso soup", source_type: "video", cuisine: "japanese", servings: 2 }),
          recipe("b", { title: "Chicken tinga", source_type: "ai", cuisine: null, servings: null }),
        ],
        next_cursor: null,
      }),
    );

    renderView();

    const soup = await screen.findByRole("link", { name: /Miso soup/ });
    expect(soup.getAttribute("href")).toBe("/recipes/a");
    expect(within(soup).getByText("Video")).toBeDefined();
    expect(within(soup).getByText(/Japanese/)).toBeDefined();
    expect(within(soup).getByText(/Serves 2/)).toBeDefined();

    const tinga = screen.getByRole("link", { name: /Chicken tinga/ });
    expect(within(tinga).getByText("AI suggestion")).toBeDefined();
    expect(within(tinga).getByText(/No cuisine/)).toBeDefined();
    expect(within(tinga).getByText(/Servings not set/)).toBeDefined();

    expect(GET).toHaveBeenCalledWith("/v1/recipes", { params: { query: { limit: 20 } } });
  });

  it("sends the name search to the API and keeps it in the URL", async () => {
    renderView();
    await screen.findByText("No recipes yet.");

    fireEvent.change(screen.getByRole("searchbox", { name: "Search recipes by name" }), {
      target: { value: "  pasta " },
    });

    await waitFor(() => expect(lastQuery(GET)).toEqual({ limit: 20, q: "pasta" }));
    expect(nav.search).toBe("q=pasta");
  });

  it("starts with the name search from the URL", async () => {
    nav.search = "q=soup";

    renderView();

    expect((screen.getByRole("searchbox", { name: "Search recipes by name" }) as HTMLInputElement).value).toBe("soup");
    await waitFor(() => expect(lastQuery(GET)).toEqual({ limit: 20, q: "soup" }));
  });

  it("sends the cuisine filter and clears it with All", async () => {
    renderView();
    await screen.findByText("No recipes yet.");

    // Thai is past the collapsed cuisine chips, so open the full list first.
    fireEvent.click(screen.getByRole("button", { name: "More cuisines" }));
    fireEvent.click(screen.getByRole("button", { name: "Thai" }));
    await waitFor(() => expect(lastQuery(GET)).toEqual({ limit: 20, cuisine: "thai" }));
    expect(nav.search).toBe("cuisine=thai");
    expect(screen.getByRole("button", { name: "Thai" }).getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(within(screen.getByRole("group", { name: "Cuisine" })).getByRole("button", { name: "All" }));
    await waitFor(() => expect(lastQuery(GET)).toEqual({ limit: 20 }));
    expect(nav.search).toBe("");
  });

  it("sends the source filter", async () => {
    renderView();
    await screen.findByText("No recipes yet.");

    fireEvent.click(screen.getByRole("button", { name: "Video" }));

    await waitFor(() => expect(lastQuery(GET)).toEqual({ limit: 20, source_type: "video" }));
  });

  it("loads the next page with next_cursor and stops when there is none", async () => {
    GET.mockImplementation(async (_path: string, init: { params: { query: { cursor?: string } } }) => {
      if (init.params.query.cursor === "cursor-2") {
        return ok({ items: [recipe("c", { title: "Second page dish" })], next_cursor: null });
      }
      return ok({ items: [recipe("a", { title: "First page dish" })], next_cursor: "cursor-2" });
    });

    renderView();
    await screen.findByRole("link", { name: /First page dish/ });

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));

    await screen.findByRole("link", { name: /Second page dish/ });
    expect(GET).toHaveBeenLastCalledWith("/v1/recipes", {
      params: { query: { limit: 20, cursor: "cursor-2" } },
    });
    expect(screen.getByRole("link", { name: /First page dish/ })).toBeDefined();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("shows the empty state when there are no recipes", async () => {
    renderView();

    expect(await screen.findByText("No recipes yet.")).toBeDefined();
    expect(screen.queryByText("No recipes match.")).toBeNull();
  });

  it("shows the no-results state for an active search, with a way to clear it", async () => {
    nav.search = "q=zzz";

    renderView();

    expect(await screen.findByText("No recipes match.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(lastQuery(GET)).toEqual({ limit: 20 }));
    expect(await screen.findByText("No recipes yet.")).toBeDefined();
  });

  it("shows an error with a retry that refetches", async () => {
    GET.mockResolvedValueOnce({ error: { detail: "boom" }, response: { status: 500 } });

    renderView();

    expect(await screen.findByText("Could not load your recipes.")).toBeDefined();
    GET.mockResolvedValueOnce(ok({ items: [recipe("a", { title: "Back again" })], next_cursor: null }));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("link", { name: /Back again/ })).toBeDefined();
  });

  it("shows a loading skeleton while the first page is pending", () => {
    GET.mockReturnValue(new Promise(() => {}));

    renderView();

    expect(screen.getByRole("status").textContent).toContain("Loading recipes");
  });
});
