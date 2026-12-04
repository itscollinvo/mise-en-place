import type { Metadata } from "next";

import { PlanView } from "@/components/plan/plan-view";

export const metadata: Metadata = { title: "Plan" };

export default function PlanPage() {
  return (
    <section aria-labelledby="plan-title" className="flex flex-col gap-6">
      <div className="space-y-2">
        <h1 id="plan-title" className="font-serif text-3xl font-semibold tracking-tight md:text-5xl">
          Plan
        </h1>
        <p className="text-muted">Your dinners for the week, with estimated costs and leftovers.</p>
      </div>
      <PlanView />
    </section>
  );
}
