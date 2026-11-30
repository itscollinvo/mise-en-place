import type { Metadata } from "next";
import { Suspense } from "react";

import { LibraryView } from "@/components/library/library-view";

export const metadata: Metadata = { title: "Library" };

export default function LibraryPage() {
  return (
    <section className="flex flex-col gap-6">
      <h1 className="font-serif text-3xl font-semibold tracking-tight md:text-5xl">Library</h1>
      {/* useSearchParams needs a Suspense boundary for static prerendering. */}
      <Suspense fallback={null}>
        <LibraryView />
      </Suspense>
    </section>
  );
}
