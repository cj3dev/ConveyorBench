import { createHash, randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { checkRecord, lookupGalleryEntry, pinnedDigests, type GalleryLookup } from './record';
import { parseReplay } from './replay/parse';
import { Sha256Stream } from './replay/sha256';
import { fixturesDir, loadFixtureText } from './replay/test-util';
import { entriesOf, type DemoEntry } from './ui/galleryIndex';

/**
 * Audit IN-01, part 2: the only positive provenance statement is "these bytes are the ones the gallery lists". The digest
 * is taken over the bytes as fetched (before decompression) and compared with the digest pinned in the gallery's index.
 * A server may also send a .gz file with Content-Encoding: gzip, so that the page only ever sees the decompressed text;
 * for that case the index pins the digest of the text too, and the text's digest is compared with that one.
 */
const demo = path.resolve(fixturesDir, '../public/demo');
const index = JSON.parse(readFileSync(path.join(demo, 'index.json'), 'utf8'));
const entries = entriesOf(index);
const nodeHex = (bytes: Uint8Array) => createHash('sha256').update(bytes).digest('hex');
const A = 'a'.repeat(64);
const B = 'b'.repeat(64);
const C = 'c'.repeat(64);
/** An entry with the older record only: the digest of the file's bytes beside the picture. */
const listed = (digest: unknown): DemoEntry => ({ title: '', file: 'x.cbr.jsonl.gz', description: '', thumb: { file: 'thumbs/x.jpg', t: 1, replay_sha256: digest as string, sha256: A } });
/** An entry with the gallery's record: the digest of the file's bytes and of the replay's text. */
const recorded = (file: unknown, content: unknown): DemoEntry => ({ title: '', file: 'x.cbr.jsonl.gz', description: '', record: { sha256: file as string, content_sha256: content as string } });

describe('the streaming SHA-256 used for the bytes as fetched', () => {
  it('equals node:crypto whatever the chunking, around block and padding boundaries', () => {
    for (const n of [0, 1, 55, 56, 63, 64, 65, 119, 120, 127, 128, 129, 1000, 4097]) {
      const data = randomBytes(n);
      for (const size of [1, 7, 63, 64, 65, 1024]) {
        const h = new Sha256Stream();
        for (let i = 0; i < n; i += size) h.update(data.subarray(i, i + size));
        expect(h.hex(), `${n} bytes in chunks of ${size}`).toBe(nodeHex(data));
      }
    }
    expect(new Sha256Stream().hex()).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
  });
  it('is finished by hex(): the digest is stable and no byte can be added afterwards', () => {
    const h = new Sha256Stream().update(new TextEncoder().encode('abc'));
    expect(h.hex()).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    expect(h.hex()).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    expect(() => h.update(new Uint8Array(1))).toThrow(/finished/);
  });
});

describe('comparing fetched bytes with the gallery record', () => {
  it('is a match only for equal, well-formed digests of a listed entry', () => {
    const entry = listed(A);
    expect(checkRecord({ kind: 'entry', entry }, { bytes: A })).toEqual({ state: 'match', entry });
    expect(checkRecord({ kind: 'entry', entry }, { bytes: B })).toEqual({ state: 'mismatch', entry });
    expect(checkRecord({ kind: 'not-gallery' }, { bytes: A, content: A })).toEqual({ state: 'not-gallery' });
    expect(checkRecord({ kind: 'unavailable' }, { bytes: A, content: A })).toEqual({ state: 'unavailable' });
  });
  it('compares like with like: the fetched bytes with the recorded file, the replay text with the recorded text', () => {
    const entry = recorded(A, B);
    const lookup: GalleryLookup = { kind: 'entry', entry };
    // The server sent the .gz file itself: its bytes match, and so does the text.
    expect(checkRecord(lookup, { bytes: A, content: B }).state).toBe('match');
    // The server sent it with Content-Encoding: gzip: the page saw only the text, whose digest is then both values.
    expect(checkRecord(lookup, { bytes: B, content: B }).state).toBe('match');
    // The same replay text in another gzip wrapping: other file bytes, the same text.
    expect(checkRecord(lookup, { bytes: C, content: B }).state).toBe('match');
    // Other text: a mismatch, even if a digest equals the record of the other kind.
    expect(checkRecord(lookup, { bytes: C, content: C }).state).toBe('mismatch');
    expect(checkRecord(lookup, { bytes: B, content: A }).state).toBe('mismatch');
    expect(checkRecord(lookup, { bytes: C, content: A }).state).toBe('mismatch');
    // With only the older record (file bytes), text alone cannot be compared: a mismatch of the bytes, never a match.
    expect(checkRecord({ kind: 'entry', entry: listed(A) }, { bytes: B, content: A }).state).toBe('mismatch');
    expect(checkRecord({ kind: 'entry', entry: listed(A) }, { content: A }).state).toBe('unavailable');
    expect(pinnedDigests(recorded(A, B))).toEqual({ file: A, content: B });
    expect(pinnedDigests(listed(A))).toEqual({ file: A, content: null });
    // A record wins over the older field; a malformed record does not fall back to it.
    expect(pinnedDigests({ ...listed(A), record: { sha256: C, content_sha256: B } })).toEqual({ file: C, content: B });
    expect(pinnedDigests({ ...listed(A), record: { sha256: 'nope', content_sha256: B } })).toEqual({ file: null, content: B });
  });
  it('is never a match when either digest is missing or malformed (a skipped comparison is not a pass)', () => {
    for (const digest of [undefined, null, '', A.slice(1), A.toUpperCase(), `${A} `, 123, {}, [A]]) {
      expect(checkRecord({ kind: 'entry', entry: listed(A) }, { bytes: digest }), JSON.stringify(digest)).toEqual({ state: 'unavailable' });
      expect(checkRecord({ kind: 'entry', entry: recorded(A, A) }, { bytes: digest, content: digest }), JSON.stringify(digest)).toEqual({ state: 'unavailable' });
    }
    for (const digests of [undefined, null, {}]) expect(checkRecord({ kind: 'entry', entry: recorded(A, A) }, digests)).toEqual({ state: 'unavailable' });
    for (const pinned of [undefined, '', 'undefined', A.slice(1), A.toUpperCase(), 'x'.repeat(64)]) {
      for (const entry of [listed(pinned), recorded(pinned, pinned)]) {
        expect(pinnedDigests(entry), String(pinned)).toEqual({ file: null, content: null });
        // Even a "digest" equal to the malformed record is no match.
        expect(checkRecord({ kind: 'entry', entry }, { bytes: pinned, content: pinned }), String(pinned)).toEqual({ state: 'unavailable' });
      }
    }
    const noRecord: DemoEntry = { title: '', file: 'x.cbr.jsonl.gz', description: '' };
    expect(checkRecord({ kind: 'entry', entry: noRecord }, { bytes: A, content: A })).toEqual({ state: 'unavailable' });
    expect(checkRecord({ kind: 'bogus' } as unknown as GalleryLookup, { bytes: A, content: A }).state).not.toBe('match');
  });
  it('matches every committed gallery replay, and no longer after one byte changes', () => {
    expect(entries.length).toBeGreaterThanOrEqual(6);
    for (const entry of entries) {
      const bytes = readFileSync(path.join(demo, entry.file));
      const lookup: GalleryLookup = { kind: 'entry', entry };
      const hex = (b: Uint8Array) => new Sha256Stream().update(b).hex();
      const content = gunzipSync(bytes);
      // As a server sends the file itself, and as one that sends it with Content-Encoding: gzip.
      expect(checkRecord(lookup, { bytes: hex(bytes), content: hex(content) }).state, entry.file).toBe('match');
      expect(checkRecord(lookup, { bytes: hex(content), content: hex(content) }).state, entry.file).toBe('match');
      const editedFile = Uint8Array.from(bytes);
      editedFile[editedFile.length >> 1] = (editedFile[editedFile.length >> 1] as number) ^ 1;
      const editedContent = Uint8Array.from(content);
      editedContent[editedContent.length >> 1] = (editedContent[editedContent.length >> 1] as number) ^ 1;
      expect(checkRecord(lookup, { bytes: hex(editedFile), content: hex(editedContent) }).state, entry.file).toBe('mismatch');
      expect(checkRecord(lookup, { bytes: hex(editedContent), content: hex(editedContent) }).state, entry.file).toBe('mismatch');
    }
  });
});

describe('finding the gallery entry of a link', () => {
  const href = 'http://site.example/viewer/?replay=x';
  const serving = (body: unknown, ok = true) => vi.fn(async () => ({ ok, json: async () => body }) as Response);
  const NAIVE = 'engine-dev-disrupt-004-naive.cbr.jsonl.gz';
  it('reads the list served with the viewer, same-origin, and returns the entry of a listed file', async () => {
    const fetch = serving(index);
    const found = await lookupGalleryEntry(`http://site.example/viewer/demo/${NAIVE}`, { base: '/viewer/', href, fetch });
    expect(found).toEqual({ kind: 'entry', entry: entries.find((e) => e.file === NAIVE) });
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0]![0]).toBe('http://site.example/viewer/demo/index.json');
    expect(fetch.mock.calls[0]![1]).toMatchObject({ mode: 'same-origin' });
  });
  it('a link outside demo/, or a file the list does not name, is not a gallery file (and no list is fetched for the former)', async () => {
    const fetch = serving(index);
    expect(await lookupGalleryEntry('http://site.example/viewer/other/x.cbr.jsonl.gz', { base: '/viewer/', href, fetch })).toEqual({ kind: 'not-gallery' });
    expect(await lookupGalleryEntry('http://site.example/demo/x.cbr.jsonl.gz', { base: '/viewer/', href, fetch })).toEqual({ kind: 'not-gallery' });
    expect(fetch).not.toHaveBeenCalled();
    expect(await lookupGalleryEntry('http://site.example/viewer/demo/unlisted.cbr.jsonl.gz', { base: '/viewer/', href, fetch })).toEqual({ kind: 'not-gallery' });
    expect(await lookupGalleryEntry('http://site.example/viewer/demo/%E0%A4%A.gz', { base: '/viewer/', href, fetch })).toEqual({ kind: 'not-gallery' });
  });
  it('a list that cannot be fetched or read is "unavailable", never an entry', async () => {
    const link = `http://site.example/viewer/demo/${NAIVE}`;
    const options = { base: '/viewer/', href };
    expect(await lookupGalleryEntry(link, { ...options, fetch: serving(index, false) })).toEqual({ kind: 'unavailable' });
    expect(await lookupGalleryEntry(link, { ...options, fetch: serving({ nothing: true }) })).toEqual({ kind: 'unavailable' });
    expect(await lookupGalleryEntry(link, { ...options, fetch: vi.fn(async () => { throw new TypeError('network'); }) })).toEqual({ kind: 'unavailable' });
    expect(await lookupGalleryEntry(link, { ...options, fetch: vi.fn(async () => ({ ok: true, json: async () => { throw new SyntaxError('bad JSON'); } }) as unknown as Response) })).toEqual({ kind: 'unavailable' });
    // A list that never answers: the comparison gives up, it does not hang the page and it does not pass.
    const hanging = vi.fn((_url: unknown, init?: RequestInit) => new Promise<Response>((_resolve, reject) => init!.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))));
    expect(await lookupGalleryEntry(link, { ...options, fetch: hanging as unknown as typeof fetch, timeoutMs: 20 })).toEqual({ kind: 'unavailable' });
  });
});

class FakeWorker {
  static instances: FakeWorker[] = [];
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onerror: unknown = null;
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

describe('store: a linked replay is published together with its record check', () => {
  const replay = parseReplay(loadFixtureText('synth-small-001.cbr.jsonl'));
  const LISTED = 'listed.cbr.jsonl.gz';
  const served = { replays: [{ title: 'Listed', file: LISTED, description: '', controller: 'scripted-synthetic', thumb: { file: 'thumbs/listed.jpg', t: 1, replay_sha256: A, sha256: B } }] };
  const done = (digest?: string, contentDigest?: string) => ({ type: 'done', replay, bytes: 1, digest, contentDigest, chain: { ok: true, verdict: 'verified', fingerprint: 'c'.repeat(64) }, keyframes: { ok: true, checked: 60, warnings: [] } });
  let release: (response: unknown) => void;
  beforeEach(() => {
    vi.resetModules();
    FakeWorker.instances = [];
    vi.stubGlobal('Worker', FakeWorker);
    vi.stubGlobal('location', { href: 'http://site.example/' });
    vi.stubGlobal('fetch', vi.fn(() => new Promise((resolve) => { release = resolve; })));
  });
  afterEach(() => vi.unstubAllGlobals());
  const store = async () => (await import('./store')).useViewer;
  const answer = (body: unknown, ok = true) => release({ ok, json: async () => body });
  const settled = (useViewer: Awaited<ReturnType<typeof store>>) => vi.waitFor(() => expect(useViewer.getState().phase).not.toBe('loading'));

  it('a gallery replay whose fetched bytes have the recorded digest is ready as a match', async () => {
    const useViewer = await store();
    useViewer.getState().load(`/demo/${LISTED}`);
    answer(served);
    FakeWorker.instances[0]!.onmessage!({ data: done(A) });
    await settled(useViewer);
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', record: { state: 'match', entry: { file: LISTED } } });
  });
  it('the replay is not shown before the record is known, and is shown with the final answer', async () => {
    const useViewer = await store();
    useViewer.getState().load(`/demo/${LISTED}`);
    FakeWorker.instances[0]!.onmessage!({ data: done(A) });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(useViewer.getState()).toMatchObject({ phase: 'loading', replay: null, record: { state: 'pending' } });
    answer(served);
    await settled(useViewer);
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', record: { state: 'match' } });
    expect(FakeWorker.instances[0]!.terminated).toBe(true);
  });
  it('a gallery replay that the server sent content-encoded matches by the digest of its text', async () => {
    const useViewer = await store();
    useViewer.getState().load(`/demo/${LISTED}`);
    answer({ replays: [{ ...served.replays[0], record: { sha256: A, content_sha256: C } }] });
    FakeWorker.instances[0]!.onmessage!({ data: done(C, C) }); // the page never saw the .gz bytes
    await settled(useViewer);
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', record: { state: 'match' } });
  });
  it('other bytes under a listed name are shown with a mismatch, never as a match', async () => {
    const useViewer = await store();
    useViewer.getState().load(`/demo/${LISTED}`);
    answer(served);
    FakeWorker.instances[0]!.onmessage!({ data: done(B) });
    await settled(useViewer);
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', record: { state: 'mismatch', entry: { file: LISTED } } });
  });
  it('no digest from the worker, an unreadable list, an unlisted file or a link outside the gallery: never a match', async () => {
    for (const [link, body, ok, digest, state] of [
      [`/demo/${LISTED}`, served, true, undefined, 'unavailable'],
      [`/demo/${LISTED}`, served, false, A, 'unavailable'],
      [`/demo/${LISTED}`, { replays: 'no' }, true, A, 'unavailable'],
      ['/demo/unlisted.cbr.jsonl.gz', served, true, A, 'not-gallery'],
      ['/elsewhere/listed.cbr.jsonl.gz', served, true, A, 'not-gallery'],
    ] as const) {
      vi.resetModules();
      FakeWorker.instances = [];
      const useViewer = await store();
      useViewer.getState().load(link);
      if (link.startsWith('/demo/')) answer(body, ok);
      FakeWorker.instances[0]!.onmessage!({ data: done(digest) });
      await settled(useViewer);
      expect(useViewer.getState(), `${link} ${state}`).toMatchObject({ phase: 'ready', record: { state } });
    }
  });
  it('a record that arrives after another replay was opened does not publish the earlier one', async () => {
    const useViewer = await store();
    useViewer.getState().load(`/demo/${LISTED}`);
    FakeWorker.instances[0]!.onmessage!({ data: done(A) });
    const lateAnswer = answer;
    useViewer.getState().loadFile(new File(['x'], 'mine.cbr.jsonl'));
    lateAnswer(served);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(useViewer.getState()).toMatchObject({ phase: 'loading', localFile: 'mine.cbr.jsonl', replay: null, record: { state: 'pending' } });
    FakeWorker.instances[1]!.onmessage!({ data: done(A) });
    // A local file is never compared with a record, whatever its digest.
    expect(useViewer.getState()).toMatchObject({ phase: 'ready', localFile: 'mine.cbr.jsonl', record: { state: 'local' } });
  });
  it('a refusal has no record: nothing was compared', async () => {
    const useViewer = await store();
    useViewer.getState().load(`/demo/${LISTED}`);
    answer(served);
    FakeWorker.instances[0]!.onmessage!({ data: { type: 'error', message: 'line 1: not valid JSON', verification: { verdict: 'not run' } } });
    expect(useViewer.getState()).toMatchObject({ phase: 'error', record: { state: 'pending' }, replay: null });
  });
});
