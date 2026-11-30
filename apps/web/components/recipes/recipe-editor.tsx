"use client";

import { ArrowDown, ArrowUp, Plus, Trash2, X } from "lucide-react";
import { useId, useState, type KeyboardEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { CUISINE_OPTIONS } from "@/lib/onboarding/profile-form";
import {
  COMMON_UNITS,
  SERVINGS_MAX,
  SERVINGS_MIN,
  moveItem,
  nextRowKey,
  normalizeTags,
  validateRecipeForm,
  type FormErrors,
  type IngredientRow,
  type RecipeForm,
  type StepRow,
} from "@/lib/recipes/recipe-form";

const TEXTAREA_CLASS =
  "flex min-h-24 w-full min-w-0 rounded-card border border-input bg-surface px-4 py-3 text-base text-foreground placeholder:text-muted-foreground outline-none transition-colors focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 md:text-sm";
const SELECT_CLASS =
  "flex h-11 w-full min-w-0 rounded-full border border-input bg-surface px-4 text-base text-foreground outline-none transition-colors focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 md:text-sm";
const ERROR_RING = "border-accent";

interface RecipeEditorProps {
  initialForm: () => RecipeForm;
  saveLabel?: string;
  saving: boolean;
  saveDisabled?: boolean;
  saveError: string | null;
  /** Called only with a form that passed validation. */
  onSave: (form: RecipeForm) => void;
  onCancel: () => void;
}

export function RecipeEditor({
  initialForm,
  saveLabel = "Save changes",
  saving,
  saveDisabled,
  saveError,
  onSave,
  onCancel,
}: RecipeEditorProps) {
  const [form, setForm] = useState(initialForm);
  const [submitted, setSubmitted] = useState(false);
  // Errors show after the first save attempt, then track the form as it changes.
  const errors: FormErrors = submitted ? validateRecipeForm(form) : {};
  const hasErrors = Object.keys(errors).length > 0;

  function update<K extends keyof RecipeForm>(field: K, value: RecipeForm[K]) {
    setForm((current) => ({ ...current, [field]: value }));
  }

  function updateIngredient(key: string, patch: Partial<IngredientRow>) {
    setForm((current) => ({
      ...current,
      ingredients: current.ingredients.map((row) => (row.key === key ? { ...row, ...patch } : row)),
    }));
  }

  function updateStep(key: string, patch: Partial<StepRow>) {
    setForm((current) => ({
      ...current,
      steps: current.steps.map((row) => (row.key === key ? { ...row, ...patch } : row)),
    }));
  }

  function handleSave() {
    setSubmitted(true);
    if (Object.keys(validateRecipeForm(form)).length === 0) {
      onSave(form);
    }
  }

  return (
    <div className="flex flex-col gap-8">
      <datalist id="recipe-units">
        {COMMON_UNITS.map((unit) => (
          <option key={unit} value={unit} />
        ))}
      </datalist>

      <section aria-labelledby="editor-details" className="flex flex-col gap-4">
        <h2 id="editor-details" className="font-serif text-xl font-semibold">
          Details
        </h2>

        <Field id="recipe-title" label="Title" error={errors.title}>
          <Input
            id="recipe-title"
            value={form.title}
            onChange={(e) => update("title", e.target.value)}
            aria-invalid={Boolean(errors.title)}
            className={errors.title ? ERROR_RING : undefined}
          />
        </Field>

        <div className="grid grid-cols-2 gap-3">
          <Field id="recipe-servings" label="Servings" error={errors.servings} hint={`${SERVINGS_MIN} to ${SERVINGS_MAX}`}>
            <Input
              id="recipe-servings"
              inputMode="numeric"
              value={form.servings}
              onChange={(e) => update("servings", e.target.value)}
              aria-invalid={Boolean(errors.servings)}
              className={errors.servings ? ERROR_RING : undefined}
            />
          </Field>
          <Field id="recipe-cook" label="Cook time (min)" error={errors.cook_minutes}>
            <Input
              id="recipe-cook"
              inputMode="numeric"
              value={form.cook_minutes}
              onChange={(e) => update("cook_minutes", e.target.value)}
              aria-invalid={Boolean(errors.cook_minutes)}
              className={errors.cook_minutes ? ERROR_RING : undefined}
            />
          </Field>
        </div>

        <CuisineField
          value={form.cuisine}
          error={errors.cuisine}
          onChange={(value) => update("cuisine", value)}
        />

        <TagInput
          label="Flavor tags"
          tags={form.flavor_tags}
          error={errors.flavor_tags}
          onChange={(tags) => update("flavor_tags", tags)}
        />
        <TagInput
          label="Texture tags"
          tags={form.texture_tags}
          error={errors.texture_tags}
          onChange={(tags) => update("texture_tags", tags)}
        />
        {errors.tags ? <p role="alert" className="text-sm text-accent">{errors.tags}</p> : null}

        <Field id="recipe-notes" label="Notes" error={errors.notes}>
          <textarea
            id="recipe-notes"
            className={TEXTAREA_CLASS}
            value={form.notes}
            onChange={(e) => update("notes", e.target.value)}
          />
        </Field>

        <div className="flex flex-col gap-4 rounded-card border border-border p-4">
          <label className="flex min-h-11 items-center gap-3 text-sm font-medium">
            <input
              type="checkbox"
              className="size-5 accent-primary"
              checked={form.yields_leftovers}
              onChange={(e) => update("yields_leftovers", e.target.checked)}
            />
            Makes leftovers
          </label>
          <div className="grid grid-cols-2 gap-3">
            <Field id="recipe-leftover-servings" label="Leftover servings" error={errors.leftover_servings}>
              <Input
                id="recipe-leftover-servings"
                inputMode="numeric"
                value={form.leftover_servings}
                onChange={(e) => update("leftover_servings", e.target.value)}
                aria-invalid={Boolean(errors.leftover_servings)}
                className={errors.leftover_servings ? ERROR_RING : undefined}
              />
            </Field>
          </div>
          <Field id="recipe-leftover-base" label="Leftover base tag" error={errors.leftover_base_tag}>
            <Input
              id="recipe-leftover-base"
              value={form.leftover_base_tag}
              onChange={(e) => update("leftover_base_tag", e.target.value)}
            />
          </Field>
          <Field id="recipe-consumes" label="Uses leftover tag" error={errors.consumes_leftover_tag}>
            <Input
              id="recipe-consumes"
              value={form.consumes_leftover_tag}
              onChange={(e) => update("consumes_leftover_tag", e.target.value)}
            />
          </Field>
        </div>
      </section>

      <section aria-labelledby="editor-ingredients" className="flex flex-col gap-3">
        <h2 id="editor-ingredients" className="font-serif text-xl font-semibold">
          Ingredients
        </h2>
        {errors.ingredients ? <p role="alert" className="text-sm text-accent">{errors.ingredients}</p> : null}
        <ol className="flex flex-col gap-3">
          {form.ingredients.map((row, index) => (
            <li key={row.key} className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4">
              <p className="text-sm font-medium text-muted">Ingredient {index + 1}</p>
              {row.unmatched ? (
                <p className="text-sm text-accent">No ingredient match. Check this line.</p>
              ) : null}
              <Field
                id={`${row.key}-raw`}
                label="Ingredient line"
                error={errors[`ingredient:${row.key}:raw_text`]}
              >
                <Input
                  id={`${row.key}-raw`}
                  value={row.raw_text}
                  onChange={(e) => updateIngredient(row.key, { raw_text: e.target.value })}
                  aria-invalid={Boolean(errors[`ingredient:${row.key}:raw_text`])}
                  className={errors[`ingredient:${row.key}:raw_text`] ? ERROR_RING : undefined}
                />
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field id={`${row.key}-qty`} label="Quantity" error={errors[`ingredient:${row.key}:qty`]}>
                  <Input
                    id={`${row.key}-qty`}
                    inputMode="decimal"
                    value={row.qty}
                    onChange={(e) => updateIngredient(row.key, { qty: e.target.value })}
                    aria-invalid={Boolean(errors[`ingredient:${row.key}:qty`])}
                    className={errors[`ingredient:${row.key}:qty`] ? ERROR_RING : undefined}
                  />
                </Field>
                <Field id={`${row.key}-unit`} label="Unit" error={errors[`ingredient:${row.key}:unit`]}>
                  <Input
                    id={`${row.key}-unit`}
                    list="recipe-units"
                    value={row.unit}
                    onChange={(e) => updateIngredient(row.key, { unit: e.target.value })}
                  />
                </Field>
              </div>
              <Field id={`${row.key}-prep`} label="Prep note" error={errors[`ingredient:${row.key}:prep_note`]}>
                <Input
                  id={`${row.key}-prep`}
                  value={row.prep_note}
                  onChange={(e) => updateIngredient(row.key, { prep_note: e.target.value })}
                />
              </Field>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="flex min-h-11 items-center gap-3 text-sm font-medium">
                  <input
                    type="checkbox"
                    className="size-5 accent-primary"
                    checked={row.optional}
                    onChange={(e) => updateIngredient(row.key, { optional: e.target.checked })}
                  />
                  Optional
                </label>
                <RowControls
                  label={`ingredient ${index + 1}`}
                  isFirst={index === 0}
                  isLast={index === form.ingredients.length - 1}
                  onUp={() => update("ingredients", moveItem(form.ingredients, index, -1))}
                  onDown={() => update("ingredients", moveItem(form.ingredients, index, 1))}
                  onRemove={() =>
                    update(
                      "ingredients",
                      form.ingredients.filter((item) => item.key !== row.key),
                    )
                  }
                />
              </div>
            </li>
          ))}
        </ol>
        <Button
          variant="outline"
          className="w-full"
          onClick={() =>
            update("ingredients", [
              ...form.ingredients,
              { key: nextRowKey("ing"), id: null, raw_text: "", qty: "", unit: "", prep_note: "", optional: false },
            ])
          }
        >
          <Plus />
          Add ingredient
        </Button>
      </section>

      <section aria-labelledby="editor-steps" className="flex flex-col gap-3">
        <h2 id="editor-steps" className="font-serif text-xl font-semibold">
          Steps
        </h2>
        {errors.steps ? <p role="alert" className="text-sm text-accent">{errors.steps}</p> : null}
        <ol className="flex flex-col gap-3">
          {form.steps.map((row, index) => (
            <li key={row.key} className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4">
              <Field
                id={`${row.key}-text`}
                label={`Step ${index + 1}`}
                error={errors[`step:${row.key}:text`]}
              >
                <textarea
                  id={`${row.key}-text`}
                  className={TEXTAREA_CLASS}
                  value={row.text}
                  onChange={(e) => updateStep(row.key, { text: e.target.value })}
                  aria-invalid={Boolean(errors[`step:${row.key}:text`])}
                />
              </Field>
              <div className="flex items-center justify-end">
                <RowControls
                  label={`step ${index + 1}`}
                  isFirst={index === 0}
                  isLast={index === form.steps.length - 1}
                  onUp={() => update("steps", moveItem(form.steps, index, -1))}
                  onDown={() => update("steps", moveItem(form.steps, index, 1))}
                  onRemove={() =>
                    update(
                      "steps",
                      form.steps.filter((item) => item.key !== row.key),
                    )
                  }
                />
              </div>
            </li>
          ))}
        </ol>
        <Button
          variant="outline"
          className="w-full"
          onClick={() =>
            update("steps", [...form.steps, { key: nextRowKey("step"), text: "", timer_seconds: null }])
          }
        >
          <Plus />
          Add step
        </Button>
      </section>

      <div className="flex flex-col gap-3 border-t border-border pt-5">
        {submitted && hasErrors ? (
          <p role="alert" className="text-sm text-accent">
            Fix the highlighted fields to save.
          </p>
        ) : null}
        {saveError ? (
          <p role="alert" className="text-sm text-accent">
            {saveError} Your edits are still here.
          </p>
        ) : null}
        <div className="flex flex-wrap gap-3">
          <Button className="flex-1" onClick={handleSave} disabled={saving || saveDisabled}>
            {saving ? "Saving..." : saveLabel}
          </Button>
          <Button variant="outline" onClick={onCancel} disabled={saving}>
            Cancel
          </Button>
        </div>
      </div>
    </div>
  );
}

function Field({
  id,
  label,
  error,
  hint,
  children,
}: {
  id: string;
  label: string;
  error?: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      {children}
      {error ? (
        <p id={`${id}-error`} role="alert" className="text-sm text-accent">
          {error}
        </p>
      ) : hint ? (
        <p className="text-xs text-muted">{hint}</p>
      ) : null}
    </div>
  );
}

function CuisineField({
  value,
  error,
  onChange,
}: {
  value: string;
  error?: string;
  onChange: (value: string) => void;
}) {
  const id = useId();
  // A stored cuisine outside the list (extracted text) stays selectable, so saving does not drop it.
  const known = CUISINE_OPTIONS.some((option) => option.value === value);
  return (
    <Field id={id} label="Cuisine" error={error}>
      <select id={id} className={SELECT_CLASS} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">No cuisine</option>
        {value !== "" && !known ? <option value={value}>{value}</option> : null}
        {CUISINE_OPTIONS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </Field>
  );
}

function RowControls({
  label,
  isFirst,
  isLast,
  onUp,
  onDown,
  onRemove,
}: {
  label: string;
  isFirst: boolean;
  isLast: boolean;
  onUp: () => void;
  onDown: () => void;
  onRemove: () => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <Button variant="outline" size="icon" aria-label={`Move ${label} up`} disabled={isFirst} onClick={onUp}>
        <ArrowUp />
      </Button>
      <Button variant="outline" size="icon" aria-label={`Move ${label} down`} disabled={isLast} onClick={onDown}>
        <ArrowDown />
      </Button>
      <Button variant="outline" size="icon" aria-label={`Remove ${label}`} onClick={onRemove}>
        <Trash2 />
      </Button>
    </div>
  );
}

function TagInput({
  label,
  tags,
  error,
  onChange,
}: {
  label: string;
  tags: string[];
  error?: string;
  onChange: (tags: string[]) => void;
}) {
  const id = useId();
  const [draft, setDraft] = useState("");

  function add() {
    const next = normalizeTags([...tags, draft]);
    if (draft.trim() !== "" && next.length !== tags.length) onChange(next);
    setDraft("");
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter") {
      event.preventDefault();
      add();
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <Field id={id} label={label} error={error}>
        <div className="flex gap-2">
          <Input
            id={id}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKeyDown}
          />
          <Button variant="outline" onClick={add} aria-label={`Add ${label.toLowerCase()} to list`}>
            Add
          </Button>
        </div>
      </Field>
      {tags.length > 0 ? (
        <ul className="flex flex-wrap gap-2">
          {tags.map((tag) => (
            <li key={tag} className="flex items-center gap-1 rounded-chip border border-border bg-surface ps-3 pe-1 text-sm">
              <span>{tag}</span>
              <button
                type="button"
                aria-label={`Remove ${tag}`}
                onClick={() => onChange(tags.filter((item) => item !== tag))}
                className="flex size-11 items-center justify-center rounded-full"
              >
                <X className="size-4" />
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
