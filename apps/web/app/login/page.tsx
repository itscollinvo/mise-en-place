import type { Metadata } from "next";

import { LoginForm } from "@/components/auth/login-form";
import { safeNext } from "@/lib/auth/redirect";

export const metadata: Metadata = { title: "Sign in" };

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string; error?: string }>;
}) {
  const params = await searchParams;

  return (
    <section className="mx-auto flex w-full max-w-md flex-col gap-6 py-8 md:py-16">
      <div className="flex flex-col gap-2">
        <h1 className="font-serif text-3xl font-semibold tracking-tight md:text-4xl">Sign in</h1>
        <p className="text-base text-muted">Your recipes and plans are saved to your account.</p>
      </div>
      <LoginForm next={safeNext(params.next)} linkFailed={params.error === "auth_callback_failed"} />
    </section>
  );
}
