import Link from "next/link";

import { OnboardingGate } from "@/components/onboarding/onboarding-gate";
import { Button } from "@/components/ui/button";

export default function HomePage() {
  return (
    <section className="flex flex-col gap-8 md:gap-10">
      <OnboardingGate />
      <div className="flex flex-col gap-3">
        <h1 className="font-serif text-4xl leading-[1.05] font-semibold tracking-tight text-balance md:text-6xl">
          Turn a cooking video into this week&rsquo;s dinners.
        </h1>
        <p className="max-w-prose text-base text-muted md:text-lg">
          Paste a link, get a recipe you can edit, and a grocery list that fits your budget.
        </p>
      </div>

      <Button asChild className="self-start">
        <Link href="/import">Import a recipe</Link>
      </Button>
    </section>
  );
}
