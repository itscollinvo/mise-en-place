"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, LoaderCircle } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { RecipeEditor } from "@/components/recipes/recipe-editor";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  ImportRequestError,
  confirmImport,
  getImportJob,
  importErrorMessage,
  submitImportText,
  type ImportJob,
} from "@/lib/imports/requests";
import { buildRecipePayload, formFromRecipe, type RecipeForm } from "@/lib/recipes/recipe-form";

import { RecipeTextForm } from "./recipe-text-form";

const POLL_INTERVAL_MS = 1500;
// Matches the worker's threshold for requesting review.
const REVIEW_CONFIDENCE = 0.75;
const STATUS_LABELS: Record<ImportJob["status"], string> = {
  queued: "Waiting to start…",
  running: "Reading the recipe link…",
  structuring: "Writing the recipe draft…",
  needs_input: "More recipe details needed",
  succeeded: "Recipe draft ready",
  failed: "Import failed",
  cancelled: "Import cancelled",
};

const EMPTY_DRAFT = {
  title: "",
  servings: null,
  cuisine: null,
  flavor_tags: [],
  texture_tags: [],
  cook_minutes: null,
  yields_leftovers: false,
  leftover_servings: null,
  leftover_base_tag: null,
  consumes_leftover_tag: null,
  ingredients: [],
  steps: [],
};

function isProcessing(status: ImportJob["status"]) {
  return status === "queued" || status === "running" || status === "structuring";
}

function isMissing(error: unknown) {
  return error instanceof ImportRequestError && (error.status === 404 || error.status === 422);
}

export function ImportReview({ jobId }: { jobId: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const jobKey = ["job", jobId] as const;
  const query = useQuery({
    queryKey: jobKey,
    queryFn: ({ signal }) => getImportJob(jobId, signal),
    retry: (count, error) =>
      count < 1 && !(error instanceof ImportRequestError && error.status < 500),
    refetchInterval: ({ state }) =>
      state.status !== "error" && state.data && isProcessing(state.data.status)
        ? POLL_INTERVAL_MS
        : false,
  });
  const submitText = useMutation({
    mutationFn: (value: string) => submitImportText(jobId, value),
    onSuccess: async (job) => {
      await queryClient.cancelQueries({ queryKey: jobKey });
      queryClient.setQueryData(jobKey, job);
    },
  });
  const confirm = useMutation({
    mutationFn: (form: RecipeForm) => confirmImport(jobId, buildRecipePayload(form)),
    onSuccess: async ({ recipe_id }) => {
      await queryClient.cancelQueries({ queryKey: jobKey });
      queryClient.setQueryData<ImportJob>(jobKey, (job) =>
        job && { ...job, status: "succeeded", recipe_id },
      );
      void queryClient.invalidateQueries({ queryKey: ["recipes"] });
    },
  });

  const job = query.data;
  const recipeId = confirm.data?.recipe_id ?? job?.recipe_id;
  useEffect(() => {
    if (recipeId) router.replace(`/recipes/${encodeURIComponent(recipeId)}`);
  }, [recipeId, router]);

  const status = recipeId ? "Recipe saved. Opening recipe…"
    : query.isError ? ""
    : job ? STATUS_LABELS[job.status]
    : "Checking import status…";

  return (
    <section className="mx-auto flex max-w-3xl flex-col gap-6">
      <Button asChild variant="ghost" className="self-start">
        <Link href="/import"><ArrowLeft aria-hidden="true" /> Import a recipe</Link>
      </Button>
      <h1 className="font-serif text-3xl font-semibold tracking-tight md:text-5xl">Review import</h1>
      <p role="status" aria-atomic="true" className="flex items-center gap-2 font-medium empty:hidden">
        {status && (query.isPending || (job && isProcessing(job.status))) ? (
          <LoaderCircle aria-hidden="true" className="size-5 text-primary motion-safe:animate-spin" />
        ) : null}
        {status}
      </p>

      {!recipeId && !query.isError && job && isProcessing(job.status) ? <ImportProgress job={job} /> : null}

      {recipeId ? (
        <Button asChild className="self-start">
          <Link href={`/recipes/${encodeURIComponent(recipeId)}`}>Open saved recipe</Link>
        </Button>
      ) : query.isError ? (
        <div className="flex flex-col items-start gap-3">
          <p role="alert" className="text-sm text-accent">
            {isMissing(query.error)
              ? "Import not found."
              : importErrorMessage(query.error, "Could not check the import. Check your connection and try again.")}
          </p>
          {!isMissing(query.error) ? (
            <Button variant="outline" onClick={() => void query.refetch()} disabled={query.isFetching}>
              {query.isFetching ? "Checking…" : "Try again"}
            </Button>
          ) : null}
        </div>
      ) : job?.status === "failed" || job?.status === "cancelled" || (job?.status === "succeeded" && !job.draft) ? (
        <div className="flex flex-col items-start gap-3">
          <p className="text-sm text-muted">
            {job.error ?? (job.status === "cancelled" ? "Start a new import to try again." : "We could not prepare a draft from this import.")}
          </p>
          <Button asChild variant="outline">
            <Link href="/import#recipe-text">Start with recipe text</Link>
          </Button>
        </div>
      ) : job?.status === "needs_input" || job?.status === "succeeded" ? (
        <>
          {job.status === "needs_input" ? (
            <Card>
              <CardContent className="flex flex-col gap-4">
                <p className="text-sm text-muted">{job.error ?? "Paste more recipe text or complete the draft below."}</p>
                <RecipeTextForm
                  text={text}
                  onChange={(value) => {
                    setText(value);
                    if (submitText.isError) submitText.reset();
                  }}
                  onSubmit={(value) => submitText.mutate(value)}
                  label="Continue with text"
                  pending={submitText.isPending}
                  disabled={submitText.isPending || confirm.isPending}
                  error={submitText.isError
                    ? importErrorMessage(submitText.error, "Could not send the recipe text. Try again.")
                    : null}
                />
              </CardContent>
            </Card>
          ) : null}
          <div className="flex flex-col gap-2">
            <h2 className="font-serif text-2xl font-semibold">{job.draft ? "Recipe draft" : "Enter the recipe"}</h2>
            {job.extraction_confidence != null && job.extraction_confidence < REVIEW_CONFIDENCE ? (
              <p className="rounded-card border border-accent p-3 text-sm">
                Some details are uncertain. Check the quantities, ingredients, and steps against the source.
              </p>
            ) : null}
            {job.draft?.missing.length ? (
              <div className="rounded-card border border-accent p-3 text-sm">
                <p className="font-medium">Details to check</p>
                <ul className="list-disc ps-5">
                  {job.draft.missing.map((detail, index) => <li key={index} className="break-words">{detail}</li>)}
                </ul>
              </div>
            ) : null}
          </div>
          <RecipeEditor
            initialForm={() => formFromRecipe(job.draft ?? EMPTY_DRAFT)}
            saveLabel="Save recipe"
            saving={confirm.isPending}
            saveDisabled={submitText.isPending}
            saveError={confirm.isError
              ? importErrorMessage(confirm.error, "Could not save this recipe. Check your connection and try again.")
              : null}
            onSave={(form) => confirm.mutate(form)}
            onCancel={() => router.push("/import")}
          />
        </>
      ) : null}
    </section>
  );
}

function ImportProgress({ job }: { job: ImportJob }) {
  const steps = job.tier === 3 || job.status === "structuring"
    ? [{ status: "queued", label: "Waiting" }, { status: "structuring", label: "Write draft" }]
    : [{ status: "queued", label: "Waiting" }, { status: "running", label: "Read link" }];

  return (
    <ol aria-label="Import progress" className="flex gap-2 text-sm">
      {steps.map(({ status, label }) => {
        const active = job.status === status;
        return (
          <li
            key={status}
            aria-current={active ? "step" : undefined}
            className={active
              ? "flex-1 rounded-card border border-primary bg-surface p-3 font-semibold text-primary"
              : "flex-1 rounded-card border border-border p-3 text-muted"}
          >
            {label}
          </li>
        );
      })}
    </ol>
  );
}
