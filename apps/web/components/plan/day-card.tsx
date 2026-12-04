import { ArrowRight, CornerDownRight, Lock, Sparkles } from "lucide-react";
import Link from "next/link";

import {
  dayName,
  formatMoney,
  leftoverConsumers,
  leftoverSource,
  type DayEntry,
} from "@/lib/plan/view-model";
import type { PlanMeal } from "@/lib/plan/requests";

export function dayAnchorId(day: number): string {
  return `plan-day-${day}`;
}

/** Moves focus to a day card, so keyboard and screen reader users land on it. */
function focusDay(event: React.MouseEvent<HTMLAnchorElement>, day: number) {
  const target = document.getElementById(dayAnchorId(day));
  if (!target) return;
  event.preventDefault();
  target.focus();
  target.scrollIntoView?.({ block: "nearest" });
}

function DayLink({ day, children }: { day: number; children: React.ReactNode }) {
  return (
    <a
      href={`#${dayAnchorId(day)}`}
      onClick={(event) => focusDay(event, day)}
      className="inline-flex items-start gap-1 rounded-sm text-sm font-medium text-primary underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
    >
      {children}
    </a>
  );
}

function Meal({
  meal,
  meals,
  notesSource,
}: {
  meal: PlanMeal;
  meals: readonly PlanMeal[];
  notesSource: "llm" | "template" | null;
}) {
  const source = leftoverSource(meal, meals);
  const consumers = leftoverConsumers(meal, meals);
  const facts = [
    meal.cuisine,
    meal.cook_minutes === null ? null : `${meal.cook_minutes} min`,
    meal.servings === null ? null : `${meal.servings} ${meal.servings === 1 ? "serving" : "servings"}`,
  ].filter(Boolean);

  return (
    <div className="flex min-w-0 flex-col gap-2">
      {meal.source_type === "ai" && (
        <p className="inline-flex w-fit items-center gap-1 rounded-full border border-secondary px-2 py-0.5 text-xs font-medium">
          <Sparkles aria-hidden="true" className="size-3" />
          AI-suggested recipe
        </p>
      )}
      <p className="text-base font-semibold leading-snug [overflow-wrap:anywhere]">
        <Link
          href={`/recipes/${meal.recipe_id}`}
          className="rounded-sm underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          {meal.title}
        </Link>
      </p>
      {facts.length > 0 && <p className="text-xs text-muted">{facts.join(" · ")}</p>}
      <p className="text-sm">
        <span className="font-medium">≈ {meal.est_cost_cents === null ? "—" : formatMoney(meal.est_cost_cents)}</span>{" "}
        <span className="text-muted">
          {meal.est_cost_cents === null ? "cost not estimated" : "estimated cost"}
        </span>
      </p>
      {meal.locked && (
        <p className="inline-flex w-fit items-center gap-1 text-xs text-muted">
          <Lock aria-hidden="true" className="size-3" />
          Locked
        </p>
      )}
      {source && (
        <p>
          {source.from ? (
            <DayLink day={source.fromDay}>
              <CornerDownRight aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
              <span>
                Uses leftovers from {dayName(source.fromDay)}: {source.from.title}
              </span>
            </DayLink>
          ) : (
            <span className="inline-flex items-start gap-1 text-sm text-muted">
              <CornerDownRight aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
              Uses leftovers from {dayName(source.fromDay)}
            </span>
          )}
        </p>
      )}
      {meal.transformation_note && (
        <div className="rounded-lg bg-background p-3 text-sm">
          <p className="font-medium">
            How to reuse it
            {notesSource === "llm" && <span className="ml-1 text-xs font-normal text-muted">(AI-written)</span>}
          </p>
          <p className="mt-1 text-muted [overflow-wrap:anywhere]">{meal.transformation_note}</p>
        </div>
      )}
      {consumers.length > 0 && (
        <ul className="space-y-1">
          {consumers.map((consumer) => (
            <li key={consumer.id}>
              <DayLink day={consumer.day}>
                <ArrowRight aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                <span>Leftovers used on {dayName(consumer.day)}</span>
              </DayLink>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function DayCard({
  entry,
  meals,
  notesSource,
}: {
  entry: DayEntry;
  meals: readonly PlanMeal[];
  notesSource: "llm" | "template" | null;
}) {
  const headingId = `${dayAnchorId(entry.day)}-title`;
  return (
    <li
      id={dayAnchorId(entry.day)}
      tabIndex={-1}
      className="flex min-w-0 flex-col gap-3 rounded-card border border-border bg-surface p-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
    >
      <h3 id={headingId} className="flex flex-wrap items-baseline gap-x-2 text-base">
        <span className="font-serif text-lg font-semibold lg:text-base">{entry.name}</span>
        <span className="text-xs font-normal text-muted">{entry.date}</span>
      </h3>
      {entry.meals.length === 0 ? (
        <p className="text-sm text-muted">No meal planned.</p>
      ) : (
        entry.meals.map((meal) => <Meal key={meal.id} meal={meal} meals={meals} notesSource={notesSource} />)
      )}
    </li>
  );
}
