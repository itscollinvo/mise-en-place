# @mise/web

Next.js 15 (App Router) frontend for Mise en Place. Stack: TypeScript (strict), Tailwind CSS v4, shadcn/ui (base components), TanStack Query, Vitest + React Testing Library, ESLint (flat config, `next/core-web-vitals`).

Scope: app shell and design tokens only. No auth and no API calls yet (auth is JYR-13, API client is JYR-9).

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
app/                 routes: /, /library, /plan, /pantry, /settings (placeholders)
components/          providers, site header and nav, placeholder page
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
