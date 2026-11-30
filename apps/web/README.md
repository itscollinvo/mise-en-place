# @mise/web

Next.js 15 (App Router) frontend for Mise en Place. Stack: TypeScript (strict), Tailwind CSS v4, shadcn/ui (base components), TanStack Query, Vitest + React Testing Library, ESLint (flat config, `next/core-web-vitals`).

Scope: app shell, design tokens, Supabase Auth sign-in (JYR-13), and the onboarding flow (JYR-15). API calls use the generated typed client from `packages/api-client` through `lib/api-client.ts`. `lib/api.ts` still has the older `apiFetch` helper, which nothing in the app uses now.

## Onboarding

`/onboarding` (protected by `middleware.ts`) sets up the profile that the planner needs (docs/PRD.md US-2, US-3). It has five steps, one per screen on mobile:

1. Household size (1 to 12) and weekly dinner budget in USD (default $100, minimum $0.01, maximum $100,000)
2. ZIP code (exactly five digits)
3. Diet and allergies (the schema's diet and allergen lists; the schema has no free-text allergies)
4. Favorite cuisines and cuisines to avoid (the schema's controlled cuisine list)
5. Allergy disclaimer, which must be acknowledged before saving

Calls made by this flow, all through `createApiClient()` with the Supabase access token as a Bearer header:

- `GET /v1/profile` on load. A 404 means a new user, so the form starts blank. Any other failure shows an error with a retry, and the form stays hidden so a save cannot overwrite a saved profile.
- `PUT /v1/profile` on save. The body keeps the fields this flow does not edit (ingredient dislikes, display name, max cook time, units) from the saved profile. On success the app clears its form state and routes to `/`.

The home page (`/`) renders `OnboardingGate`, which calls `GET /v1/profile` for a signed-in user and sends them to `/onboarding` on a 404. Nothing about diet or allergies is written to localStorage, sessionStorage, or logs. The form lives in React state only.

Known gap: `dislikes` in the API is a list of canonical ingredient UUIDs, and the API has no ingredient lookup, so this flow cannot offer a dislikes picker yet. Existing dislikes are kept on save.

## Library

`/library` (protected by `middleware.ts`) lists the signed-in user's recipes (docs/PRD.md US-9, docs/SSD.md section 8.1). It is one screen on mobile, with no horizontal page scroll.

- Name search: a text field that sends `q` after a 300 ms pause, or at once on Enter. Max 100 characters.
- Cuisine chips: "All" plus the schema's controlled cuisine list. The first 8 show by default, with "More cuisines" for the rest. Sent as `cuisine`.
- Source chips: All, Video, Link, Manual, AI. Sent as `source_type`.
- Filters live in the URL (`/library?q=&cuisine=&source=`), so a reload or a shared link keeps them.
- Cards show the title, cuisine, servings, and a source badge. Each card links to `/recipes/[id]`.
- "Load more" follows `next_cursor` with TanStack Query `useInfiniteQuery`. The page size is 20.
- States: loading skeleton; "No recipes yet" when the library is empty; "No recipes match" with a clear button for an active search or filter; an error with a retry.

Endpoint: `GET /v1/recipes` with `cuisine`, `q`, `source_type`, `cursor`, and `limit`, through `createApiClient()` with the Supabase Bearer token. Code: `app/library/page.tsx`, `components/library/` (view and query hook), `lib/library/filters.ts` (URL and query mapping, unit tested).

Known gap: the library has no ingredient search. docs/PRD.md US-9 says "or ingredient", but `GET /v1/recipes` has no ingredient filter, so this page searches by name only.

## Auth setup

Sign-in uses Supabase Auth: an email magic link, or Google OAuth. Protected routes (`/library`, `/plan`, `/pantry`, `/settings`) are guarded by `middleware.ts`. Public routes are `/`, `/login`, and `/auth/callback`.

### Environment variables

Copy `.env.example` (repo root) to `apps/web/.env.local` and fill in the values. Only these three names are used by the web app, and all of them are public (they reach the browser):

- `NEXT_PUBLIC_SUPABASE_URL`
- `NEXT_PUBLIC_SUPABASE_ANON_KEY`
- `NEXT_PUBLIC_API_URL`

Never put the service role key in the web app. It belongs to the API only.

### Supabase dashboard (one time per project)

1. **Authentication > Providers > Email:** enable the Email provider. Magic links use it. Leave "Confirm email" on.
2. **Authentication > Providers > Google:** enable Google. Paste the Client ID and Client Secret from a Google OAuth client (see below).
3. **Authentication > URL Configuration > Redirect URLs:** add both of these:
   - `http://localhost:3000/auth/callback`
   - `https://<production-domain>/auth/callback`
   
   The app sends `?next=` on this URL. If Supabase rejects the query string, add `http://localhost:3000/**` and the matching production pattern instead.
4. **Authentication > URL Configuration > Site URL:** set it to the production URL (or `http://localhost:3000` for local-only work).

### Google OAuth client (Google Cloud Console)

1. Create or select a project. Configure the OAuth consent screen (External, app name "Mise en Place").
2. **APIs & Services > Credentials > Create credentials > OAuth client ID**, type **Web application**.
3. Under **Authorized redirect URIs**, add the Supabase callback URL shown in the Google provider settings in Supabase. It has the form `https://<project-ref>.supabase.co/auth/v1/callback`. Do not add the app's `/auth/callback` here.
4. Copy the Client ID and Client Secret into the Supabase Google provider.

## Scripts

| Script | What it does |
|---|---|
| `pnpm dev` | Next dev server on http://localhost:3000 |
| `pnpm build` | Production build |
| `pnpm lint` | ESLint |
| `pnpm typecheck` | `tsc --noEmit` |
| `pnpm test` | Vitest: auth redirects, onboarding validation and flow, API client, home gate, library view and filters |

## Layout

```
app/                 routes: /, /login, /auth/callback, /onboarding, /library, /plan, /pantry, /settings
middleware.ts        refreshes the Supabase session; redirects signed-out users from protected routes
components/          providers, site header and nav, placeholder page
components/auth/     login form, sign-out button
components/onboarding/ onboarding flow, step fields, home-page profile gate
components/library/  library list view, filter chips, recipes query hook
lib/supabase/        browser, server, and middleware Supabase clients; env helper
lib/auth/redirect.ts pure redirect and `next` helpers (unit tested)
lib/api-client.ts    typed API client (packages/api-client) with the Supabase Bearer token
lib/onboarding/      onboarding form model: option lists, validation, profile mapping (unit tested)
lib/library/         library URL and query mapping (unit tested)
lib/api.ts           legacy apiFetch helper (not used by the onboarding flow)
components/ui/       shadcn/ui components: button, card, input
lib/utils.ts         cn() helper
styles/globals.css   Tailwind import, design tokens, base styles
tests/               Vitest unit tests
components.json      shadcn/ui config (add components with `pnpm dlx shadcn@latest add <name>`)
```

## Design tokens

Source: `docs/SSD.md` section 8.3, "warm editorial kitchen". Tokens are CSS variables in `styles/globals.css`:

- Light values are on `:root`. Dark values are on `.dark`.
- With no theme class, the `prefers-color-scheme` setting picks the theme (`:root:not(.light)`). A manual toggle comes later.
- `@theme inline` exposes each token as a Tailwind color, for example `bg-background`, `text-primary`, `border-border`.

| Token | Tailwind class | Light | Dark | Role |
|---|---|---|---|---|
| `--background` | `bg-background` | `#FBF7EF` cream | `#1A1814` | Page background |
| `--foreground` | `text-foreground` | `#2A2520` ink | `#F2EDE3` | Body text |
| `--surface` | `bg-surface` | `#FFFFFF` | `#24211C` | Cards, nav bars |
| `--muted` | `text-muted` | `#7A7063` | `#A89E90` | Secondary text |
| `--primary` | `bg-primary`, `text-primary` | `#3F6B4A` herb green | `#7FAF88` | Primary actions, active nav, focus ring |
| `--primary-foreground` | `text-primary-foreground` | `#FBF7EF` | `#14201A` | Text on primary |
| `--accent` | `text-accent` | `#C8553D` tomato | `#E07A62` | Accent highlights |
| `--secondary` | `bg-secondary` | `#E2B04A` saffron | `#E8C06B` | Secondary highlights |
| `--border` | `border-border` | `#E8E0D2` | `#3A352D` | Borders and dividers |

shadcn/ui aliases, derived from the tokens above: `--card`, `--card-foreground`, `--muted-foreground`, `--input`, `--ring`.

Other values:

- `--radius` is 12px (`rounded-card`). Chips use `rounded-chip` (999px).
- Fonts: Fraunces for headings (`font-serif`, weights 500 to 700) and Inter for body (`font-sans`). Both load through `next/font/google` in `app/layout.tsx`.
- Touch targets are at least 44px (`h-11`, nav links `min-h-14` on mobile).

## Layout rules

- 16px side gutter (`px-4`) on every screen.
- Below `md` (768px): wordmark in the header and a bottom tab bar. At `md` and up: top navigation in the header.
- No horizontal scroll at 375px.
