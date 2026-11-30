import type { Metadata } from "next";

import { OnboardingFlow } from "@/components/onboarding/onboarding-flow";

export const metadata: Metadata = {
  title: "Set up your profile",
};

// Protected by middleware.ts: signed-out visitors are sent to /login first.
export default function OnboardingPage() {
  return <OnboardingFlow />;
}
