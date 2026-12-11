import { afterEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync, gzipSync } from 'node:zlib';
import { LIMITS } from './limits';
import { fixturesDir } from './test-util';
import { IntegrityBadge } from '../ui/TopBar';
import { useViewer } from '../store';
// @ts-expect-error plain ES module without types (tests are not type-checked)
import { tamperedCopy } from '../../e2e/shell-gaps.mjs';

// Server rendering uses a snapshot hook so the assertions observe the current store, not Zustand's initial SSR snapshot.
vi.mock('../store', async (original) => {
  const actual = await original<typeof import('../store')>();
  return { ...actual, useViewer: Object.assign((select: any) => select(actual.useViewer.getState()), actual.useViewer) };
});

// The real worker code (parse, hash chain, keyframes) runs here in node: it talks to its owner through `self`.
const posted: any[] = [];
const fakeSelf: any = { postMessage: (message: unknown) => posted.push(message), onmessage: null };
vi.stubGlobal('self', fakeSelf);
await import('./worker');

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
  delete (globalThis as any).Worker;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const ABORTED = 'engine-aborted-S-dev-nominal-001-crash-at-tick-1.cbr.jsonl.gz';
const aborted = readFileSync(path.join(fixturesDir, ABORTED)); // gzip; a genuine engine abort after one tick
const synth = readFileSync(path.join(fixturesDir, 'synth-small-001.cbr.jsonl')); // plain text, no compression

/** The worker's final message for a request. */
async function answer(request: unknown): Promise<any> {
  posted.length = 0;
  fakeSelf.onmessage({ data: request });
  await vi.waitFor(() => expect(posted.some((m) => m.type === 'done' || m.type === 'error')).toBe(true), { timeout: 60000 });
  return posted.find((m) => m.type === 'done' || m.type === 'error');
}
const viaFile = (bytes: Uint8Array, name = 'replay.cbr.jsonl.gz') => answer({ type: 'file', file: new File([bytes as BlobPart], name) });
const viaLink = (bytes: Uint8Array, headers: Record<string, string> = {}) => {
  globalThis.fetch = (async () => new Response(bytes as BodyInit, { headers })) as typeof fetch;
  return answer({ type: 'load', url: 'http://site.example/replay.cbr.jsonl.gz' });
};
/** What the page learns from a message, whichever way the bytes arrived. */
const outcome = (m: any) =>
  m.type === 'error'
    ? { type: 'error', message: m.message, verification: m.verification }
    : { type: 'done', fingerprint: m.chain.fingerprint, checked: m.keyframes.checked, ticks: m.replay.ticks.length, bytes: m.bytes };

class FakeWorker {
  static latest: FakeWorker;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onerror: unknown = null;
  constructor() {
    FakeWorker.latest = this;
  }
  postMessage() {}
  terminate() {}
}
/** What the top-bar badge shows after the page's store receives this message from its worker. */
function badgeAfter(message: unknown, file: File): string {
  vi.stubGlobal('Worker', FakeWorker);
  useViewer.getState().loadFile(file);
  FakeWorker.latest.onmessage?.({ data: message });
  return renderToStaticMarkup(createElement(IntegrityBadge)).replace(/<[^>]+>/g, '');
}

describe('the worker opens a local file through the same pipeline as a link', () => {
  it('verifies a valid gzip replay (an engine abort after one tick)', async () => {
    const message = await viaFile(aborted, ABORTED);
    expect(message).toMatchObject({ type: 'done', bytes: aborted.length });
    expect(message.chain).toMatchObject({ ok: true, verdict: 'verified' });
    expect(message.keyframes).toMatchObject({ ok: true, checked: 1 });
    expect(message.replay.footer.status).toBe('CONTROLLER_CRASH');
    const phases = posted.filter((m) => m.type === 'progress').map((m) => m.phase);
    expect(phases.slice(0, 3)).toEqual(['read', 'parse', 'chain']);
  });

  it('states the SHA-256 of the bytes exactly as they were read: the compressed bytes of a gzip replay, the same by file and by link', async () => {
    const hex = (bytes: Uint8Array) => createHash('sha256').update(bytes).digest('hex');
    const byFile = await viaFile(aborted, ABORTED);
    const byLink = await viaLink(aborted);
    expect(byFile.digest).toBe(hex(aborted));
    expect(byLink.digest).toBe(hex(aborted));
    expect(byFile.digest).not.toBe(hex(gunzipSync(aborted))); // not the digest of what the bytes decompress to
    // The digest of the replay's text is stated beside it: the bytes after decompression, the same bytes for a plain file.
    expect(byFile.contentDigest).toBe(hex(gunzipSync(aborted)));
    expect(byLink.contentDigest).toBe(hex(gunzipSync(aborted)));
    const plain = await viaFile(synth, 'synth-small-001.cbr.jsonl');
    expect([plain.digest, plain.contentDigest]).toEqual([hex(synth), hex(synth)]);
    // A server that sends the .gz with Content-Encoding: gzip: the page receives the text, and both digests are the text's.
    const decoded = await viaLink(gunzipSync(aborted));
    expect([decoded.digest, decoded.contentDigest]).toEqual([hex(gunzipSync(aborted)), hex(gunzipSync(aborted))]);
    expect((await viaFile(synth, 'synth-small-001.cbr.jsonl')).digest).toBe(hex(synth));
    // The same records in another gzip container are other bytes: the digest is of the file, not of its content.
    const repacked = new Uint8Array(gzipSync(gunzipSync(aborted), { level: 1 }));
    expect(hex(repacked)).not.toBe(hex(aborted));
    const viaRepacked = await viaFile(repacked);
    expect([viaRepacked.digest, viaRepacked.contentDigest]).toEqual([hex(repacked), hex(gunzipSync(aborted))]);
    // Pasted text has no file bytes, and a refusal states no digest.
    const pasted = await answer({ type: 'parse', text: synth.toString('utf8') });
    expect('digest' in pasted || 'contentDigest' in pasted).toBe(false);
    expect('digest' in (await viaFile(tamperedCopy(aborted)))).toBe(false);
  });

  it('takes any Blob, not only a File', async () => {
    const message = await answer({ type: 'file', file: new Blob([aborted as BlobPart]) });
    expect(message).toMatchObject({ type: 'done', bytes: aborted.length });
    expect(posted.find((m) => m.phase === 'read')).toMatchObject({ detail: `blob (${aborted.length} bytes)` });
  });

  it('opens a plain .jsonl replay without compression', async () => {
    const message = await viaFile(synth, 'synth-small-001.cbr.jsonl');
    expect(message).toMatchObject({ type: 'done', bytes: synth.length });
    expect(message.chain).toMatchObject({ ok: true, verdict: 'verified' });
    expect(message.keyframes.ok).toBe(true);
    expect(message.replay.ticks).toHaveLength(JSON.parse(synth.toString('utf8').trim().split('\n').at(-1)!).ticks);
  });

  it('refuses a copy with one byte changed inside a record, with the outcome the same bytes get through a link', async () => {
    const original = gunzipSync(aborted);
    const edited = gunzipSync(tamperedCopy(aborted));
    expect(edited.length).toBe(original.length);
    expect([...edited].filter((byte, i) => byte !== original[i])).toHaveLength(1);

    const file = new File([tamperedCopy(aborted)], 'tampered.cbr.jsonl.gz');
    const byFile = await answer({ type: 'file', file });
    const byLink = await viaLink(tamperedCopy(aborted));
    expect(byFile).toMatchObject({ type: 'error', verification: { verdict: 'failed', check: 'hash chain', tick: 0 } });
    expect(byFile.message).toMatch(/integrity: FAILED at tick 0 \(hash chain\)/);
    expect(outcome(byFile)).toEqual(outcome(byLink));
    // The page shows what the worker says: the badge of a refused file.
    expect(badgeAfter(byFile, file)).toBe('integrity: FAILED at tick 0 (hash chain)');
  });

  it('refuses an oversized file by the size limit before reading any of it, as a link declaring that size is', async () => {
    const big = new File([new Uint8Array(LIMITS.compressed + 1)], 'big.cbr.jsonl.gz');
    const read = vi.spyOn(big, 'stream');
    const byFile = await answer({ type: 'file', file: big });
    expect(byFile).toMatchObject({ type: 'error', message: 'compressed byte limit exceeded', verification: { verdict: 'not run' } });
    expect(read).not.toHaveBeenCalled();
    const byLink = await viaLink(aborted, { 'content-length': String(LIMITS.compressed + 1) });
    expect(outcome(byFile)).toEqual(outcome(byLink));
  });

  it('does not refuse by size a file of exactly the limit (it is read, and refused for what it holds)', async () => {
    const message = await viaFile(new Uint8Array(LIMITS.compressed), 'at-the-limit.cbr.jsonl.gz');
    expect(message).toMatchObject({ type: 'error', verification: { verdict: 'not run' } });
    expect(message.message).toMatch(/line byte limit/);
  });

  it('puts the 60 s deadline on a file that never finishes streaming', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const stalled = new File([], 'stalled.cbr.jsonl.gz');
    vi.spyOn(stalled, 'stream').mockReturnValue(new ReadableStream<Uint8Array>({ pull: () => new Promise<void>(() => {}) }));
    posted.length = 0;
    fakeSelf.onmessage({ data: { type: 'file', file: stalled } });
    await vi.advanceTimersByTimeAsync(LIMITS.deadlineMs);
    await vi.waitFor(() => expect(posted.some((m) => m.type === 'error')).toBe(true));
    expect(posted.at(-1)).toMatchObject({ type: 'error', message: '60 s replay load deadline exceeded', verification: { verdict: 'not run' } });
  });
});

const cutAtFooter = Buffer.from(synth.toString('utf8').trimEnd().split('\n').slice(0, -1).join('\n'));
const finalTick = JSON.parse(synth.toString('utf8').trim().split('\n').at(-1)!).ticks;
describe('a file and a link are judged identically (one shared pipeline, so one set of limits and verdicts)', () => {
  const cases: [string, Uint8Array, Record<string, unknown>][] = [
    ['a valid gzip replay', aborted, { type: 'done', ticks: 1, checked: 1 }],
    ['a valid plain replay', synth, { type: 'done', ticks: finalTick }],
    ['a replay with one byte changed inside a record', tamperedCopy(aborted), { type: 'error', verification: { verdict: 'failed', check: 'hash chain', tick: 0 } }],
    ['a replay cut off before its footer', cutAtFooter, { type: 'error', verification: { verdict: 'incomplete' } }],
    ['a gzip file cut short', aborted.subarray(0, aborted.length - 12), { type: 'error', verification: { verdict: 'not run' } }],
    ['an empty file', new Uint8Array(0), { type: 'error', message: expect.stringMatching(/no header/), verification: { verdict: 'not run' } }],
    ['a file that is not a replay', Buffer.from('this is not a replay\n'), { type: 'error', verification: { verdict: 'not run' } }],
    ['a gzip file with a line over the line limit', gzipSync('x'.repeat(LIMITS.line + 1)), { type: 'error', message: expect.stringMatching(/line byte limit/), verification: { verdict: 'not run' } }],
  ];
  it.each(cases)('%s', async (_name, bytes, expected) => {
    const byFile = outcome(await viaFile(bytes));
    const byLink = outcome(await viaLink(bytes));
    expect(byFile).toMatchObject(expected);
    expect(byFile).toEqual(byLink);
  });
});
