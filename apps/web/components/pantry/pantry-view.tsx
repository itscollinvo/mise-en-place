"use client";

import { useInfiniteQuery, useMutation, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  changePantry,
  listPantry,
  PantryChangeError,
  type PantryAmount,
  type PantryChange,
  type PantryItem,
  type PantryList,
} from "@/lib/pantry/requests";

import { AmountForm } from "./amount-form";
import { PantryAdd } from "./pantry-add";

const pantryKey = ["pantry"] as const;
type PantryPages = InfiniteData<PantryList, string | undefined>;
type SaveChange = (change: PantryChange, name: string) => Promise<string>;

const successActions = { add: "Added", edit: "Updated", remove: "Removed" };

export function PantryView() {
  const client = useQueryClient();
  const [status, setStatus] = useState("");
  const pantry = useInfiniteQuery({
    queryKey: pantryKey,
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam, signal }) => listPantry(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const mutation = useMutation({
    mutationFn: changePantry,
    onMutate: async (change) => {
      await client.cancelQueries({ queryKey: pantryKey });
      if (change.kind !== "edit") return;

      const previous = client.getQueryData<PantryPages>(pantryKey);
      updateItems((items) => items.map((item) => item.id === change.id ? { ...item, ...change.amount } : item));
      return previous;
    },
    onError: (_error, _change, previous) => {
      if (previous) client.setQueryData(pantryKey, previous);
    },
    onSuccess: (_data, change) => {
      if (change.kind === "remove") updateItems((items) => items.filter((item) => item.id !== change.id));
    },
    onSettled: () => client.invalidateQueries({ queryKey: pantryKey }),
  });

  function updateItems(update: (items: PantryItem[]) => PantryItem[]) {
    client.setQueryData<PantryPages>(pantryKey, (cached) => cached && {
      ...cached,
      pages: cached.pages.map((page) => ({ ...page, items: update(page.items) })),
    });
  }

  async function saveChange(change: PantryChange, name: string) {
    setStatus("");
    try {
      await mutation.mutateAsync(change);
      setStatus(`${successActions[change.kind]} ${name}.`);
      return "";
    } catch (error) {
      return error instanceof PantryChangeError
        ? error.message
        : "Could not update your pantry. Check your connection and try again.";
    }
  }

  const items = pantry.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.35fr)]">
      <PantryAdd
        owned={new Set(items.map((item) => item.ingredient_id))}
        busy={pantry.isPending || mutation.isPending}
        onAdd={(ingredient, amount) => saveChange({ kind: "add", ingredientId: ingredient.id, amount }, ingredient.name)}
      />
      <section aria-labelledby="pantry-items" className="space-y-4 rounded-card border border-border bg-surface p-4 sm:p-6">
        <div className="space-y-1">
          <h2 id="pantry-items" className="text-xl">On hand</h2>
          <p role="status" className="text-sm text-primary">
            {mutation.isPending ? "Updating pantry…" : status}
          </p>
        </div>
        {pantry.isPending && <p role="status" className="text-sm text-muted">Loading your pantry…</p>}
        {pantry.isError && (
          <div className="flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm text-accent">
              {pantry.isFetchNextPageError ? "Could not load more items." : "Could not load your pantry."}
            </p>
            {!pantry.isFetchNextPageError && (
              <Button variant="outline" disabled={pantry.isFetching} onClick={() => void pantry.refetch()}>
                Retry pantry
              </Button>
            )}
          </div>
        )}
        {pantry.isSuccess && items.length === 0 && !pantry.hasNextPage && (
          <p className="text-sm text-muted">Your pantry is empty. Add an ingredient you have on hand.</p>
        )}
        {items.length > 0 && (
          <ul aria-label="Pantry items" className="divide-y divide-border">
            {items.map((item) => (
              <PantryRow key={item.id} item={item} busy={mutation.isPending} onChange={saveChange} />
            ))}
          </ul>
        )}
        {pantry.hasNextPage && (
          <Button variant="outline" className="w-full sm:w-auto"
            disabled={pantry.isFetching || mutation.isPending} onClick={() => void pantry.fetchNextPage()}>
            {pantry.isFetchingNextPage ? "Loading more…" : "Load more"}
          </Button>
        )}
      </section>
    </div>
  );
}

type RowAction = { kind: "edit"; initial: PantryAmount } | { kind: "remove" };

function PantryRow({ item, busy, onChange }: { item: PantryItem; busy: boolean; onChange: SaveChange }) {
  const [action, setAction] = useState<RowAction | null>(null);
  const [error, setError] = useState("");

  function open(next: RowAction | null) {
    setError("");
    setAction(next);
  }

  async function save(change: PantryChange) {
    setError("");
    const message = await onChange(change, item.name);
    if (message) setError(message);
    else setAction(null);
  }

  function edit(amount: PantryAmount, initial: PantryAmount) {
    const patch: Partial<PantryAmount> = {};
    if (amount.quantity !== initial.quantity) patch.quantity = amount.quantity;
    if (amount.unit !== initial.unit) patch.unit = amount.unit;
    if (Object.keys(patch).length === 0) {
      open(null);
      return;
    }
    void save({ kind: "edit", id: item.id, amount: patch });
  }

  return (
    <li className="space-y-3 py-3 first:pt-0 last:pb-0">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 wrap-break-word">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h3 className="text-base">{item.name}</h3>
            {item.is_staple && <span className="rounded-chip bg-primary/10 px-2 py-0.5 text-xs text-primary">Staple</span>}
          </div>
          <p className="text-sm text-muted">{item.quantity ?? "Some on hand"}{item.unit && ` · ${item.unit}`}</p>
        </div>
        {action === null && (
          <div className="flex shrink-0 flex-wrap gap-1">
            <Button variant="outline" aria-label={`Edit ${item.name}`} disabled={busy}
              onClick={() => open({ kind: "edit", initial: { quantity: item.quantity, unit: item.unit } })}>
              Edit
            </Button>
            <Button variant="ghost" aria-label={`Remove ${item.name}`} disabled={busy} onClick={() => open({ kind: "remove" })}>
              Remove
            </Button>
          </div>
        )}
      </div>
      {action?.kind === "edit" && (
        <AmountForm amount={action.initial} label="Save changes" busy={busy} error={error}
          onSave={(amount) => edit(amount, action.initial)} onCancel={() => open(null)} />
      )}
      {action?.kind === "remove" && (
        <div className="space-y-2">
          <p className="text-sm">Remove {item.name} from your pantry?</p>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" className="text-accent" disabled={busy} onClick={() => void save({ kind: "remove", id: item.id })}>
              Confirm removal
            </Button>
            <Button variant="ghost" disabled={busy} onClick={() => open(null)}>Cancel</Button>
          </div>
          {error && <p role="alert" className="text-sm text-accent">{error}</p>}
        </div>
      )}
    </li>
  );
}
