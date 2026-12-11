# Design: move sign-in tokens out of localStorage

Status: **steps 1 to 3 built (December 2026); step 4 (remove the fallback) is due about 30 days after release.**

## What was built
- **Decision 1: option A, Vercel rewrite, narrowed to `/api/auth/*` only.** Every token is issued, rotated and
  revoked under `/api/auth`, so only those requests go through Vercel (`frontend/vercel.json`). Every other call
  still goes straight to the API with the Authorization header, so uploads, the AI assistant and long requests never
  meet Vercel's proxy limits (120 s timeout, ~4.5 MB bodies). Locally the Vite dev server proxies the same path.
- **Decision 2:** protected screens show "Signing you in…" while the page-load refresh runs. A browser that has
  never signed in makes no refresh call at all.
- **Decision 3:** no staging environment exists, so the browser check (Chrome and Safari) is done on production
  right after deploy, with the old body-token flow still in place as the fallback.
- Backend: `app/core/session_cookie.py`; tests in `tests/test_session_cookie.py`. The cookie is `ledgr_rt`,
  HttpOnly, SameSite=Strict, Path=/api/auth, Secure on any production-like server.
- Frontend: `src/api/session.ts` (page-load refresh, shared refresh, one-time move of an old localStorage token),
  `src/store/authStore.ts` (token in memory; only display details in `ledgr-user`), BroadcastChannel
  `ledgr-session` between tabs; tests in `src/__tests__/session.test.ts`.
- Verified end to end with the real backend behind the Vite proxy: sign-in sets the cookie and returns no refresh
  token in the body; refresh works with the cookie alone; the same cookie with a foreign Origin gets 403; sign-out
  clears the cookie and the old cookie is then refused; a request without the header (an old tab) still gets the
  body token.

## Before and after deploying
- `FORWARDED_ALLOW_IPS` on Render must be `*`. Through Vercel, the visitor's IP arrives as the left-most
  `X-Forwarded-For` entry (Vercel overwrites the header, so it can't be spoofed through Vercel). With the default
  `127.0.0.1` every sign-in would count against Vercel's address in one shared rate-limit bucket.
- `CORS_ORIGINS` must contain the site (it already does): the API checks the Origin of every cookie request against it.
- If the API ever moves off `ledgr-ek9e.onrender.com`, change the rewrite in `frontend/vercel.json`.
- After deploying, in Chrome and in Safari: sign in, reload (you should stay signed in), wait 15+ minutes and click
  around (silent refresh), sign out, reload (you should stay signed out). DevTools > Application > Cookies should show
  `ledgr_rt` as HttpOnly, and Local Storage should hold no token.

## Original proposal

## Problem
`frontend/src/store/authStore.ts` persists the access token and the refresh token in `localStorage` (key `ledgr-auth`). Any script that runs on the page (an XSS bug, a compromised npm package) can read both, and the refresh token is valid for up to 30 days idle or 90 days absolute. The Report-Only CSP in `vercel.json` helps but does not make this safe.

## Where tokens flow today (verified in code)
- Issued: `register-parent`, `register-school`, `login`, `google`, `2fa/verify-login`, all through `_build_token_response` in `backend/app/routers/auth.py`.
- Rotated: `POST /api/auth/refresh` (single-use, 30 s reuse grace for two tabs, `refresh_token_service.py`).
- Revoked: `POST /api/auth/logout`.
- Read in the browser: `store/authStore.ts`, `api/client.ts`, `pages/AuthPage.tsx`.
- `main.py` sets CORS `allow_credentials=False` on purpose ("No cookies are used anywhere"). This design changes that, so it must be done deliberately.

## Proposal
1. **Refresh token → httpOnly cookie.** `Set-Cookie: ledgr_rt=...; HttpOnly; Secure; SameSite=Strict; Path=/api/auth; Max-Age=<existing expiry>`. JavaScript can no longer read it. Scoped to `/api/auth` so it is only sent to the refresh and logout endpoints.
2. **Access token → memory only.** Remove Zustand `persist` for tokens (keep only non-secret `user` display data if wanted). The access token lives in a JS variable and is lost on reload.
3. **Bootstrap on page load.** The app calls `/api/auth/refresh` once (cookie sent automatically) to get a fresh access token, showing a loading state meanwhile. The existing 401 → refresh → retry logic in `api/client.ts` stays, minus the body token.
4. **CSRF protection** for the two cookie-authenticated endpoints (`refresh`, `logout`): SameSite=Strict, plus require a custom header (`X-Requested-With: ledgr`) and reject requests whose `Origin` is not in `CORS_ORIGINS`. Every other endpoint still uses the `Authorization` header, so it is not CSRF-able.
5. **Multi-tab:** replace the `storage` event listener with a `BroadcastChannel` that shares the new access token between tabs. The backend's 30 s reuse grace already covers two tabs refreshing together.
6. **Migration without logging anyone out.** For one release the backend accepts the refresh token in the request body *or* the cookie. On load, a client that still has `ledgr-auth` in localStorage sends its refresh token once, receives the cookie, then deletes the localStorage entry. After about 30 days (the idle lifetime) remove body support.

## The real obstacle: cross-site cookies
Today the frontend is on Vercel (`*.vercel.app`) and the API is on a different host. A `SameSite=Strict` cookie is **not sent** cross-site, and `SameSite=None` cookies are blocked or partitioned by Safari and increasingly Chrome. So this only works if the browser sees the API as same-site. Two ways:

| Option | How | Cost |
|---|---|---|
| A. Vercel rewrite (recommended) | In `vercel.json` add a rewrite `/api/:path*` → the backend URL, placed before the catch-all. The browser talks only to the frontend origin, so the cookie is first-party and CORS is not needed for the app. `VITE_API_URL` becomes empty/relative. | Every API call goes through Vercel (extra hop, Vercel timeout and body-size limits). M-Pesa and other webhooks keep calling the backend directly, so they are unaffected. |
| B. Custom domain | Serve the app at `app.<domain>` and the API at `api.<domain>`, same registrable domain, cookie `Domain=<domain>`. | Needs a domain you own and DNS/TLS setup. Cleanest long-term. |

## Risks and honest limits
- **XSS is not eliminated.** A script running on the page can still use the in-memory access token (about 15 minutes) and call the API as the user. What improves: nothing long-lived can be copied out and replayed later, and the refresh token cannot be exfiltrated.
- Cookie scope mistakes can break sign-in everywhere. Hence the staged rollout.
- First paint is slower by one refresh call.
- Anything else that reads `localStorage['ledgr-auth']` breaks (only the three files above were found; tests such as `mpesaAvailability.test.tsx` must be updated).

## Work plan (each step its own PR)
1. Backend: cookie support in `_build_token_response`, `refresh`, `logout`; Origin/header check; keep body fallback. Tests: cookie flags, missing header rejected, wrong Origin rejected, body fallback works, reuse-grace unchanged, logout clears cookie.
2. Frontend: memory-only token, bootstrap refresh, BroadcastChannel, one-time localStorage migration. Tests with Vitest for bootstrap, migration, and a 401 retry.
3. Deploy config: the chosen option A or B; staging check in a real browser (Chrome and Safari).
4. After about 30 days: remove body fallback and the migration code.

## Decisions needed
1. Option A (Vercel rewrite) or B (custom domain)?
2. Is a short loading state on every page load acceptable?
3. Can I assume a staging environment exists where Safari can be tested before production? (I cannot run the app or a browser against it from this session.)

## Not verified
I read the auth code but could not run the backend, frontend or tests in this session. CI is also blocked by the GitHub billing lock, so nothing here is tested.
