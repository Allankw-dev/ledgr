import { act, renderHook } from '@testing-library/react';
import { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient, getIfChanged } from '../api/client';
import { usePolling } from '../hooks/usePolling';

async function tick(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe('usePolling backoff', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('keeps a fixed pace when no maximum is given, whatever the callback returns', async () => {
    const cb = vi.fn().mockResolvedValue(false);
    renderHook(() => usePolling(cb, 1000));
    await tick(5000);
    expect(cb).toHaveBeenCalledTimes(5);
  });

  it('slows down while nothing changes, never past the maximum', async () => {
    const cb = vi.fn().mockResolvedValue(false);
    renderHook(() => usePolling(cb, 1000, true, { maxIntervalMs: 3000 }));
    await tick(1000); // 1st at 1s, then waits 1.5s
    expect(cb).toHaveBeenCalledTimes(1);
    await tick(1500); // 2nd at 2.5s, then 2.25s
    expect(cb).toHaveBeenCalledTimes(2);
    await tick(2250); // 3rd at 4.75s, then capped at 3s
    expect(cb).toHaveBeenCalledTimes(3);
    await tick(3000);
    await tick(3000);
    expect(cb).toHaveBeenCalledTimes(5);
  });

  it('goes back to full speed as soon as something changes', async () => {
    let changed = false;
    const cb = vi.fn(async () => changed);
    renderHook(() => usePolling(cb, 1000, true, { maxIntervalMs: 8000 }));
    await tick(1000 + 1500 + 2250); // three quiet polls: the wait is now about 3.4s
    expect(cb).toHaveBeenCalledTimes(3);
    changed = true;
    await tick(3375); // the 4th finds a change...
    expect(cb).toHaveBeenCalledTimes(4);
    await tick(1000); // ...so the 5th comes one interval later
    expect(cb).toHaveBeenCalledTimes(5);
  });

  it('wake() brings a slowed poll straight back to the base interval', async () => {
    const cb = vi.fn().mockResolvedValue(false);
    const { result } = renderHook(() => usePolling(cb, 1000, true, { maxIntervalMs: 10_000 }));
    await tick(1000 + 1500 + 2250 + 3375); // four quiet polls: next wait about 5s
    expect(cb).toHaveBeenCalledTimes(4);
    act(() => result.current());
    await tick(1000);
    expect(cb).toHaveBeenCalledTimes(5);
  });

  it('does nothing while disabled', async () => {
    const cb = vi.fn();
    const { result } = renderHook(() => usePolling(cb, 1000, false, { maxIntervalMs: 3000 }));
    act(() => result.current());
    await tick(5000);
    expect(cb).not.toHaveBeenCalled();
  });
});

// A stand-in for the network: answers each request with the next queued reply, honouring validateStatus as
// axios's own adapters do.
type Reply = (config: InternalAxiosRequestConfig) => { status: number; data?: unknown; headers?: Record<string, string> };
const replies: Reply[] = [];
const fakeAdapter: AxiosAdapter = async (config) => {
  const reply = replies.shift();
  if (!reply) throw new Error('unexpected request');
  const { status, data = '', headers = {} } = reply(config);
  const response = { data, status, statusText: '', headers, config, request: {} } as AxiosResponse;
  if (config.validateStatus ? config.validateStatus(status) : status >= 200 && status < 300) return response;
  throw new AxiosError('Request failed', 'ERR_BAD_RESPONSE', config, {}, response);
};

describe('getIfChanged', () => {
  const realAdapter = apiClient.defaults.adapter;
  beforeEach(() => {
    replies.length = 0;
    apiClient.defaults.adapter = fakeAdapter;
  });
  afterEach(() => {
    apiClient.defaults.adapter = realAdapter;
  });

  it('returns the data and the ETag, then null on a 304 for that ETag', async () => {
    replies.push((config) => {
      expect(config.headers?.['If-None-Match']).toBeUndefined();
      return { status: 200, data: [{ id: 1 }], headers: { etag: '"v1"' } };
    });
    const first = await getIfChanged<{ id: number }[]>('/thread', null);
    expect(first).toEqual({ data: [{ id: 1 }], etag: '"v1"' });

    replies.push((config) => {
      expect(config.headers?.['If-None-Match']).toBe('"v1"');
      return { status: 304 };
    });
    expect(await getIfChanged('/thread', first!.etag)).toBeNull();
  });

  it('still rejects on real errors', async () => {
    replies.push(() => ({ status: 500 }));
    await expect(getIfChanged('/thread', '"v1"')).rejects.toBeTruthy();
  });
});
