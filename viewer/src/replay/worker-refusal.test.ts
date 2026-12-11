import { describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { canonicalHash, chainHash, footerSeal } from './canon';
import { loadFixtureText } from './test-util';
import { IntegrityBadge } from '../ui/TopBar';
import { useViewer } from '../store';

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

async function workerSays(text: string): Promise<any> {
  posted.length = 0;
  fakeSelf.onmessage({ data: { type: 'parse', text } });
  await vi.waitFor(() => expect(posted.some((m) => m.type === 'error' || m.type === 'done')).toBe(true), { timeout: 60000 });
  return posted.find((m) => m.type === 'error' || m.type === 'done');
}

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
function badgeAfter(message: unknown): string {
  vi.stubGlobal('Worker', FakeWorker);
  useViewer.getState().loadText('ignored by the fake worker', 'test');
  FakeWorker.latest.onmessage?.({ data: message });
  return renderToStaticMarkup(createElement(IntegrityBadge)).replace(/<[^>]+>/g, '');
}
const text = loadFixtureText('synth-small-001.cbr.jsonl');
const records = () => text.trim().split('\n').map((line) => JSON.parse(line));
const encode = (rs: unknown[]) => rs.map((r) => JSON.stringify(r)).join('\n');
/** Recompute every hash after the header so that only the intended tampering is wrong. */
async function rechained(rs: any[]): Promise<string> {
  let h = await canonicalHash(rs[0]);
  for (const r of rs.slice(1)) {
    if (r.type === 'footer') {
      r.fingerprint = h;
      r.seal = await footerSeal(r);
      continue;
    }
    delete r.h;
    r.h = await chainHash(h, r);
    h = r.h;
  }
  return encode(rs);
}

describe('the worker states what verification concluded; the badge shows only that', () => {
  it('a header whose format text imitates a failure is a parse refusal, not an integrity failure', async () => {
    const hostile = '{"type":"header","format":"integrity: FAILED at tick 700 (hash chain): bogus"}';
    const message = await workerSays(hostile);
    expect(message).toMatchObject({ type: 'error', verification: { verdict: 'not run' } });
    expect(badgeAfter(message)).toBe('integrity: not checked — replay refused');
    // The file's own words are still shown, as data, in the refusal message.
    expect(useViewer.getState().error).toContain('unsupported replay format integrity: FAILED at tick 700');
  });

  it('a tampered tick is a hash-chain failure at that tick', async () => {
    const lines = text.split('\n');
    const i = lines.findIndex((line) => line.startsWith('{"type":"tick","t":700,'));
    lines[i] = lines[i]!.replace('"rf":[]', '"rf":[424242]');
    const message = await workerSays(lines.join('\n'));
    expect(message).toMatchObject({ type: 'error', verification: { verdict: 'failed', check: 'hash chain', tick: 700 } });
    expect(badgeAfter(message)).toBe('integrity: FAILED at tick 700 (hash chain)');
  });

  it('a keyframe that disagrees with the reconstruction is a keyframe failure at its tick', async () => {
    const rs = records();
    const keyframe = rs.find((r) => r.type === 'keyframe' && r.t === 59);
    keyframe.state.counters.arrived += 1;
    keyframe.state_hash = await canonicalHash(keyframe.state);
    const message = await workerSays(await rechained(rs));
    expect(message).toMatchObject({ type: 'error', verification: { verdict: 'failed', check: 'keyframe', tick: 59 } });
    expect(badgeAfter(message)).toBe('integrity: FAILED at tick 59 (keyframe)');
  });

  it('a replay without its footer is incomplete', async () => {
    const message = await workerSays(encode(records().slice(0, -1)));
    expect(message).toMatchObject({ type: 'error', verification: { verdict: 'incomplete' } });
    expect(badgeAfter(message)).toBe('integrity: incomplete — replay refused');
  });

  it('a replay that passes its checks but cannot be indexed is shown as self-consistent, not as unchecked', async () => {
    const message = await workerSays(text);
    expect(message.type).toBe('done');
    message.replay.ticks[0].act.ok = [[0, { op: 'set_table', node: 'DV1' }]]; // hash-consistent, but the index rejects it
    expect(badgeAfter(message)).toBe('integrity: self-consistent — replay refused');
    expect(useViewer.getState().phase).toBe('error');
  });
});
