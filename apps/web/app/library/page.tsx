import type { Metadata } from "next";

import { PlaceholderPage } from "@/components/placeholder-page";

export const metadata: Metadata = { title: "Library" };

export default function LibraryPage() {
  return <PlaceholderPage title="Library" />;
}
