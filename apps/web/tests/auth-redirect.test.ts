import { describe, expect, it } from "vitest";

import { buildAuthCallbackUrl, getAuthRedirect, isProtectedPath, safeNext } from "@/lib/auth/redirect";

describe("onboarding route", () => {
  it("is protected, so signed-out visitors are sent to /login with next", () => {
    expect(isProtectedPath("/onboarding")).toBe(true);
    expect(getAuthRedirect({ pathname: "/onboarding", search: "", authenticated: false })).toBe(
      "/login?next=%2Fonboarding",
    );
  });
});

describe("getAuthRedirect", () => {
  it("guards both import entry and job review", () => {
    for (const pathname of ["/import", "/import/abc/review"]) {
      expect(getAuthRedirect({ pathname, search: "", authenticated: false })).toBe(
        `/login?next=${encodeURIComponent(pathname)}`,
      );
    }
  });

  it("guards the recipe detail route", () => {
    expect(getAuthRedirect({ pathname: "/recipes/abc", search: "", authenticated: false })).toBe(
      "/login?next=%2Frecipes%2Fabc",
    );
  });

  it("redirects signed-out users from protected routes to /login with next", () => {
    expect(getAuthRedirect({ pathname: "/plan", search: "", authenticated: false })).toBe(
      "/login?next=%2Fplan",
    );
    expect(getAuthRedirect({ pathname: "/library", search: "", authenticated: false })).toBe(
      "/login?next=%2Flibrary",
    );
    expect(getAuthRedirect({ pathname: "/pantry", search: "", authenticated: false })).toBe(
      "/login?next=%2Fpantry",
    );
    expect(getAuthRedirect({ pathname: "/settings", search: "", authenticated: false })).toBe(
      "/login?next=%2Fsettings",
    );
  });

  it("keeps nested paths and the query string in next", () => {
    expect(
      getAuthRedirect({ pathname: "/plan/2026-12-07/grocery", search: "?tab=aisle", authenticated: false }),
    ).toBe("/login?next=%2Fplan%2F2026-12-07%2Fgrocery%3Ftab%3Daisle");
  });

  it("lets signed-in users through", () => {
    expect(getAuthRedirect({ pathname: "/plan", search: "", authenticated: true })).toBeNull();
  });

  it("never redirects public routes", () => {
    for (const pathname of ["/", "/login", "/auth/callback"]) {
      expect(getAuthRedirect({ pathname, search: "", authenticated: false })).toBeNull();
    }
  });

  it("does not match routes that only share a prefix", () => {
    expect(getAuthRedirect({ pathname: "/planner", search: "", authenticated: false })).toBeNull();
    expect(getAuthRedirect({ pathname: "/settingsx", search: "", authenticated: false })).toBeNull();
  });
});

describe("isProtectedPath", () => {
  it("matches the base path and its children only", () => {
    expect(isProtectedPath("/library")).toBe(true);
    expect(isProtectedPath("/library/abc")).toBe(true);
    expect(isProtectedPath("/library-old")).toBe(false);
    expect(isProtectedPath("/")).toBe(false);
  });
});

describe("safeNext", () => {
  it("keeps same-origin relative paths", () => {
    expect(safeNext("/plan")).toBe("/plan");
    expect(safeNext("/plan/x?y=1")).toBe("/plan/x?y=1");
  });

  it("falls back to / for missing or external targets", () => {
    expect(safeNext(undefined)).toBe("/");
    expect(safeNext(null)).toBe("/");
    expect(safeNext("")).toBe("/");
    expect(safeNext("https://evil.example")).toBe("/");
    expect(safeNext("//evil.example")).toBe("/");
    expect(safeNext("/\\evil.example")).toBe("/");
  });
});

describe("buildAuthCallbackUrl", () => {
  it("builds the callback URL with an encoded, safe next", () => {
    expect(buildAuthCallbackUrl("http://localhost:3000", "/plan")).toBe(
      "http://localhost:3000/auth/callback?next=%2Fplan",
    );
    expect(buildAuthCallbackUrl("http://localhost:3000", "https://evil.example")).toBe(
      "http://localhost:3000/auth/callback?next=%2F",
    );
  });
});
