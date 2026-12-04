import { formatMoney, type BudgetState } from "@/lib/plan/view-model";

/**
 * Estimated weekly total against the budget. The bar is a `meter` with a spoken
 * value, and the same sentence is visible, so colour is never the only signal.
 */
export function BudgetMeter({ state }: { state: BudgetState }) {
  if (state.kind === "none") {
    return (
      <div className="space-y-1">
        <h2 className="text-xl">Estimated cost</h2>
        <p className="text-sm text-muted">
          {state.total === null
            ? "We don't have a cost estimate for this week."
            : `About ${formatMoney(state.total)} estimated for the week. No weekly budget was set for this plan.`}
        </p>
      </div>
    );
  }

  const { budget, total, percent, over, remaining, text } = state;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 id="budget-meter-label" className="text-xl">
          Estimated cost
        </h2>
        <p className="text-sm text-muted">
          <span className="font-semibold text-foreground">≈ {formatMoney(total)}</span> estimated of{" "}
          {formatMoney(budget)} budget
        </p>
      </div>
      <div
        role="meter"
        aria-labelledby="budget-meter-label"
        aria-valuemin={0}
        aria-valuemax={budget}
        aria-valuenow={Math.min(total, budget)}
        aria-valuetext={text}
        className="h-3 w-full overflow-hidden rounded-full bg-border"
      >
        <div
          className={over ? "h-full bg-accent" : "h-full bg-primary"}
          style={{ width: `${percent}%` }}
        />
      </div>
      <p className={over ? "text-sm font-medium text-accent" : "text-sm text-muted"}>
        {over
          ? `About ${formatMoney(-remaining)} over budget.`
          : `About ${formatMoney(remaining)} under budget.`}{" "}
        <span className="text-muted">Prices are estimates and may differ in store.</span>
      </p>
    </div>
  );
}
