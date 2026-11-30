"use client";

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";

// Mirrors MAX_TEXT_CHARS in apps/api/src/mise/extraction/structurer.py.
const MAX_TEXT_CHARS = 6000;

export function RecipeTextForm({
  text,
  onChange,
  onSubmit,
  label,
  pending,
  disabled,
  error,
}: {
  text: string;
  onChange: (text: string) => void;
  onSubmit: (text: string) => void;
  label: string;
  pending: boolean;
  disabled: boolean;
  error: string | null;
}) {
  const id = useId();
  const [validationError, setValidationError] = useState<string | null>(null);

  return (
    <form
      noValidate
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (disabled) return;
        const value = text.trim();
        if (!value || [...value].length > MAX_TEXT_CHARS || value.includes("\0")) {
          setValidationError(
            !value ? "Paste the caption or recipe text." :
            value.includes("\0") ? "Remove any null characters from the pasted text." :
            `Keep the text to ${MAX_TEXT_CHARS.toLocaleString("en-US")} characters or fewer.`,
          );
          return;
        }
        setValidationError(null);
        onSubmit(value);
      }}
    >
      <label htmlFor={id} className="text-sm font-medium">Caption or recipe text</label>
      <p id={`${id}-hint`} className="text-sm text-muted">Include the ingredients and cooking steps if you have them.</p>
      <textarea
        id={id}
        name="recipeText"
        className="min-h-36 w-full rounded-card border border-input bg-surface px-4 py-3 text-base outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50"
        required
        disabled={disabled}
        aria-invalid={Boolean(validationError)}
        aria-describedby={validationError ? `${id}-hint ${id}-error` : `${id}-hint`}
        value={text}
        onChange={(event) => {
          setValidationError(null);
          onChange(event.target.value);
        }}
      />
      {validationError || error ? (
        <p id={`${id}-error`} role="alert" className="text-sm text-accent">
          {validationError ?? error}
        </p>
      ) : null}
      <Button className="sm:self-start" type="submit" disabled={disabled}>
        {pending ? "Submitting…" : label}
      </Button>
    </form>
  );
}
