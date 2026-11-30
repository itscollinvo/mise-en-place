import type { components } from "@mise/api-client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ImportEntry } from "@/components/imports/import-entry";
import { ImportReview } from "@/components/imports/import-review";
import type { ImportJob } from "@/lib/imports/requests";

const { client, router } = vi.hoisted(() => ({
  client: { GET: vi.fn(), POST: vi.fn() },
  router: { push: vi.fn(), replace: vi.fn() },
}));
vi.mock("@/lib/api-client", () => ({ createApiClient: () => client }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const JOB_ID = "86753bcc-c655-4402-89ed-4fa0c2942843";
const RECIPE_ID = "4bb2e271-9b39-45ff-840d-65a16b874904";
const SOURCE = "https://example.com/lemon-pasta";
const TEXT = "Lemon pasta\n1 lemon\nSqueeze lemon over cooked pasta.";
const path = { path: { job_id: JOB_ID } };

const draft: components["schemas"]["RecipeDraft"] = {
  title: "Lemon pasta",
  servings: 2,
  cook_minutes: 15,
  cuisine: "italian",
  flavor_tags: ["bright"],
  texture_tags: [],
  yields_leftovers: false,
  leftover_servings: null,
  leftover_base_tag: null,
  consumes_leftover_tag: null,
  is_recipe_complete: true,
  missing: [],
  ingredients: [{
    raw_text: "1 lemon", name: "lemon", qty: 1, unit: null, prep_note: null,
    optional: false, ingredient_id: null, match_status: "unmatched",
  }],
  steps: [{ text: "Squeeze lemon over cooked pasta.", timer_seconds: 30 }],
};

function job(status: ImportJob["status"], fields: Partial<ImportJob> = {}): ImportJob {
  return { job_id: JOB_ID, status, cached: false, needs_input: false, needs_tier2: false, ...fields };
}

function ok(data: unknown, status = 200) {
  return { data, response: { status } };
}

function renderFlow(children: ReactNode) {
  const queryClient = new QueryClient();
  render(<QueryClientProvider client={queryClient}>{children}</QueryClientProvider>);
  return queryClient;
}

describe("recipe import", () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it("pastes and submits a URL, including a cached draft response", async () => {
    client.POST.mockResolvedValue(ok({ job_id: JOB_ID, status: "succeeded", cached: true }));
    const previousClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    Object.defineProperty(navigator, "clipboard", {
      configurable: true, value: { readText: vi.fn().mockResolvedValue(` ${SOURCE} `) },
    });
    try {
      renderFlow(<ImportEntry />);
      fireEvent.click(screen.getByRole("button", { name: "Import link" }));
      expect(screen.getByRole("alert").textContent).toContain("Enter a complete");
      expect(client.POST).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole("button", { name: "Paste link" }));
      const input = await screen.findByDisplayValue(SOURCE);
      expect(document.activeElement).toBe(input);
      fireEvent.click(screen.getByRole("button", { name: "Import link" }));
      await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/import/${JOB_ID}/review`));
      expect(client.POST).toHaveBeenCalledWith("/v1/recipes/import", { body: { url: SOURCE } });
    } finally {
      if (previousClipboard) Object.defineProperty(navigator, "clipboard", previousClipboard);
      else Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("starts a separate import from pasted text", async () => {
    client.POST.mockResolvedValue(ok({ job_id: JOB_ID, status: "queued", cached: false }, 202));
    renderFlow(<ImportEntry />);

    fireEvent.change(screen.getByLabelText("Caption or recipe text"), { target: { value: `  ${TEXT}  ` } });
    fireEvent.click(screen.getByRole("button", { name: "Import text" }));

    await waitFor(() => expect(router.push).toHaveBeenCalledWith(`/import/${JOB_ID}/review`));
    expect(client.POST).toHaveBeenCalledWith("/v1/recipes/import/text", { body: { text: TEXT } });
  });

  it("polls URL progress, allows edits, and opens the recipe only after confirmation", async () => {
    client.GET
      .mockResolvedValueOnce(ok(job("queued")))
      .mockResolvedValueOnce(ok(job("running")))
      .mockResolvedValue(ok(job("succeeded", { draft })));
    client.POST.mockResolvedValue(ok({ recipe_id: RECIPE_ID }));
    const queryClient = renderFlow(<ImportReview jobId={JOB_ID} />);
    queryClient.setQueryData(["recipes", "test"], []);

    await screen.findByText("Waiting to start…");
    await screen.findByText("Reading the recipe link…", {}, { timeout: 2500 });
    await screen.findByText("Recipe draft ready", {}, { timeout: 2500 });
    expect(client.POST).not.toHaveBeenCalled();
    expect(router.replace).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Weeknight lemon pasta" } });
    fireEvent.click(screen.getByRole("button", { name: "Save recipe" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith(`/recipes/${RECIPE_ID}`));

    expect(client.POST).toHaveBeenCalledWith("/v1/jobs/{job_id}/confirm", {
      params: path,
      body: { draft: expect.objectContaining({
        title: "Weeknight lemon pasta",
        ingredients: [expect.objectContaining({ id: null, raw_text: "1 lemon", qty: 1 })],
        steps: draft.steps,
      }) },
    });
    expect(queryClient.getQueryState(["recipes", "test"])?.isInvalidated).toBe(true);
  }, 8000);

  it("resumes the same job with pasted text and then explicitly saves the resulting draft", async () => {
    client.GET
      .mockResolvedValueOnce(ok(job("needs_input", {
        needs_input: true,
        draft: { ...draft, steps: [], missing: ["cooking steps"], is_recipe_complete: false },
        extraction_confidence: 0.5,
      })))
      .mockResolvedValueOnce(ok(job("structuring", { tier: 3 })))
      .mockResolvedValue(ok(job("succeeded", { draft, tier: 3 })));
    client.POST
      .mockResolvedValueOnce(ok(job("queued", { tier: 3 }), 202))
      .mockResolvedValueOnce(ok({ recipe_id: RECIPE_ID }));
    renderFlow(<ImportReview jobId={JOB_ID} />);

    await screen.findByText("cooking steps");
    expect(screen.getByDisplayValue(draft.title)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Caption or recipe text"), { target: { value: TEXT } });
    fireEvent.click(screen.getByRole("button", { name: "Continue with text" }));
    await screen.findByText("Writing the recipe draft…", {}, { timeout: 2500 });
    expect(client.POST).toHaveBeenCalledWith("/v1/jobs/{job_id}/text", { params: path, body: { text: TEXT } });

    await screen.findByText("Recipe draft ready", {}, { timeout: 2500 });
    expect(client.POST).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Save recipe" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith(`/recipes/${RECIPE_ID}`));
  }, 8000);

  it("confirms a partial draft after missing fields are entered manually", async () => {
    client.GET.mockResolvedValue(ok(job("needs_input", {
      needs_input: true,
      draft: { ...draft, steps: [], missing: ["cooking steps"], is_recipe_complete: false },
    })));
    client.POST.mockResolvedValue(ok({ recipe_id: RECIPE_ID }));
    renderFlow(<ImportReview jobId={JOB_ID} />);

    fireEvent.click(await screen.findByRole("button", { name: "Save recipe" }));
    expect(screen.getByText("Add at least one step.")).toBeTruthy();
    expect(client.POST).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Add step" }));
    fireEvent.change(screen.getByLabelText("Step 1"), { target: { value: "Toss and serve." } });
    fireEvent.click(screen.getByRole("button", { name: "Save recipe" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith(`/recipes/${RECIPE_ID}`));

    expect(client.POST).toHaveBeenCalledWith("/v1/jobs/{job_id}/confirm", {
      params: path,
      body: { draft: expect.objectContaining({ steps: [{ text: "Toss and serve.", timer_seconds: null }] }) },
    });
  });

  it("offers a text fallback when the job failed", async () => {
    client.GET.mockResolvedValue(ok(job("failed", { error: "Could not read the source." })));
    renderFlow(<ImportReview jobId={JOB_ID} />);

    expect((await screen.findByRole("link", { name: "Start with recipe text" })).getAttribute("href"))
      .toBe("/import#recipe-text");
    expect(screen.getByText("Could not read the source.")).toBeTruthy();
    expect(client.POST).not.toHaveBeenCalled();
  });
});
