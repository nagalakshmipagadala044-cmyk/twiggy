# Twiggy Genie Frontend

Next.js (App Router), TypeScript, and Tailwind CSS web client for Twiggy Genie.

## Run Locally

1. Copy `.env.example` to `.env.local` and set `NEXT_PUBLIC_API_URL` to your FastAPI backend URL (for example `http://127.0.0.1:8000`).
2. Install dependencies and start the dev server:

```bash
npm install
npm run dev
```

3. Verify lint and production build:

```bash
npm run lint
npm run build
```

## Screens

- `/login` — Register, Login, and "Try a demo user" (`POST /api/eval/token`).
- `/profile` — Dietary profile (`GET`/`PUT /api/me/profile`) and saved addresses (`GET`/`POST`/`DELETE /api/me/addresses`).
- `/chat` — Genie chat (`POST /api/genie/chat`), collapsible tool-call trace, `Confirm order` / `Not yet` bar, read-only live cart panel (`GET /api/cart`), and order tracking card (`GET /api/orders/{id}` polling every 4s while visible, cancel when `PLACED` or `ACCEPTED`).
- `/orders` — Order history list and detail view with status timeline.

## Deploy on Vercel

- **Framework Preset:** Next.js
- **Root Directory:** `frontend`
- **Build Command:** `npm run build` (default)
- **Output Directory:** `.next` (default)
- **Install Command:** `npm install` (default)
- **Environment Variable:** `NEXT_PUBLIC_API_URL` = your deployed FastAPI backend URL (no trailing slash)
