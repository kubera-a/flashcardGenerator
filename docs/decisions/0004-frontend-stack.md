# 0004. Frontend stack: React 19 + TypeScript + Vite + TanStack Query + axios

**Status:** Accepted
**Date:** 2026-05-09

## Context

flashcardGenerator's web UI has four pages — `HomePage`, `UploadPage`, `ReviewPage`, `PromptsPage` — each tied to a small set of HTTP endpoints on the FastAPI backend. The interaction model is simple but specific:

- Drag-and-drop file uploads (multipart).
- Polling a status endpoint until the background card-generation task completes.
- Lots of card-list rendering with optimistic updates on approve/reject/edit.
- Image rewriting in card content (`[IMAGE: filename]` → `<img src=...>`).

The frontend has to talk to a FastAPI backend it does not own at build time (CORS, ports, environment-driven base URLs differ between dev, Docker, and any future deploy). It does not need server-side rendering, framework-level routing magic, or full-stack data fetching. There's also no team — solo maintainer — so the stack should not require multiple ecosystems' worth of mental overhead.

## Decision

The frontend uses:

- **React 19 + TypeScript** — Component model with strict types from the schema layer down.
- **Vite** — Build tool. Fast dev server (`npm run dev` on port 5173), `tsc -b && vite build` for production.
- **TanStack Query** (formerly React Query) — Data-fetching, caching, polling, and mutation lifecycle. Query keys map cleanly to backend resources.
- **axios** — HTTP client wrapped in `frontend/src/api/client.ts`. Centralized base URL, error handling, and interceptors live there.
- **react-router-dom v7** — Client-side routing for the four pages.

These dependencies are pinned in `frontend/package.json`:

```json
"@tanstack/react-query": "^5.90.20",
"axios": "^1.13.4",
"react": "^19.2.0",
"react-router-dom": "^7.13.0"
```

The Docker build uses `frontend/Dockerfile` (multi-stage: Vite build → nginx static serve via `frontend/nginx.conf` on port 3000). In development, `npm run dev` runs Vite on 5173 and the FastAPI backend on 8000; CORS in `backend/main.py` allows both origins.

## Consequences

**Positive:**

- **Vite is fast.** HMR is sub-second on this codebase, and `vite build` produces a small static bundle that nginx can serve without a Node runtime in production.
- **TanStack Query is the right shape for this UI.** Polling (`refetchInterval`), automatic background refetch, optimistic updates, and mutation invalidation match what the review workflow needs. Without it, polling would be hand-rolled with `setInterval`s and cleanup bugs.
- **axios has the right interceptor model.** The 401/error path goes through one place; base URL is read from `import.meta.env.VITE_API_BASE_URL`; multipart uploads are first-class.
- **TypeScript types in `frontend/src/types/index.ts` mirror the FastAPI Pydantic schemas.** Drift is caught at compile time when the schemas change; the type files are small enough to maintain by hand.
- **Solo-maintainer-friendly.** No SSR runtime, no Node server in production, no framework-managed data layer. Bugs are local to the four page components.

**Negative:**

- **Type drift between backend and frontend.** Pydantic schemas are duplicated as TypeScript types by hand. A change to a backend response shape that no one mirrors in `frontend/src/types/` is a runtime error, not a compile error. (M5/M7 will likely add OpenAPI-driven type generation.)
- **No SSR or static generation.** Initial page load fetches the bundle, parses TypeScript-compiled JS, then makes API calls. For an internal tool that's fine; for a public-facing app you'd want Next.js or Remix for first-paint speed.
- **TanStack Query learning curve.** Mutation invalidation patterns and query key conventions take time to internalize. New contributors typically write incorrect cache invalidation on first attempt; concept doc planned in `learning-docs/`.
- **Two routers in the codebase.** FastAPI's path routing on the backend and react-router-dom on the frontend. They are not synchronized. A renamed route on the backend won't break the frontend at compile time — only at runtime when the request 404s.

**Alternatives considered and rejected:**

- **Next.js / Remix / TanStack Start.** Adds a Node server runtime in production. SSR overkill for an internal tool that talks to a separate FastAPI process anyway. The build tooling ecosystem and conventions are larger than what this app needs.
- **Plain `fetch` (no axios).** Workable, but the interceptor and request-cancellation paths are clunkier. Axios is small and fixes one specific category of pain (centralized error handling) for a small dependency cost.
- **SWR instead of TanStack Query.** Smaller and simpler, but TanStack Query's mutation lifecycle (`onMutate` for optimistic updates, `onSettled` for invalidation) is a better fit for the approve/reject/edit pattern. SWR would have been close to a tie if the UI were read-mostly.
- **Vue 3 / Svelte.** The maintainer's prior React experience tipped this. No technical reason against either, but the cost of a stack switch outweighs the benefit for a four-page app.

## References

- `frontend/package.json` — pinned versions.
- `frontend/src/api/client.ts` — axios + TanStack Query setup.
- `frontend/src/pages/` — page components (`HomePage.tsx`, `UploadPage.tsx`, `ReviewPage.tsx`, `PromptsPage.tsx`).
- `frontend/Dockerfile` + `frontend/nginx.conf` — production static serve.
- `backend/main.py:64-73` — CORS middleware; `allow_origins=CORS_ALLOWED_ORIGINS` is sourced from `config.settings.CORS_ALLOWED_ORIGINS` (env-driven, with sensible local-dev defaults) per M3 config centralization.
- ROADMAP § Milestone 7 — frontend test infrastructure (Vitest + React Testing Library) and `ReviewPage.tsx` split.
- `learning-docs/07-vitest-react-testing-library.md` — concept doc on the upcoming testing approach.
