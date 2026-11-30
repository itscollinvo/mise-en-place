import type { Metadata } from "next";

import { ImportReview } from "@/components/imports/import-review";

export const metadata: Metadata = { title: "Review import" };

export default async function ImportReviewPage({ params }: { params: Promise<{ jobId: string }> }) {
  const { jobId } = await params;
  return <ImportReview key={jobId} jobId={jobId} />;
}
