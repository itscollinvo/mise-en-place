import { parseDateKey } from "./select";
import type { PlanMeal, PlanOut, PlanSummary } from "./requests";

export const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] as const;

const RELAXED_LABELS: Record<string, string> = {
  texture_minimum: "the texture variety minimum",
  cuisine_minimum: "the cuisine variety minimum",
  cuisine_adjacency: "no repeated cuisine on back-to-back days",
};

/** "$12" for whole dollars, "$12.40" otherwise. */
export function formatMoney(cents: number): string {
  const dollars = cents / 100;
  const text = Number.isInteger(dollars) ? String(dollars) : dollars.toFixed(2);
  return `$${text.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}`;
}

export function dayName(day: number): string {
  return DAY_NAMES[day] ?? `Day ${day + 1}`;
}

/** "Dec 7" for day `day` of the week starting at `weekStart` (YYYY-MM-DD). */
export function formatDayDate(weekStart: string, day: number): string {
  const date = parseDateKey(weekStart);
  date.setDate(date.getDate() + day);
  return date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** "Dec 7 – Dec 13" */
export function formatWeekRange(weekStart: string): string {
  return `${formatDayDate(weekStart, 0)} – ${formatDayDate(weekStart, 6)}`;
}

export type DayEntry = {
  day: number;
  name: string;
  date: string;
  meals: PlanMeal[];
};

/** Always seven entries, Monday first, with each day's meals in the API's order. */
export function buildWeek(plan: Pick<PlanOut, "week_start" | "meals">): DayEntry[] {
  return DAY_NAMES.map((name, day) => ({
    day,
    name,
    date: formatDayDate(plan.week_start, day),
    meals: plan.meals.filter((meal) => meal.day === day),
  }));
}

export type Leftover = {
  /** The earlier meal this one reuses, when it is in the plan. */
  from: { day: number; title: string } | null;
  fromDay: number;
};

export function leftoverSource(meal: PlanMeal, meals: readonly PlanMeal[]): Leftover | null {
  if (meal.leftover_from_day === null) return null;
  const source = meals.find((m) => m.day === meal.leftover_from_day);
  return {
    fromDay: meal.leftover_from_day,
    from: source ? { day: source.day, title: source.title } : null,
  };
}

/** Later days that reuse this meal's leftovers. */
export function leftoverConsumers(meal: PlanMeal, meals: readonly PlanMeal[]): PlanMeal[] {
  return meals.filter((m) => m.leftover_from_day === meal.day && m.id !== meal.id);
}

export type BudgetState =
  | { kind: "none"; total: number | null }
  | {
      kind: "meter";
      budget: number;
      total: number;
      /** Fill share of the bar, capped at 100. */
      percent: number;
      over: boolean;
      /** Cents under (positive) or over (negative) the budget. */
      remaining: number;
      text: string;
    };

/** The weekly total against the budget, with the text that stands in for the bar. */
export function budgetState(plan: Pick<PlanSummary, "budget_cents" | "total_est_cents">): BudgetState {
  const { budget_cents: budget, total_est_cents: total } = plan;
  if (budget === null || budget <= 0 || total === null) return { kind: "none", total };
  const remaining = budget - total;
  const text =
    remaining >= 0
      ? `About ${formatMoney(total)} estimated of your ${formatMoney(budget)} budget, ${formatMoney(remaining)} under`
      : `About ${formatMoney(total)} estimated of your ${formatMoney(budget)} budget, ${formatMoney(-remaining)} over`;
  return {
    kind: "meter",
    budget,
    total,
    percent: Math.min(100, Math.max(0, Math.round((total / budget) * 100))),
    over: remaining < 0,
    remaining,
    text,
  };
}

export function relaxedLabels(codes: readonly string[]): string[] {
  return codes.map((code) => RELAXED_LABELS[code] ?? code.replaceAll("_", " "));
}

/**
 * Version details worth showing. Returns an empty list (so the page shows
 * nothing) unless the plan differs from the plain case: other plans exist for
 * the week, the fallback planner built it, or constraints were relaxed.
 */
export function planVersionDetails(plan: PlanSummary, weekPlans: readonly PlanSummary[]): string[] {
  const details: string[] = [];
  const others = weekPlans.filter((p) => p.id !== plan.id && p.status !== "archived").length;
  if (others > 0) {
    const created = new Date(plan.created_at).toLocaleString("en-US", {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
    details.push(
      `Showing the plan generated ${created}. ${others} other ${others === 1 ? "plan" : "plans"} for this week ${
        others === 1 ? "is" : "are"
      } not shown.`,
    );
  }
  if (plan.solver === "greedy") {
    details.push("Built with the simpler backup planner, so variety may be lower than usual.");
  }
  const relaxed = relaxedLabels(plan.relaxed_constraints);
  if (relaxed.length > 0) {
    details.push(`To fit your rules, this plan relaxed ${relaxed.join(", ")}.`);
  }
  return details;
}
