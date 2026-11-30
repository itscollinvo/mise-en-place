import { redirect } from "next/navigation";
import { type NextRequest } from "next/server";

import { safeNext } from "@/lib/auth/redirect";
import { createSupabaseServerClient } from "@/lib/supabase/server";

// Magic links and Google OAuth both return here with a one-time ?code=.
export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const code = searchParams.get("code");
  const next = safeNext(searchParams.get("next"));

  if (code) {
    const supabase = await createSupabaseServerClient();
    const { error } = await supabase.auth.exchangeCodeForSession(code);
    if (!error) {
      // redirect() works by throwing, so keep it out of any try/catch.
      redirect(next);
    }
  }

  redirect("/login?error=auth_callback_failed");
}
