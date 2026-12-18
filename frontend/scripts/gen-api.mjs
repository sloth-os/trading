/**
 * Generate `src/lib/api/schema.d.ts` from the backend's OpenAPI document.
 *
 *   cd ../backend && uv run python scripts/export_openapi.py   # writes backend/openapi.json
 *   pnpm gen:api
 *
 * openapi-typescript 7 drives the JavaScript compiler API, which TypeScript 7 (the native compiler this project
 * type-checks with) no longer ships. The generator therefore gets the last JavaScript release, installed under
 * the alias `typescript-legacy`, through a resolve hook that applies to this process only.
 */
import { registerHooks } from 'node:module'
import { fileURLToPath } from 'node:url'

registerHooks({
  resolve(specifier, context, nextResolve) {
    return nextResolve(specifier === 'typescript' ? 'typescript-legacy' : specifier, context)
  },
})

const root = fileURLToPath(new URL('..', import.meta.url))
const input = process.argv[2] ?? `${root}../backend/openapi.json`
process.argv = [process.argv[0], 'openapi-typescript', input, '-o', `${root}src/lib/api/schema.d.ts`]
await import(new URL('../node_modules/openapi-typescript/bin/cli.js', import.meta.url).href)
