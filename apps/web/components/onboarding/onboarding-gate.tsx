"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { createApiClient, getAccessToken } from "@/lib/api-client";

/**
 * Sends a signed-in user with no profile to /onboarding. Renders nothing.
 * Signed-out visitors and any failed check leave the home page as it is.
 */
export function OnboardingGate() {
  const router = useRouter();

  useEffect(() => {
    let cancelled = false;

    async function check() {
      try {
        const token = await getAccessToken();
        if (!token) return;
        const { response } = await createApiClient().GET("/v1/profile");
        if (!cancelled && response.status === 404) {
          router.replace("/onboarding");
        }
      } catch {
        // Unknown state: stay on the home page. The user can open /onboarding directly.
      }
    }

    void check();
    return () => {
      cancelled = true;
    };
  }, [router]);

  return null;
}
