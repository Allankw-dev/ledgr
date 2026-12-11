import axios from 'axios';
import { SESSION_CLIENT_HEADER, useAuthStore } from '../store/authStore';
import { refreshAccessToken } from './session';

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:4000';

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  headers: { 'Content-Type': 'application/json' },
});

// Sign-in endpoints go to this site's OWN origin, which forwards them to the API (vercel.json in production, the
// Vite dev server locally). That makes the HttpOnly refresh cookie first-party. Everything else goes straight to
// the API with the access token in the Authorization header, as before (no cookie, no Vercel hop or size limit).
export function isSessionPath(url: string | undefined): boolean {
  return Boolean(url && url.startsWith('/api/auth/'));
}

apiClient.interceptors.request.use((config) => {
  const token = useAuthStore.getState().token;
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  if (isSessionPath(config.url)) {
    config.baseURL = '';
    config.headers.set(SESSION_CLIENT_HEADER);
  }
  return config;
});

// Access tokens are short-lived. On a 401 we try ONE silent refresh (api/session.ts, using the cookie) and replay
// the request; only if that fails does the session end and the UI fall back to the login screen.

// The backend's shared auth dependency (core/deps.py) answers a dead/expired
// access token with exactly this message. Other 401s — wrong password on a
// "confirm your password" form, a bad 2FA code — are ordinary errors for the
// calling screen to show, and must not sign anyone out.
const SESSION_EXPIRED_DETAIL = 'Invalid or expired token';

apiClient.interceptors.response.use(
  (response) => response,
  async (error) => {
    const original = error.config as (typeof error.config & { _retried?: boolean }) | undefined;
    const isSessionExpiry =
      error.response?.status === 401 &&
      error.response?.data?.detail === SESSION_EXPIRED_DETAIL &&
      Boolean(original?.headers?.Authorization);

    if (!isSessionExpiry || !original) return Promise.reject(error);

    if (!original._retried) {
      original._retried = true;
      try {
        const newToken = await refreshAccessToken();
        if (newToken) {
          original.headers.Authorization = `Bearer ${newToken}`;
          return apiClient(original);
        }
      } catch {
        // Network trouble while refreshing: fail this request, keep the session.
        return Promise.reject(error);
      }
    }
    // No sign-in cookie, the server refused it, or a fresh token was rejected too: the session is over.
    useAuthStore.getState().logout();
    return Promise.reject(error);
  }
);

// GET that sends the ETag from the last answer and resolves to null when the server says nothing changed (304).
// Polled chat threads use it, so an idle chat costs a header exchange instead of a full download and re-render.
export async function getIfChanged<T>(url: string, etag: string | null): Promise<{ data: T; etag: string | null } | null> {
  const res = await apiClient.get<T>(url, {
    headers: etag ? { 'If-None-Match': etag } : undefined,
    validateStatus: (status) => (status >= 200 && status < 300) || status === 304,
  });
  if (res.status === 304) return null;
  const tag = res.headers['etag'];
  return { data: res.data, etag: typeof tag === 'string' ? tag : null };
}

// True when the server says the thing is gone for good (404), so retrying cannot help.
export function isNotFound(error: unknown): boolean {
  return axios.isAxiosError(error) && error.response?.status === 404;
}

// Extracts a human-readable error message from any error thrown during
// an API call (axios errors, native errors, or unknown values).
export function getErrorMessage(error: unknown, fallback = 'An unexpected error occurred'): string {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail;
    return (
      (typeof detail === 'string' ? detail : undefined) ||
      error.response?.data?.message ||
      error.response?.data?.error ||
      error.message ||
      fallback
    );
  }
  if (error instanceof Error) {
    return error.message;
  }
  return 'An unexpected error occurred';
}