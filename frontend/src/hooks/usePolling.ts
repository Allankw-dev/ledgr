import { useCallback, useEffect, useRef } from 'react';

export interface PollingOptions {
  /**
   * Back off while nothing changes: when the callback resolves to exactly `false` ("nothing new"), the next wait
   * grows by half, up to this many milliseconds. Anything else (including undefined) resets it to `intervalMs`.
   * Leave it out to poll at a fixed pace.
   */
  maxIntervalMs?: number;
}

/**
 * Calls `callback` every `intervalMs` while `enabled` is true.
 *
 * Compared with a bare setInterval this is much kinder to the server:
 *  - it waits for the previous request to finish before scheduling the next,
 *    so a slow/overloaded API never gets a growing pile of overlapping polls;
 *  - it skips the request while the browser tab is hidden (nobody is looking),
 *    and refreshes immediately when the tab becomes visible again;
 *  - with `maxIntervalMs`, a quiet thread is asked less and less often, and
 *    `wake()` (or any change) brings it straight back to full speed;
 *  - errors are swallowed — a missed poll isn't worth surfacing to the user.
 *
 * Returns `wake`: call it after the user does something that makes a reply likely (sending a message).
 */
export function usePolling(
  callback: () => Promise<unknown> | void,
  intervalMs: number,
  enabled = true,
  options: PollingOptions = {}
): () => void {
  const callbackRef = useRef(callback);
  useEffect(() => {
    callbackRef.current = callback;
  });
  const wakeRef = useRef<() => void>(() => {});
  const maxIntervalMs = options.maxIntervalMs;

  useEffect(() => {
    if (!enabled) return;

    let stopped = false;
    let inFlight = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let delay = intervalMs;

    async function run() {
      if (stopped || inFlight || document.hidden) return;
      inFlight = true;
      try {
        const result = await callbackRef.current();
        delay = maxIntervalMs && result === false ? Math.min(Math.round(delay * 1.5), maxIntervalMs) : intervalMs;
      } catch {
        /* ignore — next tick will try again */
      } finally {
        inFlight = false;
      }
    }

    function schedule() {
      if (timer) clearTimeout(timer);
      timer = setTimeout(async () => {
        await run();
        if (!stopped) schedule();
      }, delay);
    }

    function handleVisibility() {
      if (!document.hidden) {
        delay = intervalMs;
        void run();
      }
    }

    wakeRef.current = () => {
      delay = intervalMs;
      if (!stopped) schedule();
    };

    schedule();
    document.addEventListener('visibilitychange', handleVisibility);

    return () => {
      stopped = true;
      wakeRef.current = () => {};
      if (timer) clearTimeout(timer);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [intervalMs, enabled, maxIntervalMs]);

  return useCallback(() => wakeRef.current(), []);
}
