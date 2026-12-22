# SlothQuant web client

Single-page application for the SlothQuant backend. It talks only to the HTTP API under `/api/v1`.

## Commands

| Command | What it does |
| --- | --- |
| `pnpm dev` | Dev server on port 5173; `/api` is proxied to `http://localhost:8000` (override with `SQ_API_URL`), event streams unbuffered |
| `pnpm build` | Type-check and build into `dist/` (serve it from the backend with `SQ_STATIC_DIR=frontend/dist`) |
| `pnpm preview` | Serve the build on port 4173 |
| `pnpm typecheck` / `pnpm lint` / `pnpm test` | TypeScript 7 strict, oxlint, vitest |
| `pnpm gen:api` | Regenerate `src/lib/api/schema.d.ts` from `../backend/openapi.json` (first run `uv run python scripts/export_openapi.py` in `backend/`) |

## Layout

- `src/styles/` design tokens as CSS variables (light and dark, up / down colour convention).
- `src/ui/` component kit; import from `@/ui`.
- `src/lib/` API client (`@/lib/api`), query keys (`@/lib/query`), event stream and streaming POST (`@/lib/stream`), formatters (`@/lib/format`), hooks (`@/lib/hooks`).
- `src/charts/` chart components and validated palettes; import from `@/charts`.
- `src/app/` providers, shell, route registry, guards.
- `src/features/<name>/` one directory per feature.

## Adding a feature

Create `src/features/<name>/routes.tsx` with a default export. The shell discovers it at build time
(`src/app/discover.ts`); no shell file needs editing.

```tsx
import { defineFeature, NAV_ORDER } from '@/app/feature'
import { ChartIcon } from '@/ui'

export default defineFeature({
  id: 'markets',                                   // unique, the directory name
  routes: [{ path: 'markets', element: <MarketsPage /> }, { path: 'markets/:symbol', element: <SymbolPage /> }],
  adminRoutes: [],                                 // inside the shell, administrators only
  publicRoutes: [],                                // for visitors who are not signed in
  passwordChangeRoutes: [],                        // the only page open with a temporary password (the auth feature has it)
  nav: [{ id: 'markets', label: 'Markets', to: '/markets', icon: ChartIcon, order: NAV_ORDER.markets }],
  settings: [],                                    // tabs under /settings: { id, label, path, order, element }
  symbolPath: (symbol) => `/markets/${symbol}`,    // turns on the header's symbol search
  usesSelection: true,                             // turns on the world and account selectors
})
```

- Route paths are relative to `/` and render inside the signed-in shell. Use `lazy` routes for heavy pages.
- Navigation entries are sorted by `order`; `admin: true` hides an entry from other users.
- The selected world and account come from `useSelection()` (`@/app/selection`). Only ids are stored, per
  user, and they are validated against the server. The selectors stay hidden until a feature sets
  `usesSelection`, and hide again if `/worlds` or `/accounts` are not available.
- Docked side panel: one feature may set `sidePanel: { id, title, icon, component, page? }`. The shell renders a
  header button and docks the component beside every page except `page`, its own full page; pages describe themselves to it with
  `useProvidePageContext()` and the panel reads that with `usePageContext()` (`@/app/pageContext`).
- Server events: `useEventStream(kind, handler)` subscribes to the single `/api/v1/stream` connection;
  `eventStream.invalidateOn(kind, rule)` (`@/lib/stream/eventStream`) maps an event to the query keys to invalidate.
- Query keys: `createKeys('<resource>')` in `@/lib/query`.

## Rules

- Money and quantities are decimal strings: format with `@/lib/format`, never `Number()` arithmetic on ledger values.
- Gains and losses use `<Change>` or `formatChange` (sign and arrow, never colour alone).
- Model output and news are untrusted: render with `<Markdown>` from `@/ui/Markdown` (kept out of `@/ui` because its parser is large); never `dangerouslySetInnerHTML`.
- Time series use `PriceChart` / `TimeSeriesChart` (one value axis, table view included).
