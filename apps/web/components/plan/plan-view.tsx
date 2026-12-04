"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { getPlan, listPlansForWeek } from "@/lib/plan/requests";
import { localMonday, selectPlan } from "@/lib/plan/select";

import { PlanWeek } from "./plan-week";
import {
  NoPlan,
  PlanFailed,
  PlanGenerating,
  PlanInfeasible,
  PlanLoadError,
  PlanLoading,
} from "./plan-states";

/** A generating plan is checked every 3 s, at most 40 times (about 2 minutes). */
export const POLL_INTERVAL_MS = 3000;
export const MAX_POLLS = 40;

type PlanViewProps = {
  /** Test seams. Production uses the defaults. */
  pollMs?: number;
  maxPolls?: number;
};

export function PlanView({ pollMs = POLL_INTERVAL_MS, maxPolls = MAX_POLLS }: PlanViewProps) {
  const client = useQueryClient();
  // The week comes from the browser clock, so it is read after mount to keep the
  // server render and the first client render identical.
  const [weekStart, setWeekStart] = useState<string | null>(null);
  useEffect(() => setWeekStart(localMonday()), []);

  const list = useQuery({
    queryKey: ["plan", "week", weekStart],
    queryFn: ({ signal }) => listPlansForWeek(weekStart as string, signal),
    enabled: weekStart !== null,
  });
  const selected = list.data ? selectPlan(list.data) : null;

  const detailKey = ["plan", "detail", selected?.id] as const;
  const detail = useQuery({
    queryKey: detailKey,
    queryFn: ({ signal }) => getPlan((selected as { id: string }).id, signal),
    enabled: selected !== null,
    refetchInterval: (query) =>
      query.state.data?.status === "generating" && query.state.dataUpdateCount < maxPolls ? pollMs : false,
  });

  if (weekStart === null || list.isPending) return <PlanLoading />;
  if (list.isError) {
    return <PlanLoadError busy={list.isFetching} onRetry={() => void list.refetch()} />;
  }
  if (!selected) return <NoPlan />;
  if (detail.isPending) return <PlanLoading />;
  if (detail.isError) {
    return <PlanLoadError busy={detail.isFetching} onRetry={() => void detail.refetch()} />;
  }

  const plan = detail.data;
  switch (plan.status) {
    case "generating": {
      const polls = client.getQueryState(detailKey)?.dataUpdateCount ?? 0;
      return (
        <PlanGenerating
          timedOut={polls >= maxPolls}
          busy={detail.isFetching}
          onCheck={() => void detail.refetch()}
        />
      );
    }
    case "failed":
      return <PlanFailed plan={plan} />;
    case "infeasible":
      return <PlanInfeasible plan={plan} />;
    default:
      return <PlanWeek plan={plan} weekPlans={list.data ?? []} />;
  }
}
