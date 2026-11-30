import type { components } from "@mise/api-client";

import { createApiClient } from "@/lib/api-client";
import type { RecipePatch } from "@/lib/recipes/recipe-form";

export type ImportJob = components["schemas"]["JobOut"];
export type ImportInput = { url: string } | { text: string };

export class ImportRequestError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
    this.name = "ImportRequestError";
  }
}

async function request<T>(
  run: () => Promise<{ data?: T; error?: unknown; response: Response }>,
  fallback: string,
): Promise<T> {
  const { data, error, response } = await run();
  if (data !== undefined) return data;

  const detail = (error as { error?: { message?: unknown } } | undefined)?.error?.message;
  const message = response.status === 401 ? "Your session expired. Sign in again to continue."
    : [400, 409, 429].includes(response.status) && typeof detail === "string" ? detail
    : fallback;
  throw new ImportRequestError(response.status, message);
}

export function startImport(input: ImportInput) {
  const client = createApiClient();
  return request(
    () => "url" in input
      ? client.POST("/v1/recipes/import", { body: input })
      : client.POST("/v1/recipes/import/text", { body: input }),
    "Could not start the import. Check your input and try again.",
  );
}

export function getImportJob(jobId: string, signal: AbortSignal) {
  return request(
    () => createApiClient().GET("/v1/jobs/{job_id}", { ...jobPath(jobId), signal }),
    "Could not check this import. Try again.",
  );
}

export function submitImportText(jobId: string, text: string) {
  return request(
    () => createApiClient().POST("/v1/jobs/{job_id}/text", { ...jobPath(jobId), body: { text } }),
    "Could not submit the recipe text. Check your text and try again.",
  );
}

export function confirmImport(jobId: string, draft: RecipePatch) {
  return request(
    () => createApiClient().POST("/v1/jobs/{job_id}/confirm", { ...jobPath(jobId), body: { draft } }),
    "Could not save this recipe. Check the fields and try again.",
  );
}

function jobPath(jobId: string) {
  return { params: { path: { job_id: jobId } } };
}

export function importErrorMessage(error: unknown, fallback: string) {
  return error instanceof ImportRequestError ? error.message : fallback;
}
