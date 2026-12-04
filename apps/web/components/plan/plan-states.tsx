import Link from "next/link";

import { Button } from "@/components/ui/button";
import { formatMoney } from "@/lib/plan/view-model";
import type { PlanOut } from "@/lib/plan/requests";

function Panel({ children, label }: { children: React.ReactNode; label: string }) {
  return (
    <section aria-label={label} className="space-y-3 rounded-card border border-border bg-surface p-4 sm:p-6">
      {children}
    </section>
  );
}

export function PlanLoading({ label = "Loading your plan…" }: { label?: string }) {
  return (
    <p role="status" className="text-sm text-muted">
      {label}
    </p>
  );
}

export function PlanLoadError({ onRetry, busy }: { onRetry: () => void; busy: boolean }) {
  return (
    <Panel label="Plan unavailable">
      <p role="alert" className="text-sm text-accent">
        Could not load your plan. Check your connection and try again.
      </p>
      <Button variant="outline" disabled={busy} onClick={onRetry}>
        Retry
      </Button>
    </Panel>
  );
}

export function NoPlan() {
  return (
    <Panel label="No plan">
      <h2 className="text-xl">No plan for this week yet</h2>
      <p className="text-sm text-muted">
        When a plan exists for this week, its seven dinners, estimated cost and leftover meals will show up here.
      </p>
    </Panel>
  );
}

export function PlanGenerating({
  timedOut,
  onCheck,
  busy,
}: {
  timedOut: boolean;
  onCheck: () => void;
  busy: boolean;
}) {
  return (
    <Panel label="Plan in progress">
      <h2 className="text-xl">{timedOut ? "Still building your plan" : "Building your plan"}</h2>
      {timedOut ? (
        <>
          <p role="status" className="text-sm text-muted">
            This is taking longer than usual. We stopped checking automatically. Your plan will keep building, so
            check again in a moment.
          </p>
          <Button variant="outline" disabled={busy} onClick={onCheck}>
            {busy ? "Checking…" : "Check again"}
          </Button>
        </>
      ) : (
        <p role="status" className="text-sm text-muted">
          Choosing seven dinners that fit your budget. This page updates when the plan is ready.
        </p>
      )}
    </Panel>
  );
}

export function PlanFailed({ plan }: { plan: Pick<PlanOut, "error"> }) {
  return (
    <Panel label="Plan failed">
      <h2 className="text-xl">We couldn&apos;t build this plan</h2>
      <p role="alert" className="text-sm text-accent">
        {plan.error ?? "Something went wrong while building this plan."}
      </p>
    </Panel>
  );
}

const INFEASIBLE_TITLES = {
  too_few_recipes: "Not enough recipes for a full week",
  over_budget: "Your budget is too low for this week",
  no_solution: "We couldn't fit a week to your rules",
} as const;

export function PlanInfeasible({ plan }: { plan: PlanOut }) {
  const reason = plan.infeasible_reason ?? "no_solution";
  const cheapest = plan.min_feasible_budget_cents ?? plan.feasible_budget_cents;
  const short =
    reason === "over_budget" && plan.budget_cents !== null && cheapest !== null
      ? cheapest - plan.budget_cents
      : null;

  return (
    <Panel label="Plan could not be built">
      <h2 className="text-xl">{INFEASIBLE_TITLES[reason]}</h2>
      {plan.explanation && <p className="text-sm leading-relaxed">{plan.explanation}</p>}
      {reason === "over_budget" && cheapest !== null && (
        <p className="text-sm">
          {plan.min_feasible_budget_cents === null ? "A week costing about" : "The cheapest week we can build costs"}{" "}
          <span className="font-semibold">{formatMoney(cheapest)}</span>
          {short !== null && short > 0 && <> ({formatMoney(short)} more than your budget)</>}.
        </p>
      )}
      {reason === "too_few_recipes" && (
        <p className="text-sm">
          <Link href="/library" className="font-medium text-primary underline underline-offset-2">
            Open your library
          </Link>{" "}
          or{" "}
          <Link href="/import" className="font-medium text-primary underline underline-offset-2">
            import a recipe
          </Link>
          .
        </p>
      )}
    </Panel>
  );
}
