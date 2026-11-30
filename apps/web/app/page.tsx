import { OnboardingGate } from "@/components/onboarding/onboarding-gate";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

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

      <Card>
        <CardHeader>
          <CardTitle>Paste a video link</CardTitle>
          <CardDescription>Importing recipes is not available yet.</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="flex flex-col gap-3 sm:flex-row">
            <Input
              type="url"
              name="videoUrl"
              inputMode="url"
              autoComplete="off"
              placeholder="Paste a video link"
              aria-label="Paste a video link"
              disabled
              className="h-14 text-base"
            />
            <Button type="submit" disabled className="h-14 sm:w-auto">
              Import recipe
            </Button>
          </form>
        </CardContent>
      </Card>
    </section>
  );
}
