# MatchHire Frontend

React (Vite + TypeScript) candidate-facing app for job discovery and
personalized matches. Consumes the Phase 5A candidate API
(`docs/CANDIDATE_API.md`).

## Setup

```sh
npm install
cp .env.example .env   # optional; defaults work for local dev
```

## Development

```sh
npm run dev
```

The dev server runs on http://localhost:5173 and proxies `/api` to the
Django backend at `http://localhost:8000` (override with
`VITE_API_PROXY_TARGET`). The backend must be running (Postgres + Redis +
`python manage.py runserver`).

## Scripts

| Command | Purpose |
| --- | --- |
| `npm run dev` | Vite dev server |
| `npm test` | Vitest unit/component tests |
| `npm run typecheck` | `tsc -b` type checking |
| `npm run lint` | ESLint |
| `npm run build` | Typecheck + production build to `dist/` |

## Authentication

Browser auth uses the backend's httpOnly JWT cookies
(`mh_access`/`mh_refresh`). The API client sends `credentials: "include"`,
adds `X-CSRFToken` (from the `csrftoken` cookie) on unsafe methods, and
silently refreshes once via `POST /api/auth/cookie/refresh/` on a 401.
No tokens are stored in web storage.

There is no `/api/me/` endpoint, so session state is probed with an
authenticated request on app load; a 401 (after refresh attempt) means
anonymous and routes redirect to `/login`.
