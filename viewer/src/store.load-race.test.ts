import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

class FakeWorker {
  static instances: FakeWorker[] = [];
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: ErrorEvent) => void) | null = null;
  terminated = false;
  posted: unknown[] = [];
  constructor() {
    FakeWorker.instances.push(this);
  }
  postMessage(message: unknown) {
    this.posted.push(message);
  }
  terminate() {
    this.terminated = true;
  }
}

describe('store: a refused replay URL cancels the load in flight', () => {
  beforeEach(() => {
    FakeWorker.instances = [];
    vi.stubGlobal('Worker', FakeWorker);
    vi.stubGlobal('location', { href: 'http://site.example/viewer/' });
  });
  afterEach(() => vi.unstubAllGlobals());

  it('terminates the earlier worker and keeps the refusal authoritative', async () => {
    const { useViewer } = await import('./store');
    useViewer.getState().loadText('{"type":"header"}\n', 'local-file');
    expect(FakeWorker.instances).toHaveLength(1);
    const first = FakeWorker.instances[0]!;
    useViewer.getState().load('https://elsewhere.example/a.cbr.jsonl.gz');
    expect(first.terminated).toBe(true);
    expect(first.onmessage).toBeNull();
    expect(useViewer.getState().phase).toBe('error');
    expect(useViewer.getState().error).toMatch(/served from this site/);
    expect(FakeWorker.instances).toHaveLength(1);
  });
});
