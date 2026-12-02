import { Minus, Plus } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { SERVINGS_MAX, SERVINGS_MIN, formatQuantity, type IngredientOut, type RecipeOut } from "@/lib/recipes/recipe-form";

const SOURCE_LABELS: Record<RecipeOut["source_type"], string> = {
  video: "Imported from a video",
  url: "Imported from a web page",
  manual: "Added by you",
  ai: "AI suggestion",
};

const PLATFORM_LABELS: Record<NonNullable<RecipeOut["platform"]>, string> = {
  tiktok: "TikTok",
  instagram: "Instagram",
  facebook: "Facebook",
  youtube: "YouTube",
  web: "the web",
  other: "another site",
};

interface RecipeReadViewProps {
  /** The saved recipe: its stored servings and metadata. */
  recipe: RecipeOut;
  /** The recipe whose quantities are shown: the saved one, or a scaled response (never saved). */
  shown: RecipeOut;
  /** Servings shown in the stepper. */
  servingsTarget: number | null;
  /** True while a scaled request for the stepper is in flight. */
  scaling: boolean;
  onServingsChange: (value: number) => void;
}

export function RecipeReadView({
  recipe,
  shown,
  servingsTarget,
  scaling,
  onServingsChange,
}: RecipeReadViewProps) {
  const storedServings = recipe.servings;
  const displayServings = servingsTarget ?? storedServings;
  const canScale = storedServings !== null;

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-col gap-2">
        {recipe.cuisine ? (
          <p className="text-sm font-medium uppercase tracking-wide text-muted">{recipe.cuisine}</p>
        ) : null}
        <h1 className="font-serif text-3xl font-semibold tracking-tight md:text-4xl">{recipe.title}</h1>
        <p className="text-sm text-muted">
          {[
            recipe.cook_minutes !== null ? `${recipe.cook_minutes} min` : null,
            storedServings !== null ? `Serves ${storedServings}` : null,
            recipe.est_cost_cents !== null ? `Est. ${formatCents(recipe.est_cost_cents)}` : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
      </header>

      <Card>
        <CardHeader>
          <CardTitle>Servings</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div role="group" aria-label="Servings" className="flex items-center justify-between gap-3">
            <Button
              variant="outline"
              size="icon"
              aria-label="Decrease servings"
              disabled={!canScale || displayServings === null || displayServings <= SERVINGS_MIN}
              onClick={() => displayServings !== null && onServingsChange(displayServings - 1)}
            >
              <Minus />
            </Button>
            <p className="text-lg font-medium" aria-live="polite">
              {displayServings === null ? "No servings set" : `Serves ${displayServings}`}
            </p>
            <Button
              variant="outline"
              size="icon"
              aria-label="Increase servings"
              disabled={!canScale || displayServings === null || displayServings >= SERVINGS_MAX}
              onClick={() => displayServings !== null && onServingsChange(displayServings + 1)}
            >
              <Plus />
            </Button>
          </div>
          {!canScale ? (
            <p className="text-sm text-muted">This recipe has no servings to scale from. Edit it to set servings.</p>
          ) : (
            <p className="text-sm text-muted" aria-live="polite">
              {scaling
                ? "Scaling quantities..."
                : "Quantities are scaled for this view only. Nothing is saved."}
            </p>
          )}
        </CardContent>
      </Card>

      <section aria-labelledby="ingredients-heading" className="flex flex-col gap-2">
        <h2 id="ingredients-heading" className="font-serif text-xl font-semibold">
          Ingredients
        </h2>
        {shown.ingredients.length === 0 ? (
          <p className="text-sm text-muted">No ingredients.</p>
        ) : (
          <ul className="flex flex-col divide-y divide-border">
            {shown.ingredients.map((line) => (
              <IngredientItem key={line.id} line={line} />
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="steps-heading" className="flex flex-col gap-2">
        <h2 id="steps-heading" className="font-serif text-xl font-semibold">
          Steps
        </h2>
        {recipe.steps.length === 0 ? (
          <p className="text-sm text-muted">No steps.</p>
        ) : (
          <ol className="flex list-decimal flex-col gap-4 ps-5 marker:font-medium">
            {recipe.steps.map((step) => (
              <li key={step.id} className="text-base leading-relaxed ps-1">
                {step.text}
              </li>
            ))}
          </ol>
        )}
      </section>

      {recipe.flavor_tags.length > 0 || recipe.texture_tags.length > 0 ? (
        <section aria-labelledby="tags-heading" className="flex flex-col gap-3">
          <h2 id="tags-heading" className="font-serif text-xl font-semibold">
            Tags
          </h2>
          <TagGroup label="Flavor" tags={recipe.flavor_tags} />
          <TagGroup label="Texture" tags={recipe.texture_tags} />
        </section>
      ) : null}

      {recipe.notes ? (
        <section aria-labelledby="notes-heading" className="flex flex-col gap-2">
          <h2 id="notes-heading" className="font-serif text-xl font-semibold">
            Notes
          </h2>
          <p className="whitespace-pre-line text-base">{recipe.notes}</p>
        </section>
      ) : null}

      {recipe.yields_leftovers ? (
        <p className="text-sm text-muted">
          Makes leftovers
          {recipe.leftover_servings !== null ? ` (${recipe.leftover_servings} servings)` : ""}
          {recipe.leftover_base_tag ? `. Base: ${recipe.leftover_base_tag}` : ""}
          {recipe.consumes_leftover_tag ? `. Uses: ${recipe.consumes_leftover_tag}` : ""}.
        </p>
      ) : null}

      <SourceCard recipe={recipe} />
    </div>
  );
}

function IngredientItem({ line }: { line: IngredientOut }) {
  const qty = line.qty === null ? "" : formatQuantity(line.qty);
  const text = line.raw_text ?? line.canonical_name ?? "";
  return (
    <li className="flex flex-col gap-1 py-3">
      <div className="flex items-start justify-between gap-3">
        <p className="min-w-0 text-base">
          {qty || line.unit ? (
            <span className="font-medium">
              {[qty, line.unit].filter(Boolean).join(" ")}{" "}
            </span>
          ) : null}
          <span className="break-words">{text}</span>
        </p>
        <MatchBadge status={line.match_status} />
      </div>
      {line.prep_note ? <p className="text-sm text-muted">{line.prep_note}</p> : null}
      {line.optional ? <p className="text-xs font-medium uppercase tracking-wide text-muted">Optional</p> : null}
    </li>
  );
}

function MatchBadge({ status }: { status: IngredientOut["match_status"] }) {
  const matched = status === "matched";
  return (
    <span
      className={
        "shrink-0 rounded-chip border px-2.5 py-0.5 text-xs font-medium " +
        (matched ? "border-primary text-primary" : "border-accent text-accent")
      }
    >
      {matched ? "Matched" : "Unmatched"}
    </span>
  );
}

function TagGroup({ label, tags }: { label: string; tags: string[] }) {
  if (tags.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm text-muted">{label}</p>
      <ul className="flex flex-wrap gap-2">
        {tags.map((tag) => (
          <li key={tag} className="rounded-chip bg-surface px-3 py-1 text-sm border border-border">
            {tag}
          </li>
        ))}
      </ul>
    </div>
  );
}

function SourceCard({ recipe }: { recipe: RecipeOut }) {
  const credit = recipe.author_handle
    ? `Created by ${recipe.author_handle}${recipe.platform ? ` on ${PLATFORM_LABELS[recipe.platform]}` : ""}`
    : null;
  return (
    <Card aria-label="Source">
      <CardHeader>
        <CardTitle>Source</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-2 text-sm">
        <p>{SOURCE_LABELS[recipe.source_type]}</p>
        {credit ? <p className="text-muted">{credit}</p> : null}
        {recipe.source_url ? (
          <a
            href={recipe.source_url}
            target="_blank"
            rel="noopener noreferrer"
            className="break-all font-medium text-primary underline underline-offset-4"
          >
            View the original
          </a>
        ) : null}
      </CardContent>
    </Card>
  );
}

function formatCents(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}
