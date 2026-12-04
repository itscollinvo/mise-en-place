import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PlanView } from "@/components/plan/plan-view";
import type { PlanOut, PlanSummary } from "@/lib/plan/requests";

import { meal, plan, summary, WEEK_START } from "./plan-fixture";

const { createApiClient } = vi.hoisted(() => ({ createApiClient: vi.fn() }));
vi.mock("@/lib/api-client", () => ({ createApiClient }));

type Detail = PlanOut | Error | ((call: number) => PlanOut);

/** A fake API: the list answer plus per-plan detail answers (each may vary by call). */
function fakeApi(list: PlanSummary[] | Error, details: Record<string, Detail> = {}) {
  const calls: Record<string, number> = {};
  const GET = vi.fn(async (path: string, init: { params: { path?: { plan_id: string } } }) => {
    if (path === "/v1/plans") {
      if (list instanceof Error) throw list;
      return { data: list };
    }
    const id = init.params.path!.plan_id;
    calls[id] = (calls[id] ?? 0) + 1;
    const answer = details[id];
    if (answer instanceof Error) throw answer;
    if (!answer) return { data: undefined };
    return { data: typeof answer === "function" ? answer(calls[id]!) : answer };
  });
  createApiClient.mockReturnValue({ GET });
  return GET;
}

function renderView(props: Parameters<typeof PlanView>[0] = {}) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <PlanView {...props} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  // Wednesday 2026-12-09, local time. Only Date is faked so timers and promises stay real.
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 11, 9, 12));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.resetAllMocks();
});

describe("request selection", () => {
  it("lists plans for this local Monday, then reads the chosen plan by ID", async () => {
    const GET = fakeApi(
      [
        summary({ id: "newer-ready", status: "ready", created_at: "2026-12-06T12:00:00Z" }),
        summary({ id: "the-active", status: "active", created_at: "2026-12-05T12:00:00Z" }),
        summary({ id: "newest-failed", status: "failed", created_at: "2026-12-07T12:00:00Z" }),
      ],
      { "the-active": plan({ id: "the-active", status: "active" }) },
    );
    renderView();

    await screen.findByRole("heading", { name: "Week of Dec 7 – Dec 13" });
    expect(GET.mock.calls[0]).toEqual([
      "/v1/plans",
      expect.objectContaining({ params: { query: { week_start: WEEK_START } } }),
    ]);
    expect(GET.mock.calls[1]).toEqual([
      "/v1/plans/{plan_id}",
      expect.objectContaining({ params: { path: { plan_id: "the-active" } } }),
    ]);
    expect(GET).toHaveBeenCalledTimes(2);
  });

  it("falls back to the newest ready plan when none is active", async () => {
    const GET = fakeApi(
      [
        summary({ id: "old-ready", created_at: "2026-12-01T00:00:00Z" }),
        summary({ id: "new-ready", created_at: "2026-12-05T00:00:00Z" }),
        summary({ id: "gen", status: "generating", created_at: "2026-12-06T00:00:00Z" }),
      ],
      { "new-ready": plan({ id: "new-ready" }) },
    );
    renderView();
    await screen.findByText("Roast chicken");
    expect(GET.mock.calls[1]?.[1]).toEqual(
      expect.objectContaining({ params: { path: { plan_id: "new-ready" } } }),
    );
  });
});

describe("states", () => {
  it("shows an empty state and makes no detail request when the week has no plan", async () => {
    const GET = fakeApi([]);
    renderView();
    await screen.findByRole("heading", { name: "No plan for this week yet" });
    expect(GET).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows an error with retry when the plan list fails", async () => {
    fakeApi(new Error("offline"));
    renderView();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toMatch(/could not load your plan/i);
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("retries a failed plan read", async () => {
    let fail = true;
    const GET = vi.fn(async (path: string) => {
      if (path === "/v1/plans") return { data: [summary()] };
      if (fail) throw new Error("offline");
      return { data: plan() };
    });
    createApiClient.mockReturnValue({ GET });
    renderView();
    await screen.findByRole("alert");
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("Roast chicken");
  });

  it("shows the failed state with the API's message", async () => {
    fakeApi([summary({ id: "f", status: "failed" })], {
      f: plan({
        id: "f",
        status: "failed",
        meals: [],
        error: "We couldn't build this plan. Try again.",
        error_code: "PLAN_FAILED",
      }),
    });
    renderView();
    await screen.findByRole("heading", { name: /couldn't build this plan/i });
    expect(screen.getByRole("alert").textContent).toBe("We couldn't build this plan. Try again.");
    expect(screen.queryByRole("list", { name: "Dinners by day" })).toBeNull();
  });

  it("explains an over-budget infeasible plan with the shortfall", async () => {
    fakeApi([summary({ id: "i", status: "infeasible" })], {
      i: plan({
        id: "i",
        status: "infeasible",
        meals: [],
        total_est_cents: null,
        budget_cents: 4000,
        infeasible_reason: "over_budget",
        min_feasible_budget_cents: 5200,
        explanation: "The cheapest plan that meets your rules is $52. Raise your budget or loosen variety?",
      }),
    });
    renderView();
    await screen.findByRole("heading", { name: "Your budget is too low for this week" });
    expect(screen.getByText(/the cheapest plan that meets your rules is \$52/i)).toBeTruthy();
    expect(screen.getByText(/\$12 more than your budget/)).toBeTruthy();
  });

  it("points to the library and import when there are too few recipes", async () => {
    fakeApi([summary({ id: "i", status: "infeasible" })], {
      i: plan({
        id: "i",
        status: "infeasible",
        meals: [],
        infeasible_reason: "too_few_recipes",
        explanation: "Your library has 3 recipes that fit your rules; a week needs 7.",
      }),
    });
    renderView();
    await screen.findByRole("heading", { name: "Not enough recipes for a full week" });
    expect(screen.getByRole("link", { name: "Open your library" }).getAttribute("href")).toBe("/library");
    expect(screen.getByRole("link", { name: "import a recipe" }).getAttribute("href")).toBe("/import");
  });
});

describe("generating", () => {
  it("polls until the plan is ready, then shows the week", async () => {
    const GET = fakeApi([summary({ id: "g", status: "generating" })], {
      g: (call) => (call < 3 ? plan({ id: "g", status: "generating", meals: [] }) : plan({ id: "g" })),
    });
    renderView({ pollMs: 5, maxPolls: 20 });

    await screen.findByRole("heading", { name: "Building your plan" });
    await screen.findByText("Roast chicken");
    expect(screen.queryByRole("heading", { name: "Building your plan" })).toBeNull();
    // 1 list + 3 detail reads, and polling stops once the plan is ready.
    expect(GET).toHaveBeenCalledTimes(4);
    await new Promise((resolve) => setTimeout(resolve, 40));
    expect(GET).toHaveBeenCalledTimes(4);
  });

  it("stops polling after the limit and offers a manual check", async () => {
    let status: PlanOut["status"] = "generating";
    const GET = fakeApi([summary({ id: "g", status: "generating" })], {
      g: () => plan({ id: "g", status, ...(status === "generating" ? { meals: [] } : {}) }),
    });
    renderView({ pollMs: 5, maxPolls: 3 });

    await screen.findByRole("heading", { name: "Still building your plan" });
    expect(GET).toHaveBeenCalledTimes(4); // 1 list + 3 detail reads
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(GET).toHaveBeenCalledTimes(4);

    status = "ready";
    fireEvent.click(screen.getByRole("button", { name: "Check again" }));
    await screen.findByText("Roast chicken");
    expect(GET).toHaveBeenCalledTimes(5);
  });

  it("shows failure when a generating plan turns out to have failed", async () => {
    fakeApi([summary({ id: "g", status: "generating" })], {
      g: (call) =>
        call < 2
          ? plan({ id: "g", status: "generating", meals: [] })
          : plan({ id: "g", status: "failed", meals: [], error: "We couldn't build this plan. Try again." }),
    });
    renderView({ pollMs: 5 });
    await screen.findByRole("heading", { name: /couldn't build this plan/i });
  });
});

describe("ready plan", () => {
  function renderReady(overrides: Partial<PlanOut> = {}, list: PlanSummary[] = [summary()]) {
    fakeApi(list, { "plan-1": plan(overrides) });
    renderView();
  }

  it("renders seven day cards in order, with dates", async () => {
    renderReady();
    await screen.findByText("Roast chicken");
    // Direct children only: a producer card also holds a nested "Leftovers used on…" list item.
    const cards = Array.from(screen.getByRole("list", { name: "Dinners by day" }).children) as HTMLElement[];
    expect(cards).toHaveLength(7);
    const names = cards.map((card) => within(card).getByRole("heading", { level: 3 }).textContent);
    expect(names).toEqual([
      "MondayDec 7", "TuesdayDec 8", "WednesdayDec 9", "ThursdayDec 10", "FridayDec 11", "SaturdayDec 12", "SundayDec 13",
    ]);
  });

  it("keeps a card for a day with no meal", async () => {
    renderReady({ meals: [meal(0, { title: "Only dinner" })] });
    await screen.findByText("Only dinner");
    expect(screen.getAllByText("No meal planned.")).toHaveLength(6);
  });

  it("links each meal to its recipe", async () => {
    renderReady();
    const link = await screen.findByRole("link", { name: "Miso soup" });
    expect(link.getAttribute("href")).toBe("/recipes/recipe-miso");
  });

  it("labels AI-suggested recipes and AI-written notes", async () => {
    renderReady();
    await screen.findByText("Lemon orzo");
    const thursday = screen.getByText("Lemon orzo").closest("li")!;
    expect(within(thursday).getByText("AI-suggested recipe")).toBeTruthy();
    expect(screen.getAllByText("AI-suggested recipe")).toHaveLength(1);
    expect(screen.getByText("(AI-written)")).toBeTruthy();
    expect(screen.getByText("Written by AI from your plan's numbers.")).toBeTruthy();
  });

  it("does not claim AI wrote template notes", async () => {
    renderReady({ notes_source: "template" });
    await screen.findByText("Roast chicken");
    expect(screen.queryByText("(AI-written)")).toBeNull();
    expect(screen.queryByText("Written by AI from your plan's numbers.")).toBeNull();
    expect(screen.getByText("Standard summary built from your plan's numbers.")).toBeTruthy();
  });

  it("labels every cost as an estimate, including a missing one", async () => {
    renderReady();
    await screen.findByText("Roast chicken");
    const monday = screen.getByText("Roast chicken").closest("li")!;
    expect(monday.textContent).toContain("≈ $12 estimated cost");
    const friday = screen.getByText("Veggie curry").closest("li")!;
    expect(friday.textContent).toContain("≈ — cost not estimated");
    expect(within(friday).getByText("Locked")).toBeTruthy();
  });

  it("draws accessible leftover links in both directions and moves focus on click", async () => {
    renderReady();
    await screen.findByText("Chicken tinga tacos");
    const uses = screen.getByRole("link", { name: "Uses leftovers from Monday: Roast chicken" });
    expect(uses.getAttribute("href")).toBe("#plan-day-0");
    const feeds = screen.getByRole("link", { name: "Leftovers used on Tuesday" });
    expect(feeds.getAttribute("href")).toBe("#plan-day-1");

    fireEvent.click(uses);
    expect(document.activeElement?.id).toBe("plan-day-0");
    fireEvent.click(feeds);
    expect(document.activeElement?.id).toBe("plan-day-1");
  });

  it("shows the transformation note on the leftover day", async () => {
    renderReady();
    const note = await screen.findByText(/shred the chicken and simmer it/i);
    expect(note.closest("li")).toBe(screen.getByText("Chicken tinga tacos").closest("li"));
    expect(screen.getByText("How to reuse it", { exact: false })).toBeTruthy();
  });

  it("shows an accessible budget meter with text equivalents", async () => {
    renderReady();
    const meter = await screen.findByRole("meter", { name: "Estimated cost" });
    expect(meter.getAttribute("aria-valuemin")).toBe("0");
    expect(meter.getAttribute("aria-valuemax")).toBe("10000");
    expect(meter.getAttribute("aria-valuenow")).toBe("8750");
    expect(meter.getAttribute("aria-valuetext")).toBe("About $87.50 estimated of your $100 budget, $12.50 under");
    expect(screen.getByText("About $12.50 under budget.")).toBeTruthy();
    expect(screen.getByText(/prices are estimates/i)).toBeTruthy();
  });

  it("says so when the plan is over budget", async () => {
    renderReady({ total_est_cents: 12500 });
    const meter = await screen.findByRole("meter");
    expect(meter.getAttribute("aria-valuenow")).toBe("10000");
    expect(meter.getAttribute("aria-valuetext")).toContain("$25 over");
    expect(screen.getByText("About $25 over budget.")).toBeTruthy();
  });

  it("shows only the total when no budget is set", async () => {
    renderReady({ budget_cents: null });
    await screen.findByText("Roast chicken");
    expect(screen.queryByRole("meter")).toBeNull();
    expect(screen.getByText(/about \$87\.50 estimated for the week/i)).toBeTruthy();
  });

  it("shows the explanation", async () => {
    renderReady();
    expect(await screen.findByRole("heading", { name: "Why this plan" })).toBeTruthy();
    expect(screen.getByText(/lands about \$12\.50 under budget/)).toBeTruthy();
  });

  it("hides plan details for a plain plan", async () => {
    renderReady();
    await screen.findByText("Roast chicken");
    expect(screen.queryByRole("heading", { name: "Plan details" })).toBeNull();
  });

  it("shows plan details when other plans exist or constraints were relaxed", async () => {
    renderReady({ relaxed_constraints: ["cuisine_adjacency"] }, [
      summary(),
      summary({ id: "plan-0", status: "failed", created_at: "2026-12-05T00:00:00Z" }),
    ]);
    const heading = await screen.findByRole("heading", { name: "Plan details" });
    const section = heading.closest("section")!;
    expect(section.textContent).toMatch(/1 other plan for this week is not shown/);
    expect(section.textContent).toMatch(/relaxed no repeated cuisine on back-to-back days/);
  });

  it("does not offer plan creation, swap, lock or regenerate controls", async () => {
    renderReady();
    await screen.findByText("Roast chicken");
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });
});
