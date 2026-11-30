// Pure routing decisions for auth. No Next runtime imports, so these are unit-testable.

/** Routes that require a signed-in user (docs/SSD.md section 8.1). */
export const PROTECTED_PATHS = [
  "/onboarding",
  "/library",
  "/import",
  "/recipes",
  "/plan",
  "/pantry",
  "/settings",
] as const;

export function isProtectedPath(pathname: string): boolean {
  return PROTECTED_PATHS.some((base) => pathname === base || pathname.startsWith(`${base}/`));
}

/**
 * Returns the login URL to redirect to, or null when the request may continue.
 * `search` is the raw query string including the leading "?", or "".
 */
export function getAuthRedirect(input: {
  pathname: string;
  search: string;
  authenticated: boolean;
}): string | null {
  if (input.authenticated || !isProtectedPath(input.pathname)) {
    return null;
  }
  const next = `${input.pathname}${input.search}`;
  return `/login?next=${encodeURIComponent(next)}`;
}

/**
 * Accepts only same-origin relative paths for post-login redirects, so the
 * `next` parameter cannot send users to another site.
 */
export function safeNext(value: string | null | undefined): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) {
    return "/";
  }
  return value;
}

/** The redirectTo URL given to Supabase for magic links and Google OAuth. */
export function buildAuthCallbackUrl(origin: string, next: string): string {
  return `${origin}/auth/callback?next=${encodeURIComponent(safeNext(next))}`;
}
