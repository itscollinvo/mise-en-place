import type { Metadata } from "next";

import { PantryView } from "@/components/pantry/pantry-view";

export const metadata: Metadata = { title: "Pantry" };

export default function PantryPage() {
  return (
    <section aria-labelledby="pantry-title" className="flex flex-col gap-6">
      <div className="space-y-2">
        <h1 id="pantry-title" className="font-serif text-3xl font-semibold tracking-tight md:text-5xl">
          Pantry
        </h1>
        <p className="text-muted">Track the ingredients you already have for meal planning.</p>
      </div>
      <PantryView />
    </section>
  );
}
