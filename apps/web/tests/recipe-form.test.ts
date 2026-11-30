import { describe, expect, it } from "vitest";

import {
  buildRecipePatch,
  formFromRecipe,
  formatQuantity,
  moveItem,
  normalizeTags,
  parseQty,
  parseServings,
  validateRecipeForm,
} from "@/lib/recipes/recipe-form";

import { makeRecipe } from "./recipe-fixture";

describe("parseQty", () => {
  it("treats blank as null (to taste) and accepts up to 3 decimal places", () => {
    expect(parseQty("")).toEqual({ ok: true, value: null });
    expect(parseQty("1.5")).toEqual({ ok: true, value: 1.5 });
    expect(parseQty("0.125")).toEqual({ ok: true, value: 0.125 });
    expect(parseQty("0")).toEqual({ ok: true, value: 0 });
  });

  it("rejects a negative quantity", () => {
    expect(parseQty("-1")).toEqual({ ok: false, error: "Quantity cannot be negative." });
  });

  it("rejects more than 3 decimal places", () => {
    expect(parseQty("1.2345")).toEqual({ ok: false, error: "Use at most 3 decimal places." });
  });

  it("rejects text and quantities too large for numeric(10,3)", () => {
    expect(parseQty("two").ok).toBe(false);
    expect(parseQty("1e3").ok).toBe(false);
    expect(parseQty("10000000").ok).toBe(false);
  });
});

describe("parseServings", () => {
  it("accepts whole numbers from 1 to 24 and blank", () => {
    expect(parseServings("1")).toEqual({ ok: true, value: 1 });
    expect(parseServings("24")).toEqual({ ok: true, value: 24 });
    expect(parseServings("")).toEqual({ ok: true, value: null });
  });

  it("rejects 0, 25, and fractions", () => {
    expect(parseServings("0").ok).toBe(false);
    expect(parseServings("25").ok).toBe(false);
    expect(parseServings("2.5").ok).toBe(false);
  });
});

describe("validateRecipeForm", () => {
  it("passes a recipe as loaded", () => {
    expect(validateRecipeForm(formFromRecipe(makeRecipe()))).toEqual({});
  });

  it("requires at least one ingredient and one step", () => {
    const form = formFromRecipe(makeRecipe({ ingredients: [], steps: [] }));
    const errors = validateRecipeForm(form);
    expect(errors.ingredients).toBe("Add at least one ingredient.");
    expect(errors.steps).toBe("Add at least one step.");
  });

  it("flags a negative quantity on the row", () => {
    const form = formFromRecipe(makeRecipe());
    const key = form.ingredients[0]!.key;
    form.ingredients[0]!.qty = "-1";
    expect(validateRecipeForm(form)[`ingredient:${key}:qty`]).toBe("Quantity cannot be negative.");
  });
});

describe("buildRecipePatch", () => {
  it("returns an empty object when nothing changed", () => {
    const recipe = makeRecipe();
    expect(buildRecipePatch(recipe, formFromRecipe(recipe))).toEqual({});
  });

  it("sends only the title when only the title changed", () => {
    const recipe = makeRecipe();
    const form = formFromRecipe(recipe);
    form.title = "Lemon roast chicken";
    expect(buildRecipePatch(recipe, form)).toEqual({ title: "Lemon roast chicken" });
  });

  it("sends null to clear a nullable field", () => {
    const recipe = makeRecipe();
    const form = formFromRecipe(recipe);
    form.cuisine = "";
    expect(buildRecipePatch(recipe, form)).toEqual({ cuisine: null });
  });

  it("sends the whole ingredient list with ids when one line changed, and keeps step timers", () => {
    const recipe = makeRecipe();
    const form = formFromRecipe(recipe);
    form.ingredients[1]!.raw_text = "1/2 tsp salt";
    const patch = buildRecipePatch(recipe, form);
    expect(Object.keys(patch)).toEqual(["ingredients"]);
    expect(patch.ingredients).toHaveLength(3);
    expect(patch.ingredients?.[0]?.id).toBe(recipe.ingredients[0]!.id);
    expect(patch.ingredients?.[1]?.raw_text).toBe("1/2 tsp salt");
  });

  it("sends the step list, with timers kept, when a step text changed", () => {
    const recipe = makeRecipe();
    const form = formFromRecipe(recipe);
    form.steps[0]!.text = "Season the chicken well.";
    expect(buildRecipePatch(recipe, form).steps).toEqual([
      { text: "Season the chicken well.", timer_seconds: null },
      { text: "Roast for 25 minutes.", timer_seconds: 1500 },
    ]);
  });

  it("sends the ingredient list when lines are reordered", () => {
    const recipe = makeRecipe();
    const form = formFromRecipe(recipe);
    form.ingredients = [form.ingredients[1]!, form.ingredients[0]!, form.ingredients[2]!];
    expect(Object.keys(buildRecipePatch(recipe, form))).toEqual(["ingredients"]);
  });
});

describe("normalizeTags", () => {
  it("trims, drops blanks, and removes duplicates", () => {
    expect(normalizeTags([" sweet ", "", "sweet", "sour"])).toEqual(["sweet", "sour"]);
  });
});

describe("moveItem", () => {
  it("moves an item up or down and ignores out-of-range moves", () => {
    expect(moveItem(["a", "b", "c"], 2, -1)).toEqual(["a", "c", "b"]);
    expect(moveItem(["a", "b", "c"], 0, 1)).toEqual(["b", "a", "c"]);
    expect(moveItem(["a", "b"], 0, -1)).toEqual(["a", "b"]);
  });
});

describe("formatQuantity", () => {
  it("shows common fractions and whole numbers", () => {
    expect(formatQuantity(2.5)).toBe("2 1/2");
    expect(formatQuantity(1 / 3)).toBe("1/3");
    expect(formatQuantity(1)).toBe("1");
    expect(formatQuantity(0.5)).toBe("1/2");
  });

  it("falls back to two decimal places", () => {
    expect(formatQuantity(1.05)).toBe("1.05");
  });
});
