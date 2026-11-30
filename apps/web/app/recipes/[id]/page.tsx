import type { Metadata } from "next";

import { RecipeScreen } from "@/components/recipes/recipe-screen";

export const metadata: Metadata = { title: "Recipe" };

// Protected by middleware.ts: signed-out visitors are sent to /login first.
// A recipe that is not the caller's renders "Recipe not found." (the API answers 404).
export default async function RecipePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <RecipeScreen recipeId={id} />;
}
