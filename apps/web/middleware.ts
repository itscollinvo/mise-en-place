import { NextResponse, type NextRequest } from "next/server";

import { getAuthRedirect } from "@/lib/auth/redirect";
import { updateSession } from "@/lib/supabase/middleware";

export async function middleware(request: NextRequest) {
  const { response, authenticated } = await updateSession(request);

  const target = getAuthRedirect({
    pathname: request.nextUrl.pathname,
    search: request.nextUrl.search,
    authenticated,
  });
  if (!target) {
    return response;
  }

  const redirect = NextResponse.redirect(new URL(target, request.url));
  // Keep any refreshed session cookies on the redirect response.
  for (const cookie of response.cookies.getAll()) {
    redirect.cookies.set(cookie);
  }
  return redirect;
}

// Keep this narrow: public routes (/, /login, /auth/callback) must not run the middleware.
export const config = {
  matcher: ["/library/:path*", "/import/:path*", "/recipes/:path*", "/plan/:path*", "/pantry/:path*", "/settings/:path*", "/onboarding/:path*"],
};
