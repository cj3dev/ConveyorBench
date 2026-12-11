import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { parseReplay } from './replay/parse';
import { loadFixtureText } from './replay/test-util';

class FakeWorker {
  static instances: FakeWorker[] = [];
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onerror: ((ev: { message?: string }) => void) | null = null;
  terminated = false;
  posted: any[] = [];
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

const replay = parseReplay(loadFixtureText('synth-small-001.cbr.jsonl'));
/** What the worker posts when a replay verified. */
const done = () => ({ type: 'done', replay, bytes: 1, chain: { ok: true, verdict: 'verified', fingerprint: 'a'.repeat(64) }, keyframes: { ok: true, checked: 60, warnings: [] } });
const file = (name: string) => new File(['not read: the worker is a fake'], name);

// Each test gets a fresh store module, so the module-level worker bookkeeping starts empty.
beforeEach(() => {
  vi.resetModules();
  FakeWorker.instances = [];
  vi.stubGlobal('Worker', FakeWorker);
  vi.stubGlobal('location', { href: 'http://site.example/viewer/' });
  // A link's replay is published once the gallery's list has answered; here the list has no entries.
  vi.stubGlobal('fetch', async () => ({ ok: true, json: async () => ({ replays: [] }) }));
});
afterEach(() => vi.unstubAllGlobals());
const store = async () => (await import('./store')).useViewer;

describe('store: opening a local file', () => {
  it('starts a worker on the file itself and names the file instead of a link', async () => {
    const useViewer = await store();
    const opened = file('run.cbr.jsonl.gz');
    useViewer.getState().loadFile(opened);
    expect(FakeWorker.instances).toHaveLength(1);
    const [request] = FakeWorker.instances[0]!.posted;
    expect(request.type).toBe('file');
    expect(request.file).toBe(opened);
    expect(useViewer.getState()).toMatchObject({ phase: 'loading', localFile: 'run.cbr.jsonl.gz', replayUrl: null, error: null, refusal: null, replay: null });
  });

  it('shows the replay once the worker has verified it, still named as a local file', async () => {
    const useViewer = await store();
    useViewer.getState().loadFile(file('run.cbr.jsonl.gz'));
    FakeWorker.instances[0]!.onmessage!({ data: done() });
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', localFile: 'run.cbr.jsonl.gz', replayUrl: null, tick: 0, summaryOpen: true, record: { state: 'local' } });
    expect(useViewer.getState().replay).toBe(replay);
    expect(FakeWorker.instances[0]!.terminated).toBe(true);
  });

  it('refuses a file with the verification outcome the worker states, as it would a link', async () => {
    const useViewer = await store();
    useViewer.getState().loadFile(file('tampered.cbr.jsonl.gz'));
    const outcome = { verdict: 'failed', check: 'hash chain', tick: 0 };
    FakeWorker.instances[0]!.onmessage!({ data: { type: 'error', message: 'integrity: FAILED at tick 0 (hash chain): keyframe t=0: h does not recompute', verification: outcome } });
    expect(useViewer.getState()).toMatchObject({ phase: 'error', refusal: outcome, localFile: 'tampered.cbr.jsonl.gz', replay: null });
    expect(useViewer.getState().error).toBe('Replay refused: integrity: FAILED at tick 0 (hash chain): keyframe t=0: h does not recompute');
    expect(FakeWorker.instances[0]!.terminated).toBe(true);
  });

  it('cancels a file that is still loading when another file is opened: terminated, and its late answer is ignored', async () => {
    const useViewer = await store();
    useViewer.getState().loadFile(file('first.cbr.jsonl.gz'));
    const first = FakeWorker.instances[0]!;
    const late = first.onmessage!; // an answer that was already on its way
    useViewer.getState().loadFile(file('second.cbr.jsonl.gz'));
    expect(first.terminated).toBe(true);
    expect(first.onmessage).toBeNull();
    expect(FakeWorker.instances).toHaveLength(2);
    late({ data: done() });
    expect(useViewer.getState()).toMatchObject({ phase: 'loading', localFile: 'second.cbr.jsonl.gz', replay: null });
    FakeWorker.instances[1]!.onmessage!({ data: done() });
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', localFile: 'second.cbr.jsonl.gz' });
  });

  it('cancels the file in flight when a link is opened after it, and the link takes the name back', async () => {
    const useViewer = await store();
    useViewer.getState().loadFile(file('first.cbr.jsonl.gz'));
    const first = FakeWorker.instances[0]!;
    const late = first.onmessage!;
    useViewer.getState().load('/demo/a.cbr.jsonl.gz');
    expect(first.terminated).toBe(true);
    expect(first.onmessage).toBeNull();
    expect(FakeWorker.instances[1]!.posted).toEqual([{ type: 'load', url: 'http://site.example/demo/a.cbr.jsonl.gz' }]);
    late({ data: done() });
    expect(useViewer.getState()).toMatchObject({ phase: 'loading', localFile: null, replayUrl: '/demo/a.cbr.jsonl.gz', replay: null });
  });

  it('cancels the link in flight when a file is opened after it', async () => {
    const useViewer = await store();
    useViewer.getState().load('/demo/a.cbr.jsonl.gz');
    const first = FakeWorker.instances[0]!;
    const late = first.onmessage!;
    useViewer.getState().loadFile(file('second.cbr.jsonl.gz'));
    expect(first.terminated).toBe(true);
    expect(first.onmessage).toBeNull();
    late({ data: done() });
    expect(useViewer.getState()).toMatchObject({ phase: 'loading', localFile: 'second.cbr.jsonl.gz', replayUrl: null, replay: null });
  });

  it('starts a new file from the beginning: no position, selection or replay of the previous one carries over', async () => {
    const useViewer = await store();
    const { playhead } = await import('./store');
    useViewer.getState().load('/demo/a.cbr.jsonl.gz');
    FakeWorker.instances[0]!.onmessage!({ data: done() });
    await vi.waitFor(() => expect(useViewer.getState().phase).toBe('ready'));
    expect(useViewer.getState().record).toEqual({ state: 'not-gallery' });
    useViewer.getState().seek(300);
    useViewer.getState().select({ kind: 'seg', id: 'SMain0' });
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', tick: 300 });
    useViewer.getState().loadFile(file('other.cbr.jsonl.gz'));
    expect(useViewer.getState()).toMatchObject({ phase: 'loading', tick: 0, horizon: 0, selection: null, replay: null, index: null, frames: null, playing: false });
    FakeWorker.instances[1]!.onmessage!({ data: done() });
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', tick: 0, localFile: 'other.cbr.jsonl.gz' });
    expect(playhead.tau).toBe(0);
  });

  it('refuses what cannot be opened as one replay, cancelling the load in flight so that the refusal stays authoritative', async () => {
    const useViewer = await store();
    useViewer.getState().loadFile(file('first.cbr.jsonl.gz'));
    const first = FakeWorker.instances[0]!;
    const late = first.onmessage!;
    useViewer.getState().refuseFile('2 files', 'drop one replay file at a time (2 files dropped)');
    expect(first.terminated).toBe(true);
    late({ data: done() });
    expect(useViewer.getState()).toMatchObject({ phase: 'error', localFile: '2 files', replay: null, refusal: { verdict: 'not run' } });
    expect(useViewer.getState().error).toBe('Replay refused: drop one replay file at a time (2 files dropped)');
    expect(FakeWorker.instances).toHaveLength(1);
  });
});
