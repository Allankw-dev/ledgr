import axios, { AxiosError, type AxiosAdapter, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient, isSessionPath } from '../api/client';
import { bootstrapSession, LEGACY_STORAGE_KEY, refreshAccessToken } from '../api/session';
import { USER_STORAGE_KEY, useAuthStore } from '../store/authStore';

const USER = { id: 'u1', email: 'p@x.example', full_name: 'P', role: 'PARENT', school_id: 's1' } as const;

function httpError(status: number, detail = 'nope'): AxiosError {
  const config = { headers: {} } as InternalAxiosRequestConfig;
  return new AxiosError('failed', String(status), config, null, {
    status, statusText: '', headers: {}, config, data: { detail },
  });
}

beforeEach(() => {
  localStorage.clear();
  useAuthStore.setState({ token: null, user: null, status: 'checking' });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('page load', () => {
  it('asks nothing of a browser that has never signed in', async () => {
    const post = vi.spyOn(axios, 'post');

    await bootstrapSession();

    expect(post).not.toHaveBeenCalled();
    expect(useAuthStore.getState().status).toBe('ready');
  });

  it('gets a fresh access token from the cookie for someone who signed in before', async () => {
    useAuthStore.setState({ user: USER });
    const post = vi.spyOn(axios, 'post').mockResolvedValue({ data: { token: 'fresh', user: USER } });

    await bootstrapSession();

    expect(post).toHaveBeenCalledWith('/api/auth/refresh', {}, { headers: { 'X-Requested-With': 'ledgr' } });
    expect(useAuthStore.getState()).toMatchObject({ token: 'fresh', status: 'ready' });
  });

  it('moves a refresh token left in localStorage by the previous version into the cookie, then deletes it', async () => {
    localStorage.setItem(LEGACY_STORAGE_KEY, JSON.stringify({ state: { token: 'old', refreshToken: 'legacy-rt', user: USER } }));
    const post = vi.spyOn(axios, 'post').mockResolvedValue({ data: { token: 'fresh', user: USER } });

    await bootstrapSession();

    expect(post).toHaveBeenCalledWith('/api/auth/refresh', { refresh_token: 'legacy-rt' }, expect.anything());
    expect(localStorage.getItem(LEGACY_STORAGE_KEY)).toBeNull();
    expect(useAuthStore.getState().token).toBe('fresh');
  });

  it('forgets the person when the server says the sign-in is over', async () => {
    useAuthStore.setState({ user: USER });
    localStorage.setItem(LEGACY_STORAGE_KEY, JSON.stringify({ state: { refreshToken: 'dead' } }));
    vi.spyOn(axios, 'post').mockRejectedValue(httpError(401));

    await bootstrapSession();

    expect(useAuthStore.getState()).toMatchObject({ token: null, user: null, status: 'ready' });
    expect(localStorage.getItem(LEGACY_STORAGE_KEY)).toBeNull();
  });

  it('keeps the person (and any old token) when the network is down, so the next load can retry', async () => {
    useAuthStore.setState({ user: USER });
    localStorage.setItem(LEGACY_STORAGE_KEY, JSON.stringify({ state: { refreshToken: 'still-good' } }));
    vi.spyOn(axios, 'post').mockRejectedValue(new AxiosError('Network Error'));

    await bootstrapSession();

    expect(useAuthStore.getState()).toMatchObject({ token: null, user: USER, status: 'ready' });
    expect(localStorage.getItem(LEGACY_STORAGE_KEY)).not.toBeNull();
  });

  it('shares one refresh between callers that ask at the same time', async () => {
    const post = vi.spyOn(axios, 'post').mockResolvedValue({ data: { token: 'fresh', user: USER } });

    const [a, b] = await Promise.all([refreshAccessToken(), refreshAccessToken()]);

    expect(post).toHaveBeenCalledTimes(1);
    expect([a, b]).toEqual(['fresh', 'fresh']);
  });
});

describe('what is stored on the device', () => {
  it('never writes a token to localStorage', () => {
    useAuthStore.getState().setSession('access-token-value', USER);

    const everything = Object.keys(localStorage).map((k) => localStorage.getItem(k)).join(' ');
    expect(everything).not.toContain('access-token-value');
    expect(JSON.parse(localStorage.getItem(USER_STORAGE_KEY)!).state).toEqual({ user: USER });
  });

  it('signs out on the server through the cookie and forgets everything locally', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}'));
    useAuthStore.getState().setSession('t', USER);

    useAuthStore.getState().logout();

    expect(fetchSpy).toHaveBeenCalledWith('/api/auth/logout', expect.objectContaining({
      method: 'POST',
      body: '{}',
      headers: expect.objectContaining({ 'X-Requested-With': 'ledgr' }),
    }));
    expect(useAuthStore.getState()).toMatchObject({ token: null, user: null });
  });
});

describe('the API client', () => {
  function capture(): { adapter: AxiosAdapter; seen: InternalAxiosRequestConfig[] } {
    const seen: InternalAxiosRequestConfig[] = [];
    const adapter: AxiosAdapter = async (config) => {
      seen.push(config);
      return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
    };
    return { adapter, seen };
  }

  it('sends sign-in calls to this site with the client header, and everything else to the API', async () => {
    const { adapter, seen } = capture();

    await apiClient.post('/api/auth/login', {}, { adapter });
    await apiClient.get('/api/students', { adapter });

    expect(seen[0].baseURL).toBe('');
    expect(seen[0].headers.get('X-Requested-With')).toBe('ledgr');
    expect(seen[1].baseURL).not.toBe('');
    expect(seen[1].headers.get('X-Requested-With')).toBeUndefined();
    expect(isSessionPath('/api/authors')).toBe(false);
  });

  it('refreshes through the cookie once on an expired access token and replays the request', async () => {
    useAuthStore.setState({ token: 'expired', user: USER, status: 'ready' });
    vi.spyOn(axios, 'post').mockResolvedValue({ data: { token: 'fresh', user: USER } });
    const auth: (string | undefined)[] = [];
    const adapter: AxiosAdapter = async (config) => {
      auth.push(config.headers.Authorization as string | undefined);
      if (auth.length === 1) throw Object.assign(httpError(401, 'Invalid or expired token'), { config });
      return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config };
    };

    const { data } = await apiClient.get('/api/students', { adapter });

    expect(data).toEqual({ ok: true });
    expect(auth).toEqual(['Bearer expired', 'Bearer fresh']);
  });
});
