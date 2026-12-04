import type { components } from "@mise/api-client";

import { createApiClient } from "@/lib/api-client";

export type PlanSummary = components["schemas"]["PlanSummary"];
export type PlanOut = components["schemas"]["PlanOut"];
export type PlanMeal = components["schemas"]["PlanMealOut"];
export type PlanStatus = PlanSummary["status"];

/** Plans for one week (GET /v1/plans?week_start=). The API excludes archived plans. */
export async function listPlansForWeek(weekStart: string, signal: AbortSignal): Promise<PlanSummary[]> {
  const { data } = await createApiClient().GET("/v1/plans", {
    params: { query: { week_start: weekStart } },
    signal,
  });
  if (!data) throw new Error("Could not load your plan.");
  return data;
}

/** One plan with its meals (GET /v1/plans/{plan_id}). */
export async function getPlan(planId: string, signal: AbortSignal): Promise<PlanOut> {
  const { data } = await createApiClient().GET("/v1/plans/{plan_id}", {
    params: { path: { plan_id: planId } },
    signal,
  });
  if (!data) throw new Error("Could not load your plan.");
  return data;
}
