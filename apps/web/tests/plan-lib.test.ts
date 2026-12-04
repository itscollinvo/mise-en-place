import { describe, expect, it } from "vitest";

import { localMonday, parseDateKey, selectPlan, toDateKey } from "@/lib/plan/select";
import {
  budgetState,
  buildWeek,
  formatMoney,
  formatWeekRange,
  leftoverConsumers,
  leftoverSource,
  planVersionDetails,
  relaxedLabels,
} from "@/lib/plan/view-model";

import { plan, summary, weekMeals } from "./plan-fixture";

describe("localMonday", () => {
  it("returns the Monday on or before a local date", () => {
    expect(localMonday(new Date(2026, 11, 7, 9))).toBe("2026-12-07"); // Monday
    expect(localMonday(new Date(2026, 11, 9, 23, 59))).toBe("2026-12-07"); // Wednesday
    expect(localMonday(new Date(2026, 11, 13, 0, 1))).toBe("2026-12-07"); // Sunday
    expect(localMonday(new Date(2026, 11, 14))).toBe("2026-12-14");
  });

  it("crosses month and year boundaries", () => {
    expect(localMonday(new Date(2027, 0, 1))).toBe("2026-12-28"); // Friday
    expect(localMonday(new Date(2026, 2, 1))).toBe("2026-02-23"); // Sunday
  });

  it("round-trips through parseDateKey without a UTC shift", () => {
    const date = parseDateKey("2026-12-07");
    expect([date.getFullYear(), date.getMonth(), date.getDate()]).toEqual([2026, 11, 7]);
    expect(toDateKey(date)).toBe("2026-12-07");
  });
});

describe("selectPlan", () => {
  it("returns null for no plans or only archived ones", () => {
    expect(selectPlan([])).toBeNull();
    expect(selectPlan([summary({ status: "archived" })])).toBeNull();
  });

  it("prefers active over a newer ready plan", () => {
    const active = summary({ id: "a", status: "active", created_at: "2026-12-01T00:00:00Z" });
    const ready = summary({ id: "r", status: "ready", created_at: "2026-12-05T00:00:00Z" });
    expect(selectPlan([ready, active])?.id).toBe("a");
  });

  it("picks the newest of several active or ready plans", () => {
    const old = summary({ id: "old", status: "ready", created_at: "2026-12-01T00:00:00Z" });
    const fresh = summary({ id: "new", status: "ready", created_at: "2026-12-05T00:00:00Z" });
    expect(selectPlan([old, fresh])?.id).toBe("new");
  });

  it("prefers ready over newer generating, failed and infeasible plans", () => {
    const ready = summary({ id: "r", status: "ready", created_at: "2026-12-01T00:00:00Z" });
    const newer = ["generating", "failed", "infeasible"].map((status, i) =>
      summary({ id: `n${i}`, status: status as never, created_at: "2026-12-05T00:00:00Z" }),
    );
    expect(selectPlan([...newer, ready])?.id).toBe("r");
  });

  it("falls back to the newest remaining plan", () => {
    const plans = [
      summary({ id: "failed", status: "failed", created_at: "2026-12-02T00:00:00Z" }),
      summary({ id: "generating", status: "generating", created_at: "2026-12-04T00:00:00Z" }),
      summary({ id: "infeasible", status: "infeasible", created_at: "2026-12-03T00:00:00Z" }),
    ];
    expect(selectPlan(plans)?.id).toBe("generating");
  });

  it("does not mutate its input", () => {
    const plans = [
      summary({ id: "a", status: "failed", created_at: "2026-12-01T00:00:00Z" }),
      summary({ id: "b", status: "failed", created_at: "2026-12-02T00:00:00Z" }),
    ];
    selectPlan(plans);
    expect(plans.map((p) => p.id)).toEqual(["a", "b"]);
  });
});

describe("formatting", () => {
  it("formats cents as dollars", () => {
    expect(formatMoney(1200)).toBe("$12");
    expect(formatMoney(1240)).toBe("$12.40");
    expect(formatMoney(0)).toBe("$0");
    expect(formatMoney(123456)).toBe("$1,234.56");
  });

  it("formats the week range", () => {
    expect(formatWeekRange("2026-12-07")).toBe("Dec 7 – Dec 13");
    expect(formatWeekRange("2026-12-28")).toBe("Dec 28 – Jan 3");
  });
});

describe("buildWeek", () => {
  it("always returns seven days, with empty days kept", () => {
    const week = buildWeek({ week_start: "2026-12-07", meals: weekMeals().slice(0, 2) });
    expect(week.map((d) => d.name)).toEqual([
      "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    ]);
    expect(week[0]?.date).toBe("Dec 7");
    expect(week[1]?.meals).toHaveLength(1);
    expect(week[2]?.meals).toHaveLength(0);
  });
});

describe("leftovers", () => {
  it("links a leftover meal to its source and the source to its consumers", () => {
    const meals = weekMeals();
    const tacos = meals[1]!;
    const chicken = meals[0]!;
    expect(leftoverSource(tacos, meals)).toEqual({ fromDay: 0, from: { day: 0, title: "Roast chicken" } });
    expect(leftoverSource(chicken, meals)).toBeNull();
    expect(leftoverConsumers(chicken, meals).map((m) => m.day)).toEqual([1]);
  });

  it("keeps the day when the source meal is not in the plan", () => {
    const tacos = weekMeals()[1]!;
    expect(leftoverSource(tacos, [tacos])).toEqual({ fromDay: 0, from: null });
  });
});

describe("budgetState", () => {
  it("describes a plan under budget", () => {
    const state = budgetState({ budget_cents: 10000, total_est_cents: 8750 });
    expect(state).toMatchObject({ kind: "meter", percent: 88, over: false, remaining: 1250 });
    expect(state.kind === "meter" && state.text).toBe(
      "About $87.50 estimated of your $100 budget, $12.50 under",
    );
  });

  it("caps the bar at 100% and says so in words when over budget", () => {
    const state = budgetState({ budget_cents: 10000, total_est_cents: 12500 });
    expect(state).toMatchObject({ kind: "meter", percent: 100, over: true, remaining: -2500 });
    expect(state.kind === "meter" && state.text).toContain("$25 over");
  });

  it("has no meter without a budget or a total", () => {
    expect(budgetState({ budget_cents: null, total_est_cents: 5000 })).toEqual({ kind: "none", total: 5000 });
    expect(budgetState({ budget_cents: 10000, total_est_cents: null })).toEqual({ kind: "none", total: null });
    expect(budgetState({ budget_cents: 0, total_est_cents: 0 }).kind).toBe("none");
  });
});

describe("planVersionDetails", () => {
  it("is empty for a plain single plan", () => {
    const only = summary();
    expect(planVersionDetails(only, [only])).toEqual([]);
  });

  it("mentions other plans for the week, but not archived ones", () => {
    const shown = summary({ id: "a" });
    const other = summary({ id: "b", status: "failed" });
    const archived = summary({ id: "c", status: "archived" });
    expect(planVersionDetails(shown, [shown, archived])).toEqual([]);
    const [detail] = planVersionDetails(shown, [shown, other, archived]);
    expect(detail).toContain("1 other plan for this week is not shown");
  });

  it("mentions the fallback planner and relaxed constraints", () => {
    const shown = summary({ solver: "greedy", relaxed_constraints: ["cuisine_minimum", "texture_minimum"] });
    const details = planVersionDetails(shown, [shown]);
    expect(details).toHaveLength(2);
    expect(details[0]).toContain("backup planner");
    expect(details[1]).toBe(
      "To fit your rules, this plan relaxed the cuisine variety minimum, the texture variety minimum.",
    );
  });

  it("labels unknown relaxed constraints readably", () => {
    expect(relaxedLabels(["some_new_rule"])).toEqual(["some new rule"]);
  });

  it("accepts a full plan", () => {
    expect(planVersionDetails(plan(), [plan()])).toEqual([]);
  });
});
