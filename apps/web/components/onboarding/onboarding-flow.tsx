"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { STEP_COPY, StepFields } from "@/components/onboarding/onboarding-steps";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { createApiClient } from "@/lib/api-client";
import {
  BLANK_FORM,
  STEP_IDS,
  firstInvalidStep,
  formFromProfile,
  hasErrors,
  toProfileBody,
  validateStep,
  type FieldErrors,
  type OnboardingForm,
} from "@/lib/onboarding/profile-form";

import type { components } from "@mise/api-client";

type ProfileOut = components["schemas"]["ProfileOut"];

const LAST_INDEX = STEP_IDS.length - 1;
const SAVE_FAILED = "We could not save your profile. Check your connection and try again.";
const SAVE_REJECTED = "Some answers were not accepted. Check each step and try again.";
const LOAD_FAILED = "We could not load your profile.";

type LoadStatus = "loading" | "ready" | "error";

export function OnboardingFlow() {
  const router = useRouter();
  const [loadStatus, setLoadStatus] = useState<LoadStatus>("loading");
  const [reloadKey, setReloadKey] = useState(0);
  // The saved profile, kept only so a save does not erase fields this flow does not edit.
  const [existing, setExisting] = useState<ProfileOut | null>(null);
  const [form, setForm] = useState<OnboardingForm>(BLANK_FORM);
  const [stepIndex, setStepIndex] = useState(0);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // Prefill from GET /v1/profile. A 404 means a new user, so the blank form stays.
  useEffect(() => {
    let cancelled = false;

    async function load() {
      setLoadStatus("loading");
      try {
        const { data, response } = await createApiClient().GET("/v1/profile");
        if (cancelled) return;
        if (data) {
          setExisting(data);
          setForm(formFromProfile(data));
        } else if (response.status !== 404) {
          throw new Error("Unexpected response while loading the profile.");
        }
        setLoadStatus("ready");
      } catch {
        if (!cancelled) setLoadStatus("error");
      }
    }

    void load();
    return () => {
      cancelled = true;
    };
  }, [reloadKey]);

  function update(patch: Partial<OnboardingForm>) {
    setForm((current) => ({ ...current, ...patch }));
    setErrors({});
  }

  function goNext() {
    const step = STEP_IDS[stepIndex];
    if (!step) return;
    const stepErrors = validateStep(step, form);
    if (hasErrors(stepErrors)) {
      setErrors(stepErrors);
      return;
    }
    setErrors({});
    setStepIndex(Math.min(stepIndex + 1, LAST_INDEX));
  }

  function goBack() {
    setErrors({});
    setSaveError(null);
    setStepIndex(Math.max(stepIndex - 1, 0));
  }

  async function save() {
    // Re-check every step, so a stale step cannot be saved past the disclaimer.
    const invalid = firstInvalidStep(form);
    if (invalid) {
      setStepIndex(STEP_IDS.indexOf(invalid.step));
      setErrors(invalid.errors);
      return;
    }

    setSaving(true);
    setSaveError(null);
    try {
      const body = toProfileBody(form, existing);
      const { error, response } = await createApiClient().PUT("/v1/profile", { body });
      if (error) {
        setSaveError(response.status === 422 ? SAVE_REJECTED : SAVE_FAILED);
        setSaving(false);
        return;
      }
      // Clear all personal state before leaving the page. Nothing is persisted client-side.
      setForm(BLANK_FORM);
      setExisting(null);
      router.replace("/");
    } catch {
      setSaveError(SAVE_FAILED);
      setSaving(false);
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    if (stepIndex === LAST_INDEX) {
      void save();
    } else {
      goNext();
    }
  }

  const isLast = stepIndex === LAST_INDEX;
  const copy = STEP_COPY[STEP_IDS[stepIndex] ?? "household"];

  if (loadStatus !== "ready") {
    return (
      <section className="mx-auto flex w-full max-w-xl flex-col gap-6">
        <PageTitle />
        <Card>
          <CardHeader>
            <CardTitle>{loadStatus === "loading" ? "Loading your profile" : LOAD_FAILED}</CardTitle>
            {loadStatus === "error" ? (
              <CardDescription>The form stays hidden so a save cannot overwrite your saved profile by mistake.</CardDescription>
            ) : null}
          </CardHeader>
          {loadStatus === "error" ? (
            <CardContent>
              <Button type="button" variant="outline" className="h-11" onClick={() => setReloadKey((k) => k + 1)}>
                Try again
              </Button>
            </CardContent>
          ) : null}
        </Card>
      </section>
    );
  }

  return (
    <section className="mx-auto flex w-full max-w-xl flex-col gap-6">
      <PageTitle />

      <div className="flex flex-col gap-2">
        <p className="text-sm text-muted">
          Step {stepIndex + 1} of {STEP_IDS.length}
        </p>
        <div
          role="progressbar"
          aria-label="Onboarding progress"
          aria-valuemin={1}
          aria-valuemax={STEP_IDS.length}
          aria-valuenow={stepIndex + 1}
          className="h-2 w-full overflow-hidden rounded-full bg-border"
        >
          <div
            className="h-full bg-primary transition-[width]"
            style={{ width: `${((stepIndex + 1) / STEP_IDS.length) * 100}%` }}
          />
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-2xl">{copy.title}</CardTitle>
          <CardDescription>{copy.description}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} noValidate className="flex flex-col gap-8">
            <StepFields
              step={STEP_IDS[stepIndex] ?? "household"}
              form={form}
              errors={errors}
              onChange={update}
            />

            {saveError ? (
              <p role="alert" className="text-sm text-accent">
                {saveError}
              </p>
            ) : null}

            <div className="flex items-center justify-between gap-3">
              <Button
                type="button"
                variant="outline"
                className="h-11"
                onClick={goBack}
                disabled={stepIndex === 0 || saving}
              >
                Back
              </Button>
              <Button
                type="submit"
                className="h-11 min-w-36"
                disabled={saving || (isLast && !form.acknowledged)}
              >
                {isLast ? (saving ? "Saving..." : "Save profile") : "Next"}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </section>
  );
}

function PageTitle() {
  return (
    <h1 className="font-serif text-3xl leading-tight font-semibold tracking-tight md:text-4xl">
      Set up your profile
    </h1>
  );
}
