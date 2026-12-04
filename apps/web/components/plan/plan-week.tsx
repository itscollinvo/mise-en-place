import { Sparkles } from "lucide-react";

import {
  budgetState,
  buildWeek,
  formatWeekRange,
  planVersionDetails,
} from "@/lib/plan/view-model";
import type { PlanOut, PlanSummary } from "@/lib/plan/requests";

import { BudgetMeter } from "./budget-meter";
import { DayCard } from "./day-card";

/** A ready or active plan: budget meter, explanation and the seven day cards. */
export function PlanWeek({ plan, weekPlans }: { plan: PlanOut; weekPlans: readonly PlanSummary[] }) {
  const week = buildWeek(plan);
  const versionDetails = planVersionDetails(plan, weekPlans);
  const hasAiRecipe = plan.meals.some((meal) => meal.source_type === "ai");

  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="week-heading" className="space-y-1">
        <h2 id="week-heading" className="text-xl">
          Week of {formatWeekRange(plan.week_start)}
        </h2>
        {hasAiRecipe && (
          <p className="text-sm text-muted">
            Recipes marked <span className="font-medium text-foreground">AI-suggested</span> were written by AI to
            fill gaps. Check them before you cook.
          </p>
        )}
      </section>

      <section aria-label="Budget" className="rounded-card border border-border bg-surface p-4 sm:p-6">
        <BudgetMeter state={budgetState(plan)} />
      </section>

      {plan.explanation && (
        <section aria-labelledby="plan-explanation" className="space-y-2 rounded-card border border-border bg-surface p-4 sm:p-6">
          <h2 id="plan-explanation" className="text-xl">
            Why this plan
          </h2>
          <p className="text-sm leading-relaxed">{plan.explanation}</p>
          {plan.notes_source && (
            <p className="inline-flex items-center gap-1 text-xs text-muted">
              {plan.notes_source === "llm" ? (
                <>
                  <Sparkles aria-hidden="true" className="size-3" />
                  Written by AI from your plan&apos;s numbers.
                </>
              ) : (
                "Standard summary built from your plan's numbers."
              )}
            </p>
          )}
        </section>
      )}

      {versionDetails.length > 0 && (
        <section aria-labelledby="plan-details" className="space-y-1 text-sm text-muted">
          <h2 id="plan-details" className="text-base font-semibold text-foreground">
            Plan details
          </h2>
          <ul className="list-disc space-y-1 pl-5">
            {versionDetails.map((detail) => (
              <li key={detail}>{detail}</li>
            ))}
          </ul>
        </section>
      )}

      <section aria-labelledby="days-heading" className="space-y-3">
        <h2 id="days-heading" className="text-xl">
          Dinners
        </h2>
        <ol aria-label="Dinners by day" className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-7">
          {week.map((entry) => (
            <DayCard key={entry.day} entry={entry} meals={plan.meals} notesSource={plan.notes_source} />
          ))}
        </ol>
      </section>
    </div>
  );
}
