"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { buildAuthCallbackUrl } from "@/lib/auth/redirect";
import { createSupabaseBrowserClient } from "@/lib/supabase/client";

type Phase =
  | { kind: "idle" }
  | { kind: "sending-link" }
  | { kind: "redirecting-google" }
  | { kind: "link-sent"; email: string };

export function LoginForm({ next, linkFailed }: { next: string; linkFailed: boolean }) {
  const [email, setEmail] = useState("");
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [error, setError] = useState<string | null>(
    linkFailed ? "That sign-in link did not work. Request a new one." : null,
  );

  const busy = phase.kind === "sending-link" || phase.kind === "redirecting-google";

  async function handleMagicLink(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = email.trim();
    if (!trimmed) return;

    setError(null);
    setPhase({ kind: "sending-link" });
    const { error: otpError } = await createSupabaseBrowserClient().auth.signInWithOtp({
      email: trimmed,
      options: { emailRedirectTo: buildAuthCallbackUrl(window.location.origin, next) },
    });

    if (otpError) {
      setError("We could not send the link. Check the address and try again.");
      setPhase({ kind: "idle" });
      return;
    }
    setPhase({ kind: "link-sent", email: trimmed });
  }

  async function handleGoogle() {
    setError(null);
    setPhase({ kind: "redirecting-google" });
    const { error: oauthError } = await createSupabaseBrowserClient().auth.signInWithOAuth({
      provider: "google",
      options: { redirectTo: buildAuthCallbackUrl(window.location.origin, next) },
    });

    if (oauthError) {
      setError("Google sign-in is unavailable right now. Try the email link instead.");
      setPhase({ kind: "idle" });
    }
    // On success the browser leaves for Google, so there is nothing more to do here.
  }

  if (phase.kind === "link-sent") {
    return (
      <Card>
        <CardHeader>
          <CardTitle>Check your email</CardTitle>
          <CardDescription>
            We sent a sign-in link to <span className="font-medium text-foreground">{phase.email}</span>.
            Open it on this device to continue.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <p className="text-sm text-muted">
            The link expires after a short time. If it does not arrive, check your spam folder.
          </p>
          <Button
            type="button"
            variant="outline"
            className="h-11 self-start"
            onClick={() => {
              setEmail(phase.email);
              setPhase({ kind: "idle" });
            }}
          >
            Use a different email
          </Button>
        </CardContent>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Email me a sign-in link</CardTitle>
        <CardDescription>No password needed. New here? The same step creates your account.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <form onSubmit={handleMagicLink} className="flex flex-col gap-3">
          <label htmlFor="login-email" className="sr-only">
            Email address
          </label>
          <Input
            id="login-email"
            type="email"
            name="email"
            inputMode="email"
            autoComplete="email"
            autoCapitalize="none"
            spellCheck={false}
            placeholder="you@example.com"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            disabled={busy}
            className="h-14 text-base"
          />
          <Button type="submit" disabled={busy || !email.trim()} className="h-14 w-full">
            {phase.kind === "sending-link" ? "Sending link..." : "Email me a link"}
          </Button>
        </form>

        <div className="flex items-center gap-3 text-xs text-muted" aria-hidden="true">
          <span className="h-px flex-1 bg-border" />
          or
          <span className="h-px flex-1 bg-border" />
        </div>

        <Button
          type="button"
          variant="outline"
          disabled={busy}
          onClick={handleGoogle}
          className="h-14 w-full"
        >
          {phase.kind === "redirecting-google" ? "Opening Google..." : "Continue with Google"}
        </Button>

        {error ? (
          <p role="alert" className="text-sm text-accent">
            {error}
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}
