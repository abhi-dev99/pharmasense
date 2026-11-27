# Pharmasense web app

Next.js (App Router), exported as a static site and served by the API Lambda from the same origin (so `/api/*` needs no CORS or proxy in production).

```bash
npm ci
npm run dev        # http://localhost:3000 ; proxies /api/* to BACKEND_URL (default http://127.0.0.1:8000)
npm run build      # static export to out/ (aws/package.sh copies it into the Lambda package)
npx tsc --noEmit && npx eslint src
```

Auth is server-side: `POST /api/v1/auth/login` returns a JWT kept in `localStorage`; `src/lib/session.ts` attaches it to every request and signs the user out on a 401.
Every page is scoped to the signed-in hospital.
