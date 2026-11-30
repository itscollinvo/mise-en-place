import { useQuery } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { listCatalog, type CatalogIngredient, type PantryAmount } from "@/lib/pantry/requests";

import { AmountForm } from "./amount-form";

export function PantryAdd({
  owned,
  busy,
  onAdd,
}: {
  owned: ReadonlySet<string>;
  busy: boolean;
  onAdd: (ingredient: CatalogIngredient, amount: PantryAmount) => Promise<string>;
}) {
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<CatalogIngredient | null>(null);
  const [error, setError] = useState("");
  const catalog = useQuery({
    queryKey: ["pantry-catalog", search],
    queryFn: ({ signal }) => listCatalog(search, signal),
  });
  const results = catalog.data ?? [];
  const staples = results.filter((item) => !owned.has(item.id));

  function searchCatalog(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    setSearch((fields.get("ingredient") as string).trim());
    setSelected(null);
    setError("");
  }

  async function add(ingredient: CatalogIngredient, amount: PantryAmount) {
    setError("");
    const message = await onAdd(ingredient, amount);
    setError(message);
    if (!message) setSelected(null);
  }

  return (
    <section aria-labelledby="pantry-add" className="space-y-4 rounded-card border border-border bg-surface p-4 sm:p-6">
      <h2 id="pantry-add" className="text-xl">Add an ingredient</h2>
      <form onSubmit={searchCatalog} className="space-y-2">
        <label htmlFor="pantry-search" className="text-sm font-medium">Search the ingredient catalog</label>
        <div className="flex gap-2">
          <Input id="pantry-search" name="ingredient" type="search" maxLength={100} placeholder="e.g. chickpeas" />
          <Button type="submit" variant="outline" disabled={busy}>Search</Button>
        </div>
      </form>

      {catalog.isPending && <p role="status" className="text-sm text-muted">Loading ingredients…</p>}
      {catalog.isError && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-accent">Could not load ingredients.</p>
          <Button variant="outline" onClick={() => void catalog.refetch()} disabled={catalog.isFetching}>
            Retry catalog
          </Button>
        </div>
      )}
      {selected ? (
        <div className="space-y-3 border-t border-border pt-4">
          <h3 className="wrap-break-word text-base">{selected.name}</h3>
          <AmountForm key={selected.id} label="Add to pantry" busy={busy} error={error}
            onSave={(amount) => void add(selected, amount)} onCancel={() => { setSelected(null); setError(""); }} />
        </div>
      ) : search ? (
        results.length > 0 ? (
          <ul aria-label="Ingredient matches" className="divide-y divide-border">
            {results.map((item) => (
              <li key={item.id} className="flex items-center justify-between gap-3 py-1">
                <div className="min-w-0 wrap-break-word">
                  <span>{item.name}</span>
                  {item.is_staple && <span className="ml-2 text-xs text-muted">Staple</span>}
                </div>
                {owned.has(item.id) ? (
                  <span className="shrink-0 text-sm text-muted">In pantry</span>
                ) : (
                  <Button variant="ghost" aria-label={`Select ${item.name}`} disabled={busy} onClick={() => {
                    setSelected(item);
                    setError("");
                  }}>
                    Select
                  </Button>
                )}
              </li>
            ))}
          </ul>
        ) : catalog.isSuccess && <p className="text-sm text-muted">No ingredients found. Try a different name.</p>
      ) : staples.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-sm font-medium">Quick-add staples</h3>
          <ul className="flex flex-wrap gap-2">
            {staples.map((item) => (
              <li key={item.id}>
                <Button variant="outline" className="max-w-full whitespace-normal text-left" disabled={busy}
                  onClick={() => void add(item, { quantity: null, unit: null })}>
                  <Plus aria-hidden="true" />
                  {item.name}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {!selected && error && <p role="alert" className="text-sm text-accent">{error}</p>}
    </section>
  );
}
