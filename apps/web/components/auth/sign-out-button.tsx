"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";

export function SignOutButton() {
  const router = useRouter();
  const [pending, setPending] = useState(false);

  async function handleSignOut() {
    setPending(true);
    await createSupabaseBrowserClient().auth.signOut();
    // Refresh so server components and the middleware see the signed-out state.
    router.replace("/login");
    router.refresh();
  }

  return (
    <Button
      type="button"
      variant="outline"
      onClick={handleSignOut}
      disabled={pending}
      className="h-11 shrink-0"
    >
      {pending ? "Signing out..." : "Sign out"}
    </Button>
  );
}
