import { describe, expect, it, vi } from 'vitest';
import { reloadOnStaleChunk, shouldReload } from '../lib/staleChunkReload';

function memoryStorage() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
  };
}

describe('reloading after a deploy removed a screen file', () => {
  it('reloads once, then lets a repeat failure within a minute reach the error screen', () => {
    const storage = memoryStorage();
    expect(shouldReload(storage, 1_000_000)).toBe(true);
    expect(shouldReload(storage, 1_030_000)).toBe(false);
    expect(shouldReload(storage, 1_061_000)).toBe(true);
  });

  it('does not reload when the browser blocks storage, since it could not tell a loop from a first try', () => {
    const blocked = {
      getItem: () => {
        throw new Error('blocked');
      },
      setItem: () => {},
    };
    expect(shouldReload(blocked, Date.now())).toBe(false);
  });

  it('handles vite:preloadError by reloading instead of throwing', () => {
    const reload = vi.fn();
    const target = new EventTarget();
    const fakeWindow = Object.assign(target, {
      sessionStorage: memoryStorage(),
      location: { reload },
    }) as unknown as Window;
    reloadOnStaleChunk(fakeWindow);

    const first = new Event('vite:preloadError', { cancelable: true });
    fakeWindow.dispatchEvent(first);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(first.defaultPrevented).toBe(true);

    const second = new Event('vite:preloadError', { cancelable: true });
    fakeWindow.dispatchEvent(second);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(second.defaultPrevented).toBe(false);
  });
});
