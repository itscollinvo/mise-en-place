import Link from "next/link";

import { SignOutButton } from "@/components/auth/sign-out-button";
import { DesktopNav } from "@/components/site-nav";

export function SiteHeader() {
  return (
    <header className="sticky top-0 z-30 border-b border-border bg-background/95 backdrop-blur supports-[backdrop-filter]:bg-background/80">
      <div className="mx-auto flex h-14 w-full max-w-5xl items-center justify-between gap-4 px-4 md:h-16">
        <Link
          href="/"
          className="min-w-0 truncate font-serif text-xl font-semibold tracking-tight text-foreground focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-ring md:text-2xl"
        >
          Mise en Place
        </Link>
        <div className="flex items-center gap-2 md:gap-4">
          <DesktopNav />
          <SignOutButton />
        </div>
      </div>
    </header>
  );
}
