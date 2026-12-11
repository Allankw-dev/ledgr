// Runs the real public/sw.js against stand-ins for the browser's caches and network.
import { describe, expect, it } from 'vitest';
import source from '../../public/sw.js?raw';

const ORIGIN = 'https://ledgr.example';

type Req = { url: string; method: string; mode: string };
type Res = { ok: boolean; status: number; type: string; headers: Headers; body: string; clone(): Res };

function response(body: string, { status = 200, contentType = 'text/javascript' } = {}): Res {
  const res: Res = {
    ok: status >= 200 && status < 300,
    status,
    type: 'basic',
    headers: new Headers({ 'content-type': contentType }),
    body,
    clone: () => res,
  };
  return res;
}

const keyOf = (r: string | Req) => (typeof r === 'string' ? new URL(r, ORIGIN).href : r.url);

class FakeCache {
  entries = new Map<string, Res>();
  async put(req: string | Req, res: Res) {
    const k = keyOf(req);
    this.entries.delete(k);
    this.entries.set(k, res);
  }
  async match(req: string | Req) {
    return this.entries.get(keyOf(req));
  }
  async keys() {
    return [...this.entries.keys()];
  }
  async delete(req: string | Req) {
    return this.entries.delete(keyOf(req));
  }
}

function load(network: (req: Req) => Promise<Res>, existing: string[] = []) {
  const stores = new Map<string, FakeCache>(existing.map((name) => [name, new FakeCache()]));
  const caches = {
    async open(name: string) {
      if (!stores.has(name)) stores.set(name, new FakeCache());
      return stores.get(name)!;
    },
    async keys() {
      return [...stores.keys()];
    },
    async delete(name: string) {
      return stores.delete(name);
    },
    async match(req: string | Req) {
      for (const store of stores.values()) {
        const hit = await store.match(req);
        if (hit) return hit;
      }
      return undefined;
    },
  };
  const listeners: Record<string, (event: unknown) => void> = {};
  const self = {
    addEventListener: (type: string, fn: (event: unknown) => void) => (listeners[type] = fn),
    skipWaiting() {},
    clients: { claim() {} },
    location: new URL(ORIGIN),
  };
  new Function('self', 'caches', 'fetch', source)(self, caches, network);

  async function request(path: string, mode = 'no-cors') {
    const waits: Promise<unknown>[] = [];
    let answer: Promise<Res> | undefined;
    listeners.fetch({
      request: { url: new URL(path, ORIGIN).href, method: 'GET', mode },
      respondWith: (p: Promise<Res>) => (answer = p),
      waitUntil: (p: Promise<unknown>) => waits.push(p),
    });
    const res = answer ? await answer : undefined;
    await Promise.all(waits);
    return { res, intercepted: answer !== undefined };
  }

  async function activate() {
    const waits: Promise<unknown>[] = [];
    listeners.activate({ waitUntil: (p: Promise<unknown>) => waits.push(p) });
    await Promise.all(waits);
  }

  const shell = () => stores.get('ledgr-shell-v2') ?? new FakeCache();
  return { request, activate, shell, stores };
}

describe('service worker', () => {
  it('stores the app shell once under "/", never under an address holding a one-time token', async () => {
    const sw = load(async () => response('<html>app</html>', { contentType: 'text/html' }));
    await sw.request('/reset-password?token=SECRET123', 'navigate');
    const keys = await sw.shell().keys();
    expect(keys).toEqual([`${ORIGIN}/`]);
    expect(keys.join()).not.toContain('SECRET123');
  });

  it('serves the stored shell for any page when offline', async () => {
    let online = true;
    const sw = load(async () => {
      if (!online) throw new TypeError('offline');
      return response('<html>app</html>', { contentType: 'text/html' });
    });
    await sw.request('/parent', 'navigate');
    online = false;
    const { res } = await sw.request('/parent/invoices', 'navigate');
    expect(res?.body).toBe('<html>app</html>');
  });

  it('keeps scripts, but not errors or an HTML page answering for a script a deploy removed', async () => {
    const sw = load(async (req) => {
      if (req.url.endsWith('/assets/gone.js')) return response('<html>app</html>', { contentType: 'text/html' });
      if (req.url.endsWith('/assets/missing.js')) return response('Not found', { status: 404, contentType: 'text/plain' });
      return response('console.log(1)');
    });
    await sw.request('/assets/gone.js');
    await sw.request('/assets/missing.js');
    await sw.request('/assets/page-abc.js');
    expect(await sw.shell().keys()).toEqual([`${ORIGIN}/assets/page-abc.js`]);
  });

  it('keeps at most 120 files, dropping the oldest first', async () => {
    const sw = load(async () => response('x'));
    for (let i = 0; i < 125; i++) await sw.request(`/assets/file-${i}.js`);
    const keys = await sw.shell().keys();
    expect(keys).toHaveLength(120);
    expect(keys[0]).toBe(`${ORIGIN}/assets/file-5.js`);
    expect(keys.at(-1)).toBe(`${ORIGIN}/assets/file-124.js`);
  });

  it('never touches the API', async () => {
    const sw = load(async () => response('{}', { contentType: 'application/json' }));
    const { intercepted } = await sw.request('/api/parent/students');
    expect(intercepted).toBe(false);
  });

  it('deletes the old cache, with whatever addresses it kept, when it takes over', async () => {
    const sw = load(async () => response('x'), ['ledgr-shell-v1', 'ledgr-shell-v2']);
    await sw.activate();
    expect([...sw.stores.keys()]).toEqual(['ledgr-shell-v2']);
  });
});
