import type { PlanSummary } from "./requests";

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

/** Local calendar date as YYYY-MM-DD (never via toISOString, which shifts to UTC). */
export function toDateKey(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The Monday on or before `now`, in the user's local time zone, as YYYY-MM-DD. */
export function localMonday(now: Date = new Date()): string {
  const monday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  monday.setDate(monday.getDate() - ((monday.getDay() + 6) % 7));
  return toDateKey(monday);
}

/** Parses YYYY-MM-DD as a local calendar date (not UTC midnight). */
export function parseDateKey(key: string): Date {
  const [year, month, day] = key.split("-").map(Number);
  return new Date(year ?? 1970, (month ?? 1) - 1, day ?? 1);
}

function newestFirst(a: PlanSummary, b: PlanSummary): number {
  return Date.parse(b.created_at) - Date.parse(a.created_at) || a.id.localeCompare(b.id);
}

/**
 * Which plan the page shows for a week: the newest active plan, else the newest
 * ready plan, else the newest remaining plan (generating, failed or infeasible).
 * Archived plans are never chosen. Returns null when there is nothing to show.
 */
export function selectPlan(plans: readonly PlanSummary[]): PlanSummary | null {
  const candidates = plans.filter((plan) => plan.status !== "archived").sort(newestFirst);
  return (
    candidates.find((plan) => plan.status === "active") ??
    candidates.find((plan) => plan.status === "ready") ??
    candidates[0] ??
    null
  );
}
