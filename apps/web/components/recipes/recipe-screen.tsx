"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Pencil } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { RecipeEditor } from "@/components/recipes/recipe-editor";
import { RecipeReadView } from "@/components/recipes/recipe-read-view";
import { Button } from "@/components/ui/button";
import { createApiClient } from "@/lib/api-client";
import {
  buildRecipePatch,
  clampServings,
  formFromRecipe,
  type RecipeForm,
  type RecipePatch,
} from "@/lib/recipes/recipe-form";
import {
  RecipeRequestError,
  deleteRecipe,
  getRecipe,
  isRecipeNotFound,
  patchRecipe,
} from "@/lib/recipes/requests";

export const RECIPE_IN_MEAL_PLAN = "This recipe is in a meal plan. Remove it from the plan first.";
const LOAD_FAILED = "We could not load this recipe.";
const SAVE_FAILED = "We could not save your changes. Check your connection and try again.";
const SAVE_REJECTED = "The server did not accept some of these values.";
const DELETE_FAILED = "We could not delete this recipe. Try again.";

/** Retries a network failure once. A 4xx answer (for example 404) is final. */
function retryOnlyTransient(failureCount: number, error: Error): boolean {
  if (error instanceof RecipeRequestError && error.status >= 400 && error.status < 500) return false;
  return failureCount < 1;
}

interface RecipeScreenProps {
  recipeId: string;
}

export function RecipeScreen({ recipeId }: RecipeScreenProps) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<"view" | "edit">("view");
  // The servings the stepper shows, or null for the saved servings. Never saved.
  const [servingsTarget, setServingsTarget] = useState<number | null>(null);

  const recipeQuery = useQuery({
    queryKey: ["recipe", recipeId],
    queryFn: () => getRecipe(createApiClient(), recipeId),
    retry: (failureCount, error) => !isRecipeNotFound(error) && retryOnlyTransient(failureCount, error),
  });
  const recipe = recipeQuery.data;

  // Scaled quantities: GET with ?servings=, only when the stepper is away from the saved value.
  const scalingTarget =
    recipe && servingsTarget !== null && recipe.servings !== null && servingsTarget !== recipe.servings
      ? servingsTarget
      : null;
  const scaledQuery = useQuery({
    queryKey: ["recipe", recipeId, "servings", scalingTarget],
    queryFn: () => getRecipe(createApiClient(), recipeId, scalingTarget ?? undefined),
    enabled: scalingTarget !== null,
    placeholderData: keepPreviousData,
    retry: retryOnlyTransient,
  });

  const saveMutation = useMutation({
    mutationFn: (patch: RecipePatch) => patchRecipe(createApiClient(), recipeId, patch),
    onSuccess: (updated) => {
      queryClient.setQueryData(["recipe", recipeId], updated);
      queryClient.removeQueries({ queryKey: ["recipe", recipeId, "servings"] });
      void queryClient.invalidateQueries({ queryKey: ["recipes"] });
      setServingsTarget(null);
      setMode("view");
    },
  });

  const deleteMutation = useMutation({
    mutationFn: () => deleteRecipe(createApiClient(), recipeId),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ["recipe", recipeId] });
      void queryClient.invalidateQueries({ queryKey: ["recipes"] });
      router.push("/library");
    },
  });

  if (recipeQuery.isPending) {
    return (
      <p role="status" className="py-12 text-base text-muted">
        Loading recipe...
      </p>
    );
  }

  if (recipeQuery.isError || !recipe) {
    if (isRecipeNotFound(recipeQuery.error)) return <NotFound />;
    return (
      <div role="alert" className="flex flex-col items-start gap-4 py-12">
        <p className="text-base">{LOAD_FAILED}</p>
        <Button variant="outline" onClick={() => void recipeQuery.refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  const scalingPending =
    scalingTarget !== null && (!scaledQuery.data || scaledQuery.data.servings !== scalingTarget);
  // A failed scale request falls back to the saved quantities and servings, so the labels match.
  const scaleFailed = scalingTarget !== null && scaledQuery.isError;
  const shown = scalingTarget === null || scaleFailed ? recipe : (scaledQuery.data ?? recipe);

  const handleSave = (form: RecipeForm) => {
    const patch = buildRecipePatch(recipe, form);
    if (Object.keys(patch).length === 0) {
      saveMutation.reset();
      setMode("view");
      return;
    }
    saveMutation.mutate(patch);
  };

  function handleCancel() {
    saveMutation.reset();
    setMode("view");
  }

  return (
    <div className="flex flex-col gap-8">
      <div className="flex items-center justify-between gap-3">
        <Link
          href="/library"
          className="inline-flex min-h-11 items-center gap-2 text-sm font-medium text-muted hover:text-foreground"
        >
          <ArrowLeft className="size-4" aria-hidden="true" />
          Library
        </Link>
        {mode === "view" ? (
          <Button onClick={() => setMode("edit")}>
            <Pencil />
            Edit
          </Button>
        ) : null}
      </div>

      {mode === "view" ? (
        <RecipeReadView
          recipe={recipe}
          shown={shown}
          servingsTarget={scaleFailed ? null : servingsTarget}
          scaling={scalingPending}
          onServingsChange={(value) =>
            setServingsTarget(recipe.servings === value ? null : clampServings(value))
          }
        />
      ) : (
        <RecipeEditor
          initialForm={() => formFromRecipe(recipe)}
          saving={saveMutation.isPending}
          saveError={saveMutation.isError ? saveErrorMessage(saveMutation.error) : null}
          onSave={handleSave}
          onCancel={handleCancel}
        />
      )}

      {scaleFailed ? (
        <p role="alert" className="text-sm text-accent">
          We could not scale this recipe. Showing the saved amounts.
        </p>
      ) : null}

      <DeleteRecipeControl
        pending={deleteMutation.isPending}
        error={deleteMutation.isError ? deleteErrorMessage(deleteMutation.error) : null}
        notFound={deleteMutation.isError && isRecipeNotFound(deleteMutation.error)}
        onConfirm={() => deleteMutation.mutate()}
      />
    </div>
  );
}

function saveErrorMessage(error: unknown): string {
  if (error instanceof RecipeRequestError && error.status === 422) {
    return `${SAVE_REJECTED} Check the fields and try again.`;
  }
  return SAVE_FAILED;
}

function deleteErrorMessage(error: unknown): string {
  if (error instanceof RecipeRequestError && error.status === 409) return RECIPE_IN_MEAL_PLAN;
  return DELETE_FAILED;
}

function NotFound() {
  return (
    <section className="flex flex-col items-start gap-4 py-12">
      <h1 className="font-serif text-3xl font-semibold tracking-tight">Recipe not found.</h1>
      <Link href="/library" className="font-medium text-primary underline underline-offset-4">
        Back to library
      </Link>
    </section>
  );
}

function DeleteRecipeControl({
  pending,
  error,
  notFound,
  onConfirm,
}: {
  pending: boolean;
  error: string | null;
  notFound: boolean;
  onConfirm: () => void;
}) {
  const [confirming, setConfirming] = useState(false);

  if (notFound) return <NotFound />;

  if (!confirming) {
    return (
      <div className="flex flex-col gap-3 border-t border-border pt-6">
        {error ? (
          <p role="alert" className="text-sm text-accent">
            {error}
          </p>
        ) : null}
        <Button variant="outline" className="w-full text-accent" onClick={() => setConfirming(true)}>
          Delete recipe
        </Button>
      </div>
    );
  }

  return (
    <div role="alertdialog" aria-labelledby="delete-confirm-title" className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4">
      <p id="delete-confirm-title" className="font-medium">
        Delete this recipe?
      </p>
      <p className="text-sm text-muted">This cannot be undone.</p>
      {error ? (
        <p role="alert" className="text-sm text-accent">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap gap-3">
        <Button className="flex-1" onClick={onConfirm} disabled={pending}>
          {pending ? "Deleting..." : "Yes, delete"}
        </Button>
        <Button variant="outline" onClick={() => setConfirming(false)} disabled={pending}>
          Cancel
        </Button>
      </div>
    </div>
  );
}
