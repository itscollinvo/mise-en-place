import { Minus, Plus } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ALLERGEN_OPTIONS,
  ALLERGY_DISCLAIMER,
  CUISINE_OPTIONS,
  DIET_OPTIONS,
  HOUSEHOLD_MAX,
  HOUSEHOLD_MIN,
  type Allergen,
  type Cuisine,
  type Diet,
  type FieldErrors,
  type Option,
  type OnboardingForm,
  type StepId,
} from "@/lib/onboarding/profile-form";
import { cn } from "@/lib/utils";

export const STEP_COPY: Record<StepId, { title: string; description: string }> = {
  household: {
    title: "Your household and budget",
    description: "How many people you cook for, and what you want to spend on dinners each week.",
  },
  zip: {
    title: "Where you shop",
    description: "Your ZIP code sets local grocery prices. We store only the ZIP, never your location.",
  },
  diet: {
    title: "Diet and allergies",
    description: "Pick anything that applies. Allergies are used to filter out recipes.",
  },
  preferences: {
    title: "Dislikes and cuisines",
    description: "Choose the cuisines you like most, and any you want the planner to avoid.",
  },
  disclaimer: {
    title: "Check your labels",
    description: "One last step before your profile is saved.",
  },
};

interface StepProps {
  form: OnboardingForm;
  errors: FieldErrors;
  onChange: (patch: Partial<OnboardingForm>) => void;
}

export function StepFields({ step, ...props }: StepProps & { step: StepId }) {
  switch (step) {
    case "household":
      return <HouseholdFields {...props} />;
    case "zip":
      return <ZipFields {...props} />;
    case "diet":
      return <DietFields {...props} />;
    case "preferences":
      return <PreferenceFields {...props} />;
    case "disclaimer":
      return <DisclaimerFields {...props} />;
  }
}

function FieldError({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <p id={id} role="alert" className="text-sm text-accent">
      {children}
    </p>
  );
}

function HouseholdFields({ form, errors, onChange }: StepProps) {
  const size = form.householdSize;
  return (
    <div className="flex flex-col gap-7">
      <div className="flex flex-col gap-3">
        <span id="household-label" className="text-sm font-medium">
          Household size
        </span>
        <div role="group" aria-labelledby="household-label" className="flex items-center gap-4">
          <Button
            type="button"
            variant="outline"
            size="icon"
            aria-label="Use one fewer person"
            disabled={size <= HOUSEHOLD_MIN}
            onClick={() => onChange({ householdSize: size - 1 })}
          >
            <Minus />
          </Button>
          <output aria-live="polite" className="min-w-16 text-center font-serif text-3xl font-semibold">
            {size}
          </output>
          <Button
            type="button"
            variant="outline"
            size="icon"
            aria-label="Add one person"
            disabled={size >= HOUSEHOLD_MAX}
            onClick={() => onChange({ householdSize: size + 1 })}
          >
            <Plus />
          </Button>
          <span className="text-sm text-muted">
            {HOUSEHOLD_MIN} to {HOUSEHOLD_MAX} people
          </span>
        </div>
        {errors.householdSize ? (
          <FieldError id="household-error">{errors.householdSize}</FieldError>
        ) : null}
      </div>

      <div className="flex flex-col gap-3">
        <label htmlFor="budget" className="text-sm font-medium">
          Weekly dinner budget (USD)
        </label>
        <div className="relative">
          <span
            aria-hidden="true"
            className="pointer-events-none absolute inset-y-0 left-5 flex items-center text-muted"
          >
            $
          </span>
          <Input
            id="budget"
            name="budget"
            inputMode="decimal"
            autoComplete="off"
            value={form.budgetDollars}
            onChange={(event) => onChange({ budgetDollars: event.target.value })}
            aria-invalid={errors.budgetDollars ? true : undefined}
            aria-describedby={errors.budgetDollars ? "budget-hint budget-error" : "budget-hint"}
            className="h-14 pl-9 text-base"
          />
        </div>
        <p id="budget-hint" className="text-sm text-muted">
          For dinners only. Minimum $0.01.
        </p>
        {errors.budgetDollars ? <FieldError id="budget-error">{errors.budgetDollars}</FieldError> : null}
      </div>
    </div>
  );
}

function ZipFields({ form, errors, onChange }: StepProps) {
  return (
    <div className="flex flex-col gap-3">
      <label htmlFor="zip" className="text-sm font-medium">
        ZIP code
      </label>
      <Input
        id="zip"
        name="zip"
        inputMode="numeric"
        autoComplete="postal-code"
        maxLength={5}
        value={form.zip}
        onChange={(event) => onChange({ zip: event.target.value.replace(/\D/g, "").slice(0, 5) })}
        aria-invalid={errors.zip ? true : undefined}
        aria-describedby={errors.zip ? "zip-hint zip-error" : "zip-hint"}
        className="h-14 text-base tracking-widest"
      />
      <p id="zip-hint" className="text-sm text-muted">
        Five digits.
      </p>
      {errors.zip ? <FieldError id="zip-error">{errors.zip}</FieldError> : null}
    </div>
  );
}

function DietFields({ form, onChange }: StepProps) {
  return (
    <div className="flex flex-col gap-8">
      <CheckboxGroup
        id="diet"
        legend="Diet"
        hint="Select any that apply, or none."
        options={DIET_OPTIONS}
        selected={form.diet}
        onChange={(diet: Diet[]) => onChange({ diet })}
      />
      <CheckboxGroup
        id="allergy"
        legend="Allergies"
        hint="Recipes with these ingredients are filtered out."
        options={ALLERGEN_OPTIONS}
        selected={form.allergies}
        onChange={(allergies: Allergen[]) => onChange({ allergies })}
      />
    </div>
  );
}

function PreferenceFields({ form, errors, onChange }: StepProps) {
  return (
    <div className="flex flex-col gap-8">
      <CheckboxGroup
        id="liked"
        legend="Favorite cuisines"
        hint="The planner leans toward these."
        options={CUISINE_OPTIONS}
        selected={form.likedCuisines}
        onChange={(likedCuisines: Cuisine[]) => onChange({ likedCuisines })}
      />
      <CheckboxGroup
        id="avoid"
        legend="Cuisines to avoid"
        hint="The planner skips these."
        options={CUISINE_OPTIONS}
        selected={form.avoidCuisines}
        onChange={(avoidCuisines: Cuisine[]) => onChange({ avoidCuisines })}
      />
      {errors.cuisines ? <FieldError id="cuisines-error">{errors.cuisines}</FieldError> : null}
    </div>
  );
}

function DisclaimerFields({ form, errors, onChange }: StepProps) {
  return (
    <div className="flex flex-col gap-6">
      <div role="note" className="rounded-card border border-accent/50 bg-surface p-5">
        <p className="font-serif text-lg font-semibold leading-snug">{ALLERGY_DISCLAIMER}</p>
      </div>
      <label className="flex min-h-11 cursor-pointer items-start gap-3 text-sm">
        <input
          id="acknowledge"
          type="checkbox"
          className="mt-0.5 size-4 shrink-0 accent-primary"
          checked={form.acknowledged}
          onChange={(event) => onChange({ acknowledged: event.target.checked })}
          aria-invalid={errors.acknowledged ? true : undefined}
          aria-describedby={errors.acknowledged ? "acknowledge-error" : undefined}
        />
        <span>I understand that I need to check ingredient labels myself, especially for my allergies.</span>
      </label>
      {errors.acknowledged ? (
        <FieldError id="acknowledge-error">{errors.acknowledged}</FieldError>
      ) : null}
    </div>
  );
}

function CheckboxGroup<T extends string>({
  id,
  legend,
  hint,
  options,
  selected,
  onChange,
}: {
  id: string;
  legend: string;
  hint: string;
  options: Option<T>[];
  selected: T[];
  onChange: (next: T[]) => void;
}) {
  function toggle(value: T, checked: boolean) {
    // Keep the schema's option order so the saved lists are stable.
    onChange(options.map((option) => option.value).filter((v) => (v === value ? checked : selected.includes(v))));
  }

  return (
    <fieldset className="flex flex-col gap-3">
      <legend className="text-sm font-medium">{legend}</legend>
      <p className="text-sm text-muted">{hint}</p>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        {options.map((option) => {
          const checked = selected.includes(option.value);
          const inputId = `${id}-${option.value}`;
          return (
            <label
              key={option.value}
              htmlFor={inputId}
              className={cn(
                "flex min-h-11 cursor-pointer items-center gap-3 rounded-chip border px-4 py-2 text-sm text-foreground transition-colors",
                checked ? "border-primary bg-primary/10" : "border-border bg-surface",
              )}
            >
              <input
                id={inputId}
                type="checkbox"
                className="size-4 shrink-0 accent-primary"
                checked={checked}
                onChange={(event) => toggle(option.value, event.target.checked)}
              />
              {option.label}
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
