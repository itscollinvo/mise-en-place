# @mise/web

Next.js 15 (App Router) frontend for Mise en Place. Stack: TypeScript (strict), Tailwind CSS v4, shadcn/ui (base components), TanStack Query, Vitest + React Testing Library, ESLint (flat config, `next/core-web-vitals`).

Scope: app shell, design tokens, and Supabase Auth sign-in (JYR-13). The generated API client is not in yet (JYR-9); until then `lib/api.ts` provides a temporary `apiFetch` helper.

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
| `pnpm test` | Vitest (one smoke test for the home page) |

## Layout

```
app/                 routes: /, /login, /auth/callback, /library, /plan, /pantry, /settings
middleware.ts        refreshes the Supabase session; redirects signed-out users from protected routes
components/          providers, site header and nav, placeholder page
components/auth/     login form, sign-out button
lib/supabase/        browser, server, and middleware Supabase clients; env helper
lib/auth/redirect.ts pure redirect and `next` helpers (unit tested)
lib/api.ts           temporary apiFetch with the Bearer token (replaced by JYR-9)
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
