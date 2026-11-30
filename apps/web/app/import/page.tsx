import type { Metadata } from "next";

import { ImportEntry } from "@/components/imports/import-entry";

export const metadata: Metadata = { title: "Import recipe" };

export default function ImportPage() {
  return (
    <section className="mx-auto flex max-w-3xl flex-col gap-6">
      <h1 className="font-serif text-3xl font-semibold tracking-tight md:text-5xl">Import a recipe</h1>
      <ImportEntry />
    </section>
  );
}
