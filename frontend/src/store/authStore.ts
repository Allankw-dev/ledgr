import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import type { AuthUser } from '../types';

// Sign-in tokens never touch localStorage (docs/design-cookie-sessions.md):
// - the short-lived ACCESS token lives only in memory, in this store, and is gone when the page is closed;
// - the long-lived REFRESH token is an HttpOnly cookie the server sets on /api/auth. No script can read it,
//   including this one. On page load api/session.ts asks /api/auth/refresh for a fresh access token.
// What IS kept between visits is the signed-in person's display details (name, role, school): no secret, and it
// tells the app a sign-in may exist, so a visitor who never signed in doesn't trigger a refresh call at all.

export const USER_STORAGE_KEY = 'ledgr-user';
// Same-origin requests to /api/auth carry this, which is what lets the server use the cookie (core/session_cookie.py).
export const SESSION_CLIENT_HEADER = { 'X-Requested-With': 'ledgr' } as const;

// 'checking' while the page-load refresh is in flight; protected screens wait for it instead of bouncing to /login.
export type SessionStatus = 'checking' | 'ready';

interface AuthState {
  token: string | null;
  user: AuthUser | null;
  status: SessionStatus;
  setSession: (token: string, user: AuthUser) => void;
  // Used after a silent refresh: keeps the same user.
  setToken: (token: string) => void;
  setStatus: (status: SessionStatus) => void;
  // Merges a partial patch into the current user — used after a self-service
  // profile edit so the sidebar reflects the new name/phone immediately,
  // without forcing a re-login just to refresh the JWT's cached claims.
  updateUser: (patch: Partial<AuthUser>) => void;
  // Signs out here and on the server, and tells this browser's other tabs.
  logout: () => void;
  // Forgets the session locally only (another tab already signed out, or the server refused the refresh cookie).
  clearLocal: () => void;
}

// Other tabs of the same site hear about a sign-out or a fresh access token through this channel.
const channel: BroadcastChannel | null =
  typeof window !== 'undefined' && 'BroadcastChannel' in window ? new BroadcastChannel('ledgr-session') : null;

export type SessionMessage = { type: 'token'; token: string } | { type: 'logout' };

export function announce(message: SessionMessage): void {
  channel?.postMessage(message);
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set, get) => ({
      token: null,
      user: null,
      status: 'checking',
      setSession: (token, user) => set({ token, user, status: 'ready' }),
      setToken: (token) => set({ token }),
      setStatus: (status) => set({ status }),
      updateUser: (patch) => {
        const { user } = get();
        if (user) set({ user: { ...user, ...patch } });
      },
      clearLocal: () => set({ token: null, user: null, status: 'ready' }),
      logout: () => {
        get().clearLocal();
        announce({ type: 'logout' });
        // Ask the server to end this sign-in (revoke the refresh token family and clear the cookie). Fire-and-forget:
        // signing out locally must never wait on, or fail because of, the network. Plain fetch, not apiClient,
        // because the client imports this store.
        fetch('/api/auth/logout', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...SESSION_CLIENT_HEADER },
          body: '{}',
          keepalive: true,
        }).catch(() => {});
      },
    }),
    {
      name: USER_STORAGE_KEY,
      // Display details only. Never the token.
      partialize: (state) => ({ user: state.user }),
    }
  )
);

if (channel) {
  channel.onmessage = (event: MessageEvent<SessionMessage>) => {
    const message = event.data;
    if (message?.type === 'logout') useAuthStore.getState().clearLocal();
    else if (message?.type === 'token' && useAuthStore.getState().user) useAuthStore.getState().setToken(message.token);
  };
}
