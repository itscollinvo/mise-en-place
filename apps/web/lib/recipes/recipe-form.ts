// Recipe view and editor model: form state, validation, and the PATCH body builder.
// No React and no Next runtime imports, so it is unit-testable.
//
// Limits mirror apps/api/src/mise/schemas/recipes.py. Types come from the generated client
// (packages/api-client), so a schema change shows up as a type error here.

import type { components } from "@mise/api-client";

export type RecipeOut = components["schemas"]["RecipeOut"];
export type RecipePatch = components["schemas"]["RecipePatch"];
export type IngredientOut = components["schemas"]["IngredientOut"];
export type StepOut = components["schemas"]["StepOut"];

/** Mirrors COMMON_UNITS in apps/api/src/mise/schemas/recipes.py. Suggestions only; the API stores any text. */
export const COMMON_UNITS = [
  "tsp",
  "tbsp",
  "cup",
  "fl oz",
  "pint",
  "quart",
  "gallon",
  "ml",
  "l",
  "oz",
  "lb",
  "g",
  "kg",
  "each",
  "clove",
  "bunch",
  "can",
  "pinch",
  "slice",
  "package",
] as const;

export const SERVINGS_MIN = 1;
export const SERVINGS_MAX = 24;
export const QTY_MAX = 9_999_999;
export const QTY_MAX_DECIMALS = 3;
export const TITLE_MAX = 200;
export const CUISINE_MAX = 50;
export const TAG_MAX = 40;
export const TAG_MAX_COUNT = 20;
export const INGREDIENT_RAW_MAX = 200;
export const UNIT_MAX = 32;
export const PREP_NOTE_MAX = 200;
export const STEP_TEXT_MAX = 2000;
export const LIST_MAX = 100;
export const NOTES_MAX = 5000;
export const COOK_MINUTES_MAX = 1440;

export const MSG = {
  titleRequired: "Enter a title.",
  titleTooLong: `Keep the title to ${TITLE_MAX} characters or fewer.`,
  servings: `Servings must be a whole number from ${SERVINGS_MIN} to ${SERVINGS_MAX}.`,
  qtyNegative: "Quantity cannot be negative.",
  qtyNotNumber: "Enter a number, such as 1 or 0.5.",
  qtyDecimals: `Use at most ${QTY_MAX_DECIMALS} decimal places.`,
  qtyTooLarge: "Quantity is too large.",
  rawRequired: "Enter the ingredient line.",
  rawTooLong: `Keep the ingredient line to ${INGREDIENT_RAW_MAX} characters or fewer.`,
  unitTooLong: `Keep the unit to ${UNIT_MAX} characters or fewer.`,
  prepTooLong: `Keep the prep note to ${PREP_NOTE_MAX} characters or fewer.`,
  stepRequired: "Enter the step text.",
  stepTooLong: `Keep each step to ${STEP_TEXT_MAX} characters or fewer.`,
  ingredientsRequired: "Add at least one ingredient.",
  stepsRequired: "Add at least one step.",
  tagTooLong: `Keep each tag to ${TAG_MAX} characters or fewer.`,
  tagCount: `Use at most ${TAG_MAX_COUNT} tags in each list.`,
  cookMinutes: `Cook time must be a whole number from 0 to ${COOK_MINUTES_MAX}.`,
  textTooLong: "Keep this under the length limit.",
  listTooLong: `Keep each list to ${LIST_MAX} items or fewer.`,
} as const;

export interface IngredientRow {
  /** Client-side React key. Not sent to the API. */
  key: string;
  /** The server id of an existing line, or null for a new line. */
  id: string | null;
  raw_text: string;
  qty: string;
  unit: string;
  prep_note: string;
  optional: boolean;
  unmatched?: boolean;
}

export interface StepRow {
  key: string;
  text: string;
  /** Not editable in the MVP editor. Kept so saving steps does not drop the timer. */
  timer_seconds: number | null;
}

export interface RecipeForm {
  title: string;
  servings: string;
  cuisine: string;
  flavor_tags: string[];
  texture_tags: string[];
  cook_minutes: string;
  notes: string;
  yields_leftovers: boolean;
  leftover_servings: string;
  leftover_base_tag: string;
  consumes_leftover_tag: string;
  ingredients: IngredientRow[];
  steps: StepRow[];
}

/** Error messages keyed by field path, for example "title", "ingredient:k3:qty", "steps". */
export type FormErrors = Record<string, string>;

let rowSeq = 0;
/** Unique client-side key for a row. Module-level counter, so it works without crypto.randomUUID. */
export function nextRowKey(prefix: string): string {
  rowSeq += 1;
  return `${prefix}-${rowSeq}`;
}

/** Trim, and map an empty string to null. */
function nullIfBlank(value: string): string | null {
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

/** Trim tags, drop blanks, and remove duplicates, keeping the first occurrence (the API dedupes the same way). */
export function normalizeTags(tags: string[]): string[] {
  const out: string[] = [];
  for (const tag of tags) {
    const trimmed = tag.trim();
    if (trimmed !== "" && !out.includes(trimmed)) out.push(trimmed);
  }
  return out;
}

export type ParseResult<T> = { ok: true; value: T } | { ok: false; error: string };

/** "" is null. Otherwise a whole number from 1 to 24. */
export function parseServings(input: string): ParseResult<number | null> {
  const trimmed = input.trim();
  if (trimmed === "") return { ok: true, value: null };
  if (!/^\d+$/.test(trimmed)) return { ok: false, error: MSG.servings };
  const value = Number(trimmed);
  if (value < SERVINGS_MIN || value > SERVINGS_MAX) return { ok: false, error: MSG.servings };
  return { ok: true, value };
}

/** "" is null (salt to taste). Otherwise a non-negative number with at most 3 decimal places. */
export function parseQty(input: string): ParseResult<number | null> {
  const trimmed = input.trim();
  if (trimmed === "") return { ok: true, value: null };
  if (trimmed.startsWith("-")) return { ok: false, error: MSG.qtyNegative };
  if (!/^(\d+\.?\d*|\.\d+)$/.test(trimmed)) return { ok: false, error: MSG.qtyNotNumber };
  const decimals = trimmed.includes(".") ? (trimmed.split(".")[1] ?? "").length : 0;
  if (decimals > QTY_MAX_DECIMALS) return { ok: false, error: MSG.qtyDecimals };
  const value = Number(trimmed);
  if (value > QTY_MAX) return { ok: false, error: MSG.qtyTooLarge };
  return { ok: true, value };
}

/** "" is null. Otherwise a whole number of minutes from 0 to 1440. */
export function parseCookMinutes(input: string): ParseResult<number | null> {
  const trimmed = input.trim();
  if (trimmed === "") return { ok: true, value: null };
  if (!/^\d+$/.test(trimmed)) return { ok: false, error: MSG.cookMinutes };
  const value = Number(trimmed);
  if (value > COOK_MINUTES_MAX) return { ok: false, error: MSG.cookMinutes };
  return { ok: true, value };
}

/** The form value for a stored quantity. */
export function formatQtyInput(qty: number | null | undefined): string {
  if (qty === null || qty === undefined) return "";
  return String(qty);
}

type RecipeFormSource = Pick<
  RecipeOut,
  "title" | "servings" | "cuisine" | "flavor_tags" | "texture_tags" | "cook_minutes" |
    "yields_leftovers" | "leftover_servings" | "leftover_base_tag" | "consumes_leftover_tag"
> & {
  notes?: RecipeOut["notes"];
  ingredients: (Omit<IngredientOut, "id" | "position" | "canonical_name" | "ingredient_id"> & {
    id?: string;
  })[];
  steps: Pick<StepOut, "text" | "timer_seconds">[];
};

export function formFromRecipe(recipe: RecipeFormSource): RecipeForm {
  return {
    title: recipe.title,
    servings: recipe.servings === null ? "" : String(recipe.servings),
    cuisine: recipe.cuisine ?? "",
    flavor_tags: [...recipe.flavor_tags],
    texture_tags: [...recipe.texture_tags],
    cook_minutes: recipe.cook_minutes === null ? "" : String(recipe.cook_minutes),
    notes: recipe.notes ?? "",
    yields_leftovers: recipe.yields_leftovers,
    leftover_servings: recipe.leftover_servings === null ? "" : String(recipe.leftover_servings),
    leftover_base_tag: recipe.leftover_base_tag ?? "",
    consumes_leftover_tag: recipe.consumes_leftover_tag ?? "",
    ingredients: recipe.ingredients.map((line) => ({
      key: nextRowKey("ing"),
      id: line.id ?? null,
      raw_text: line.raw_text ?? "",
      qty: formatQtyInput(line.qty),
      unit: line.unit ?? "",
      prep_note: line.prep_note ?? "",
      optional: line.optional,
      unmatched: line.id === undefined && line.match_status === "unmatched",
    })),
    steps: recipe.steps.map((step) => ({
      key: nextRowKey("step"),
      text: step.text,
      timer_seconds: step.timer_seconds,
    })),
  };
}

/** Field-level checks that match the API's rules. Returns an empty object when the form may be saved. */
export function validateRecipeForm(form: RecipeForm): FormErrors {
  const errors: FormErrors = {};

  const title = form.title.trim();
  if (title === "") errors.title = MSG.titleRequired;
  else if (title.length > TITLE_MAX) errors.title = MSG.titleTooLong;

  const servings = parseServings(form.servings);
  if (!servings.ok) errors.servings = servings.error;

  if (form.cuisine.trim().length > CUISINE_MAX) errors.cuisine = MSG.textTooLong;

  if (normalizeTags(form.flavor_tags).length > TAG_MAX_COUNT) errors.flavor_tags = MSG.tagCount;
  if (normalizeTags(form.texture_tags).length > TAG_MAX_COUNT) errors.texture_tags = MSG.tagCount;
  for (const tag of [...form.flavor_tags, ...form.texture_tags]) {
    if (tag.trim().length > TAG_MAX) {
      errors.tags = MSG.tagTooLong;
      break;
    }
  }

  const cook = parseCookMinutes(form.cook_minutes);
  if (!cook.ok) errors.cook_minutes = cook.error;
  if (form.notes.trim().length > NOTES_MAX) errors.notes = MSG.textTooLong;

  const leftover = parseServings(form.leftover_servings);
  if (!leftover.ok) errors.leftover_servings = leftover.error;
  if (form.leftover_base_tag.trim().length > TAG_MAX) errors.leftover_base_tag = MSG.tagTooLong;
  if (form.consumes_leftover_tag.trim().length > TAG_MAX) {
    errors.consumes_leftover_tag = MSG.tagTooLong;
  }

  if (form.ingredients.length === 0) errors.ingredients = MSG.ingredientsRequired;
  if (form.ingredients.length > LIST_MAX) errors.ingredients = MSG.listTooLong;
  for (const row of form.ingredients) {
    const raw = row.raw_text.trim();
    if (raw === "") errors[`ingredient:${row.key}:raw_text`] = MSG.rawRequired;
    else if (raw.length > INGREDIENT_RAW_MAX) errors[`ingredient:${row.key}:raw_text`] = MSG.rawTooLong;

    const qty = parseQty(row.qty);
    if (!qty.ok) errors[`ingredient:${row.key}:qty`] = qty.error;

    if (row.unit.trim().length > UNIT_MAX) errors[`ingredient:${row.key}:unit`] = MSG.unitTooLong;
    if (row.prep_note.trim().length > PREP_NOTE_MAX) {
      errors[`ingredient:${row.key}:prep_note`] = MSG.prepTooLong;
    }
  }

  if (form.steps.length === 0) errors.steps = MSG.stepsRequired;
  if (form.steps.length > LIST_MAX) errors.steps = MSG.listTooLong;
  for (const step of form.steps) {
    const text = step.text.trim();
    if (text === "") errors[`step:${step.key}:text`] = MSG.stepRequired;
    else if (text.length > STEP_TEXT_MAX) errors[`step:${step.key}:text`] = MSG.stepTooLong;
  }

  return errors;
}

interface IngredientPayload {
  id: string | null;
  raw_text: string;
  qty: number | null;
  unit: string | null;
  prep_note: string | null;
  optional: boolean;
}

interface StepPayload {
  text: string;
  timer_seconds: number | null;
}

/** Only called after validation, so the quantity parses. */
function ingredientPayloadFromForm(row: IngredientRow): IngredientPayload {
  const qty = parseQty(row.qty);
  return {
    id: row.id,
    raw_text: row.raw_text.trim(),
    qty: qty.ok ? qty.value : null,
    unit: nullIfBlank(row.unit),
    prep_note: nullIfBlank(row.prep_note),
    optional: row.optional,
  };
}

function ingredientPayloadFromRecipe(line: IngredientOut): IngredientPayload {
  return {
    id: line.id,
    raw_text: (line.raw_text ?? "").trim(),
    qty: line.qty,
    unit: nullIfBlank(line.unit ?? ""),
    prep_note: nullIfBlank(line.prep_note ?? ""),
    optional: line.optional,
  };
}

function stepPayloadFromForm(step: StepRow): StepPayload {
  return { text: step.text.trim(), timer_seconds: step.timer_seconds };
}

function stepPayloadFromRecipe(step: StepOut): StepPayload {
  return { text: step.text, timer_seconds: step.timer_seconds };
}

/** All editable fields, for confirming an import after editor validation. */
export function buildRecipePayload(form: RecipeForm): components["schemas"]["RecipeCreate"] {
  const servings = parseServings(form.servings);
  const cook = parseCookMinutes(form.cook_minutes);
  const leftover = parseServings(form.leftover_servings);
  return {
    title: form.title.trim(),
    servings: servings.ok ? servings.value : null,
    cuisine: nullIfBlank(form.cuisine),
    flavor_tags: normalizeTags(form.flavor_tags),
    texture_tags: normalizeTags(form.texture_tags),
    cook_minutes: cook.ok ? cook.value : null,
    notes: nullIfBlank(form.notes),
    yields_leftovers: form.yields_leftovers,
    leftover_servings: leftover.ok ? leftover.value : null,
    leftover_base_tag: nullIfBlank(form.leftover_base_tag),
    consumes_leftover_tag: nullIfBlank(form.consumes_leftover_tag),
    ingredients: form.ingredients.map(ingredientPayloadFromForm),
    steps: form.steps.map(stepPayloadFromForm),
  };
}

/**
 * The PATCH body for a validated form. Only fields that differ from the saved recipe are included.
 * The ingredient and step lists are sent in full when either the lines or their order changed,
 * because the API replaces the whole list.
 */
export function buildRecipePatch(recipe: RecipeOut, form: RecipeForm): RecipePatch {
  const patch: RecipePatch = {};

  const title = form.title.trim();
  if (title !== recipe.title) patch.title = title;

  const servings = parseServings(form.servings);
  if (servings.ok && servings.value !== recipe.servings) patch.servings = servings.value;

  const cuisine = nullIfBlank(form.cuisine);
  if (cuisine !== (recipe.cuisine ?? null)) patch.cuisine = cuisine;

  const flavor = normalizeTags(form.flavor_tags);
  if (JSON.stringify(flavor) !== JSON.stringify(recipe.flavor_tags)) patch.flavor_tags = flavor;

  const texture = normalizeTags(form.texture_tags);
  if (JSON.stringify(texture) !== JSON.stringify(recipe.texture_tags)) patch.texture_tags = texture;

  const cook = parseCookMinutes(form.cook_minutes);
  if (cook.ok && cook.value !== recipe.cook_minutes) patch.cook_minutes = cook.value;

  const notes = nullIfBlank(form.notes);
  if (notes !== (recipe.notes ?? null)) patch.notes = notes;

  if (form.yields_leftovers !== recipe.yields_leftovers) {
    patch.yields_leftovers = form.yields_leftovers;
  }

  const leftover = parseServings(form.leftover_servings);
  if (leftover.ok && leftover.value !== recipe.leftover_servings) {
    patch.leftover_servings = leftover.value;
  }

  const baseTag = nullIfBlank(form.leftover_base_tag);
  if (baseTag !== (recipe.leftover_base_tag ?? null)) patch.leftover_base_tag = baseTag;

  const consumesTag = nullIfBlank(form.consumes_leftover_tag);
  if (consumesTag !== (recipe.consumes_leftover_tag ?? null)) {
    patch.consumes_leftover_tag = consumesTag;
  }

  const ingredients = form.ingredients.map(ingredientPayloadFromForm);
  const savedIngredients = recipe.ingredients.map(ingredientPayloadFromRecipe);
  if (JSON.stringify(ingredients) !== JSON.stringify(savedIngredients)) {
    patch.ingredients = ingredients;
  }

  const steps = form.steps.map(stepPayloadFromForm);
  const savedSteps = recipe.steps.map(stepPayloadFromRecipe);
  if (JSON.stringify(steps) !== JSON.stringify(savedSteps)) patch.steps = steps;

  return patch;
}

/**
 * Quantity for display. Snaps to common cooking fractions (1/8 steps and thirds) when close,
 * otherwise shows up to 2 decimal places with trailing zeros removed.
 */
export function formatQuantity(value: number): string {
  const FRACTIONS: [number, string][] = [
    [1 / 8, "1/8"],
    [1 / 4, "1/4"],
    [1 / 3, "1/3"],
    [3 / 8, "3/8"],
    [1 / 2, "1/2"],
    [5 / 8, "5/8"],
    [2 / 3, "2/3"],
    [3 / 4, "3/4"],
    [7 / 8, "7/8"],
  ];
  const whole = Math.floor(value + 1e-9);
  const rest = value - whole;
  if (rest < 0.01 || Math.abs(rest - 1) < 0.01) {
    const rounded = Math.round(value);
    return String(rounded);
  }
  for (const [fraction, label] of FRACTIONS) {
    if (Math.abs(rest - fraction) < 0.02) {
      return whole > 0 ? `${whole} ${label}` : label;
    }
  }
  return String(Number(value.toFixed(2)));
}

/** Returns a copy with the item at `index` moved one place up (-1) or down (+1). Out-of-range moves are no-ops. */
export function moveItem<T>(items: readonly T[], index: number, direction: -1 | 1): T[] {
  const target = index + direction;
  if (index < 0 || index >= items.length || target < 0 || target >= items.length) {
    return [...items];
  }
  const next = [...items];
  const [moved] = next.splice(index, 1);
  next.splice(target, 0, moved as T);
  return next;
}

/** Clamp a stepper value to the servings range. */
export function clampServings(value: number): number {
  return Math.min(SERVINGS_MAX, Math.max(SERVINGS_MIN, value));
}
