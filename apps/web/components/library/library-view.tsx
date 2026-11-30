"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";

import { useLibraryRecipes } from "@/components/library/use-library-recipes";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { CUISINE_OPTIONS } from "@/lib/onboarding/profile-form";
import {
  NO_FILTERS,
  QUERY_MAX_LENGTH,
  SOURCE_LABELS,
  SOURCE_OPTIONS,
  cuisineLabel,
  hasActiveFilters,
  parseFilters,
  toSearchParams,
  type LibraryFilters,
} from "@/lib/library/filters";
import type { components } from "@mise/api-client";

type RecipeSummary = components["schemas"]["RecipeSummary"];

/** Debounce for the name search, in ms. */
const SEARCH_DEBOUNCE_MS = 300;
/** Cuisine chips shown before "More cuisines". The selected one is always shown. */
const CUISINE_CHIPS_COLLAPSED = 8;
const SKELETON_COUNT = 6;

export function LibraryView() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  const filters = useMemo(() => parseFilters(searchParams), [searchParams]);
  const [text, setText] = useState(filters.q);
  const [showAllCuisines, setShowAllCuisines] = useState(false);

  // Writes the filters to the URL, so a reload or a shared link keeps the list.
  const setFilters = useCallback(
    (next: LibraryFilters) => {
      const qs = toSearchParams(next).toString();
      router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
    },
    [pathname, router],
  );

  // Debounced name search: the URL follows the input after a short pause.
  useEffect(() => {
    const trimmed = text.trim().slice(0, QUERY_MAX_LENGTH);
    if (trimmed === filters.q) return;
    const id = setTimeout(() => {
      setFilters({ ...filters, q: trimmed });
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(id);
  }, [text, filters, setFilters]);

  const query = useLibraryRecipes(filters);
  const items: RecipeSummary[] = query.data?.pages.flatMap((page) => page.items) ?? [];
  const filtered = hasActiveFilters(filters);

  function onSearchSubmit(event: FormEvent<HTMLFormElement>) {
    // Enter runs the search now instead of waiting for the debounce.
    event.preventDefault();
    const trimmed = text.trim().slice(0, QUERY_MAX_LENGTH);
    if (trimmed !== filters.q) setFilters({ ...filters, q: trimmed });
  }

  function clearFilters() {
    setText("");
    setFilters(NO_FILTERS);
  }

  const visibleCuisines = showAllCuisines
    ? CUISINE_OPTIONS
    : CUISINE_OPTIONS.filter((o, i) => i < CUISINE_CHIPS_COLLAPSED || o.value === filters.cuisine);

  return (
    <div className="flex flex-col gap-6">
      <form role="search" onSubmit={onSearchSubmit} className="flex flex-col gap-2">
        <label htmlFor="library-search" className="sr-only">
          Search recipes by name
        </label>
        <Input
          id="library-search"
          type="search"
          name="q"
          enterKeyHint="search"
          autoComplete="off"
          maxLength={QUERY_MAX_LENGTH}
          placeholder="Search by recipe name"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
      </form>

      <FilterGroup label="Cuisine">
        <Chip selected={filters.cuisine === null} onClick={() => setFilters({ ...filters, cuisine: null })}>
          All
        </Chip>
        {visibleCuisines.map((option) => (
          <Chip
            key={option.value}
            selected={filters.cuisine === option.value}
            onClick={() => setFilters({ ...filters, cuisine: option.value })}
          >
            {option.label}
          </Chip>
        ))}
        <button
          type="button"
          onClick={() => setShowAllCuisines((open) => !open)}
          className="min-h-11 px-2 text-sm text-primary underline-offset-4 hover:underline"
          aria-expanded={showAllCuisines}
        >
          {showAllCuisines ? "Fewer cuisines" : "More cuisines"}
        </button>
      </FilterGroup>

      <FilterGroup label="Source">
        <Chip selected={filters.source === null} onClick={() => setFilters({ ...filters, source: null })}>
          All
        </Chip>
        {SOURCE_OPTIONS.map((source) => (
          <Chip
            key={source}
            selected={filters.source === source}
            onClick={() => setFilters({ ...filters, source })}
          >
            {SOURCE_LABELS[source]}
          </Chip>
        ))}
      </FilterGroup>

      {query.isPending ? (
        <SkeletonList />
      ) : query.isError && items.length === 0 ? (
        <Message title="Could not load your recipes." body="Check your connection and try again.">
          <Button variant="outline" onClick={() => void query.refetch()}>
            Retry
          </Button>
        </Message>
      ) : items.length === 0 ? (
        filtered ? (
          <Message title="No recipes match." body="Try a different search, or clear the filters.">
            <Button variant="outline" onClick={clearFilters}>
              Clear filters
            </Button>
          </Message>
        ) : (
          <Message title="No recipes yet." body="Recipes you add will show up here." />
        )
      ) : (
        <div className="flex flex-col gap-4">
          <ul className="grid gap-3 sm:grid-cols-2 md:grid-cols-3">
            {items.map((recipe) => (
              <RecipeCard key={recipe.id} recipe={recipe} />
            ))}
          </ul>

          {query.isError ? (
            <div className="flex flex-col items-start gap-2 text-sm text-accent">
              <p>Could not load more recipes.</p>
              <Button variant="outline" onClick={() => void query.fetchNextPage()}>
                Retry
              </Button>
            </div>
          ) : null}

          {query.hasNextPage ? (
            <Button
              variant="outline"
              className="w-full md:w-auto md:self-center"
              onClick={() => void query.fetchNextPage()}
              disabled={query.isFetchingNextPage}
            >
              {query.isFetchingNextPage ? "Loading..." : "Load more"}
            </Button>
          ) : null}
        </div>
      )}
    </div>
  );
}

function FilterGroup({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-center gap-2">
      {children}
    </div>
  );
}

function Chip({
  selected,
  onClick,
  children,
}: {
  selected: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onClick}
      className={cn(
        "min-h-11 rounded-chip border px-4 py-2 text-sm transition-colors",
        selected
          ? "border-primary bg-primary text-primary-foreground"
          : "border-border bg-surface text-foreground hover:bg-background",
      )}
    >
      {children}
    </button>
  );
}

function RecipeCard({ recipe }: { recipe: RecipeSummary }) {
  return (
    <li>
      <Link
        href={`/recipes/${recipe.id}`}
        className="flex h-full min-h-11 flex-col gap-2 rounded-card border border-border bg-surface p-4 transition-colors hover:bg-background focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="font-serif text-lg leading-snug font-semibold break-words">{recipe.title}</h2>
          <span className="shrink-0 rounded-chip border border-border px-2.5 py-0.5 text-xs text-muted">
            {SOURCE_LABELS[recipe.source_type]}
          </span>
        </div>
        <p className="text-sm text-muted">
          {recipe.cuisine ? cuisineLabel(recipe.cuisine) : "No cuisine"}
          {" · "}
          {recipe.servings ? `Serves ${recipe.servings}` : "Servings not set"}
        </p>
      </Link>
    </li>
  );
}

function SkeletonList() {
  return (
    <div role="status" aria-live="polite" className="flex flex-col gap-4">
      <span className="sr-only">Loading recipes</span>
      <ul aria-hidden="true" className="grid gap-3 sm:grid-cols-2 md:grid-cols-3">
        {Array.from({ length: SKELETON_COUNT }, (_, i) => (
          <li key={i} className="h-24 animate-pulse rounded-card border border-border bg-surface" />
        ))}
      </ul>
    </div>
  );
}

function Message({
  title,
  body,
  children,
}: {
  title: string;
  body: string;
  children?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-start gap-3 rounded-card border border-border bg-surface p-6">
      <h2 className="font-serif text-xl font-semibold">{title}</h2>
      <p className="text-sm text-muted">{body}</p>
      {children}
    </div>
  );
}
