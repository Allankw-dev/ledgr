import axios from 'axios';
import type { AuthUser } from '../types';
import { announce, SESSION_CLIENT_HEADER, useAuthStore } from '../store/authStore';

// Where the previous version of the app kept both tokens. Read once, moved into the HttpOnly cookie, then deleted.
// Remove this migration about 30 days after release (the refresh token's idle lifetime): any entry left by then
// holds an expired token anyway.
export const LEGACY_STORAGE_KEY = 'ledgr-auth';

function legacyRefreshToken(): string | null {
  try {
    const raw = localStorage.getItem(LEGACY_STORAGE_KEY);
    const token = raw ? JSON.parse(raw)?.state?.refreshToken : null;
    return typeof token === 'string' && token ? token : null;
  } catch {
    return null;
  }
}

interface RefreshResponse {
  token: string;
  user: AuthUser;
}

let inFlight: Promise<string | null> | null = null;

/**
 * Swaps the sign-in cookie for a fresh access token. Concurrent callers share one request: refresh tokens are
 * single-use, so two parallel refreshes would race.
 *
 * Resolves to null when the server says there is no valid sign-in (the session is over). Rejects on network trouble,
 * which must not sign anyone out.
 *
 * The request goes to this site's own /api/auth, which Vercel forwards to the API (vercel.json; the Vite dev server
 * does the same locally), so the browser treats the cookie as first-party.
 */
export function refreshAccessToken(): Promise<string | null> {
  if (inFlight) return inFlight;
  const legacy = legacyRefreshToken();
  inFlight = axios
    .post<RefreshResponse>('/api/auth/refresh', legacy ? { refresh_token: legacy } : {}, {
      headers: SESSION_CLIENT_HEADER,
    })
    .then(({ data }) => {
      localStorage.removeItem(LEGACY_STORAGE_KEY); // the server now holds it as a cookie
      const current = useAuthStore.getState().user;
      useAuthStore.getState().setSession(data.token, { ...current, ...data.user });
      announce({ type: 'token', token: data.token });
      return data.token;
    })
    .catch((err) => {
      const status = axios.isAxiosError(err) ? err.response?.status : undefined;
      if (status === 401 || status === 403) {
        localStorage.removeItem(LEGACY_STORAGE_KEY);
        return null;
      }
      throw err;
    })
    .finally(() => {
      inFlight = null;
    });
  return inFlight;
}

/**
 * Runs once when the app starts. Someone who has signed in on this browser before gets a fresh access token from
 * the cookie; someone who never has is not asked anything. Protected screens wait (status 'checking') until this
 * settles, instead of bouncing a signed-in person to /login.
 */
export async function bootstrapSession(): Promise<void> {
  const store = useAuthStore.getState();
  if (!store.user && !legacyRefreshToken()) {
    store.setStatus('ready');
    return;
  }
  try {
    const token = await refreshAccessToken();
    if (!token) useAuthStore.getState().clearLocal();
  } catch {
    // Offline or the server is unreachable: keep the person's details so the next load can try again.
  } finally {
    useAuthStore.getState().setStatus('ready');
  }
}
