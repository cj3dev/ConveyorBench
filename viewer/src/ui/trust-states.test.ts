import { afterEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { canonicalHash, chainHash, footerSeal } from '../replay/canon';
import { loadFixtureText } from '../replay/test-util';
import { GALLERY, STR, storyFor } from '../story';
import { useViewer } from '../store';
import type { RecordCheck } from '../record';
import type { VerificationOutcome } from '../replay/verification';
import { Gallery } from './Gallery';
import { LoadingOverlay } from './LoadingOverlay';
import { SimpleTopBar } from './simple/SimpleTopBar';
import { IntegrityBadge } from './TopBar';
import { trustBadge, vouchingEntry, type TrustInput } from './trust';

/**
 * Audit IN-01: a replay's hash chain has no key, so the checks only show that a file agrees with itself. These tests pin,
 * for every state of the trust badge, the words AND the drawing (by its paths, not by a data attribute), and that the one
 * positive mark is reserved for a replay whose bytes match the gallery's record.
 */

// Server rendering uses a snapshot hook so the assertions observe the current store, not Zustand's initial SSR snapshot.
vi.mock('../store', async (original) => {
  const actual = await original<typeof import('../store')>();
  return { ...actual, useViewer: Object.assign((select: any) => select(actual.useViewer.getState()), actual.useViewer) };
});
vi.stubGlobal('location', { pathname: '/viewer/', search: '', href: 'http://site.example/viewer/' });

// The real worker code (parse, hash chain, keyframes, digest) runs here in node: it talks to its owner through `self`.
const posted: any[] = [];
const fakeSelf: any = { postMessage: (message: unknown) => posted.push(message), onmessage: null };
vi.stubGlobal('self', fakeSelf);
await import('../replay/worker');
async function workerSays(request: unknown): Promise<any> {
  posted.length = 0;
  fakeSelf.onmessage({ data: request });
  await vi.waitFor(() => expect(posted.some((m) => m.type === 'done' || m.type === 'error')).toBe(true), { timeout: 60000 });
  return posted.find((m) => m.type === 'done' || m.type === 'error');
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

const SHIELD = 'M8 1.8l5 1.9v3.9c0 3.1-2.1 5.4-5 6.6-2.9-1.2-5-3.5-5-6.6V3.7z';
const CHECK_IN_SHIELD = 'M5.7 8l1.6 1.6 3-3.2';
const RING = 'M8 2.2a5.8 5.8 0 1 0 0 11.6a5.8 5.8 0 0 0 0-11.6z';
/** Every mark the badge may draw, by its paths. Only `shield` has the check inside the shield. */
const MARKS: Record<string, string[]> = {
  pending: [RING, 'M8 4.9V8l2 1.3'],
  info: [RING, 'M8 7.4v3.3M8 5.2v.1'],
  shield: [SHIELD, CHECK_IN_SHIELD],
  'shield-off': [SHIELD, 'M6.2 6.2l3.6 3.6M9.8 6.2l-3.6 3.6'],
  broken: [RING, 'M6 6l4 4M10 6l-4 4'],
  warn: ['M8 2.4l6 10.6H2z', 'M8 6.4v3.2M8 11.3v.1'],
  unchecked: [RING, 'M5.6 8h4.8'],
};
const pathsOf = (html: string) => [...html.matchAll(/ d="([^"]+)"/g)].map((m) => m[1] as string);
const drawn = (html: string) => {
  const paths = pathsOf(html).join('|');
  return Object.keys(MARKS).find((name) => (MARKS[name] as string[]).join('|') === paths) ?? `unknown: ${paths}`;
};
const text = (html: string) => html.replace(/<[^>]+>/g, '');
const attr = (html: string, name: string) => new RegExp(` ${name}="([^"]*)"`).exec(html)?.[1]?.replace(/&#x27;/g, "'") ?? null;
const part = (html: string, testid: string) => new RegExp(`data-testid="${testid}"[^>]*>([^<]*)<`).exec(html)?.[1]?.replace(/&#x27;/g, "'") ?? null;

const entry = { title: 'Naive', file: 'naive.cbr.jsonl.gz', description: '', controller: 'conveyorbench-naive' };
const CHAIN_OK = { ok: true, verdict: 'verified', fingerprint: 'f'.repeat(64) };
const KEYFRAMES_OK = { ok: true, checked: 60, warnings: [] };
const READY = { phase: 'ready', error: null, refusal: null, integrity: { chain: CHAIN_OK, keyframes: KEYFRAMES_OK } };
const refused = (refusal: VerificationOutcome | null) => ({ phase: 'error', error: 'Replay refused: anything', refusal, integrity: { chain: null, keyframes: null }, record: { state: 'pending' } });

const SELF = "This file's records agree with each other. That does not show who made it or that it was never edited.";

/** Every state of the badge: the store that produces it, and everything the screen must then show. */
const STATES: { name: string; store: Record<string, unknown>; state: string; mark: string; tone: string; word: string; note: string | null; hint: string; expert: string; ok: string }[] = [
  { name: 'pending: nothing loaded', store: { phase: 'idle', error: null, refusal: null, integrity: { chain: null, keyframes: null }, record: { state: 'pending' } },
    state: 'pending', mark: 'pending', tone: 'pending', word: 'Checking…', note: null, hint: 'The file is being read and its records compared with each other. Nothing is shown before that is done.', expert: 'integrity: checking…', ok: 'pending' },
  { name: 'pending: a load in flight', store: { phase: 'loading', error: null, refusal: null, integrity: { chain: null, keyframes: null }, record: { state: 'pending' } },
    state: 'pending', mark: 'pending', tone: 'pending', word: 'Checking…', note: null, hint: 'The file is being read and its records compared with each other. Nothing is shown before that is done.', expert: 'integrity: checking…', ok: 'pending' },
  { name: 'self-consistent only: a local file', store: { ...READY, record: { state: 'local' } },
    state: 'self-consistent', mark: 'info', tone: 'neutral', word: 'Self-consistent', note: 'Local file: not checked against any record', hint: `Local file: not checked against any record. ${SELF}`,
    expert: 'self-consistent (60 keyframes) · local file', ok: 'true' },
  { name: 'self-consistent only: a link outside the gallery', store: { ...READY, record: { state: 'not-gallery' } },
    state: 'self-consistent', mark: 'info', tone: 'neutral', word: 'Self-consistent', note: 'Not a gallery file: not checked against any record', hint: `Not a gallery file: not checked against any record. ${SELF}`,
    expert: 'self-consistent (60 keyframes) · not a gallery file', ok: 'true' },
  { name: 'self-consistent only: the gallery record could not be read', store: { ...READY, record: { state: 'unavailable' } },
    state: 'self-consistent', mark: 'info', tone: 'neutral', word: 'Self-consistent', note: 'Gallery record unavailable: not checked against any record', hint: `Gallery record unavailable: not checked against any record. ${SELF}`,
    expert: 'self-consistent (60 keyframes) · no gallery record', ok: 'true' },
  { name: 'self-consistent only: the comparison never ran', store: { ...READY, record: { state: 'pending' } },
    state: 'self-consistent', mark: 'info', tone: 'neutral', word: 'Self-consistent', note: 'Not yet compared with any record', hint: `Not yet compared with any record. ${SELF}`,
    expert: 'self-consistent (60 keyframes) · not compared', ok: 'true' },
  { name: 'matches the gallery record', store: { ...READY, record: { state: 'match', entry } },
    state: 'matches-record', mark: 'shield', tone: 'ok', word: 'Matches the gallery record', note: null, hint: 'This is byte-for-byte the file listed in this gallery.',
    expert: 'matches the gallery record (60 keyframes)', ok: 'true' },
  { name: 'digest mismatch for a gallery entry', store: { ...READY, record: { state: 'mismatch', entry } },
    state: 'record-mismatch', mark: 'shield-off', tone: 'fail', word: 'Does not match the gallery record', note: null,
    hint: "Warning: this is not the file listed in this gallery. Its bytes differ from the gallery's record, so nothing it says about itself is confirmed.",
    expert: 'DOES NOT MATCH the gallery record', ok: 'true' },
  { name: 'inconsistent: the hash chain fails', store: refused({ verdict: 'failed', check: 'hash chain', tick: 700 }),
    state: 'inconsistent', mark: 'broken', tone: 'fail', word: 'Inconsistent file', note: null, hint: "This file's records do not agree with each other, so it is not shown.", expert: 'integrity: FAILED at tick 700 (hash chain)', ok: 'false' },
  { name: 'inconsistent: a keyframe fails', store: refused({ verdict: 'failed', check: 'keyframe', tick: null }),
    state: 'inconsistent', mark: 'broken', tone: 'fail', word: 'Inconsistent file', note: null, hint: "This file's records do not agree with each other, so it is not shown.", expert: 'integrity: FAILED at tick ? (keyframe)', ok: 'false' },
  { name: 'incomplete: no footer', store: refused({ verdict: 'incomplete' }),
    state: 'incomplete', mark: 'warn', tone: 'fail', word: 'Incomplete file', note: null, hint: 'This file stops before its closing record, so it is not shown.', expert: 'integrity: incomplete — replay refused', ok: 'false' },
  { name: 'not checked: refused before any check', store: refused({ verdict: 'not run' }),
    state: 'not-checked', mark: 'unchecked', tone: 'fail', word: 'Not checked', note: null, hint: 'The file could not be read, so nothing was checked.', expert: 'integrity: not checked — replay refused', ok: 'false' },
  { name: 'not checked: a refusal that states no outcome', store: refused(null),
    state: 'not-checked', mark: 'unchecked', tone: 'fail', word: 'Not checked', note: null, hint: 'The file could not be read, so nothing was checked.', expert: 'integrity: not checked — replay refused', ok: 'false' },
  { name: 'self-consistent, but the run could not be shown', store: refused({ verdict: 'verified' }),
    state: 'self-consistent', mark: 'info', tone: 'neutral', word: 'Self-consistent', note: 'The run could not be shown.', hint: `${SELF} The run could not be shown.`, expert: 'integrity: self-consistent — replay refused', ok: 'false' },
];

const POSITIVE_WORDS = /verif|tamper|altered|authentic|genuine|trusted|untouched|unmodified/i;

afterEach(() => {
  useViewer.setState({ phase: 'idle', error: null, refusal: null, replay: null, index: null, localFile: null, replayUrl: null, integrity: { chain: null, keyframes: null }, record: { state: 'pending' } } as any);
  delete (globalThis as any).Worker;
});

describe('every state of the trust badge has its own truthful words and mark', () => {
  for (const s of STATES) {
    it(s.name, () => {
      useViewer.setState(s.store as any);
      const short = renderToStaticMarkup(createElement(IntegrityBadge, { short: true }));
      expect(part(short, 'badge-word'), 'the word on the badge').toBe(s.word);
      expect(part(short, 'badge-note'), 'the note beside it').toBe(s.note);
      expect(drawn(short), 'the mark, by what it draws').toBe(s.mark);
      expect(short, 'the colour').toContain(`class="badge badge-${s.tone}"`);
      expect(attr(short, 'data-state')).toBe(s.state);
      expect(attr(short, 'data-ok')).toBe(s.ok);
      expect(attr(short, 'title')!.startsWith(`${s.hint} ${s.expert}`), `hover: ${attr(short, 'title')}`).toBe(true);
      const expert = renderToStaticMarkup(createElement(IntegrityBadge));
      expect(text(expert), 'the expert badge').toBe(s.expert);
      expect(expert).toContain(`class="badge badge-${s.tone}"`);
      expect(pathsOf(expert), 'the expert badge draws no mark').toEqual([]);
      // No state, positive or not, uses the words of a check the viewer cannot make.
      for (const shown of [text(short), attr(short, 'title')!, text(expert), attr(expert, 'title')!]) {
        if (s.store.error && shown.includes(String(s.store.error))) continue; // the refusal message is shown as data
        expect(shown, shown).not.toMatch(POSITIVE_WORDS);
      }
    });
  }
  it('gives each state a mark of its own, and the green badge to the gallery match alone', () => {
    const byState = new Map<string, Set<string>>();
    for (const s of STATES) byState.set(s.state, (byState.get(s.state) ?? new Set()).add(s.mark));
    expect([...byState.values()].every((marks) => marks.size === 1)).toBe(true);
    const marks = [...byState.values()].map((m) => [...m][0]);
    expect(new Set(marks).size, 'no two states share a mark').toBe(marks.length);
    expect(STATES.filter((s) => s.tone === 'ok').map((s) => s.state)).toEqual(['matches-record']);
    expect(STATES.filter((s) => s.mark === 'shield').map((s) => s.state)).toEqual(['matches-record']);
  });
});

describe('the positive mark is never a default', () => {
  const phases = ['idle', 'loading', 'ready', 'error'] as const;
  const chains = [null, CHAIN_OK, { ok: false, verdict: 'failed', failedAt: 3, reason: 'h does not recompute', fingerprint: 'a'.repeat(64) }, { ok: false, verdict: 'incomplete', reason: 'missing footer', fingerprint: 'a'.repeat(64) }, { verdict: 'verified', fingerprint: 'a'.repeat(64) }, { ok: 'true', fingerprint: 'a'.repeat(64) }];
  const keyframes = [null, KEYFRAMES_OK, { ok: false, checked: 3, firstMismatch: 59, reason: 'state_hash', warnings: [] }, { checked: 60, warnings: [] }];
  const records: (RecordCheck | null | undefined)[] = [undefined, null, { state: 'pending' }, { state: 'local' }, { state: 'not-gallery' }, { state: 'unavailable' }, { state: 'match', entry }, { state: 'mismatch', entry }, { state: 'constructor' } as any, { state: '__proto__' } as any];
  const refusals: (VerificationOutcome | null)[] = [null, { verdict: 'not run' }, { verdict: 'verified' }, { verdict: 'incomplete' }, { verdict: 'failed', check: 'hash chain', tick: 1 }];

  it('draws the check in the shield, in green, only for a shown replay that passed both checks and matches the record', () => {
    let positive = 0;
    let total = 0;
    for (const phase of phases) for (const chain of chains) for (const kf of keyframes) for (const record of records) for (const refusal of refusals) {
      total++;
      const input = { phase, integrity: { chain, keyframes: kf }, record, refusal, error: phase === 'error' ? 'Replay refused: x' : null } as unknown as TrustInput;
      const expected = phase === 'ready' && chain === CHAIN_OK && kf === KEYFRAMES_OK && record?.state === 'match';
      const badge = trustBadge(input);
      const where = JSON.stringify({ phase, chain, kf, record, refusal });
      expect(badge.state === 'matches-record', where).toBe(expected);
      expect(badge.mark === 'shield', where).toBe(expected);
      expect(badge.tone === 'ok', where).toBe(expected);
      expect(vouchingEntry(input) !== null, where).toBe(expected);
      // The rendered badge agrees with the data: the check-in-shield path is on the page exactly then.
      useViewer.setState({ phase, integrity: { chain, keyframes: kf }, record, refusal, error: input.error } as any);
      const short = renderToStaticMarkup(createElement(IntegrityBadge, { short: true }));
      expect(pathsOf(short).includes(CHECK_IN_SHIELD), where).toBe(expected);
      expect(short.includes('badge-ok'), where).toBe(expected);
      expect(/Matches the gallery record/.test(short) || /matches the gallery record/.test(text(renderToStaticMarkup(createElement(IntegrityBadge)))), where).toBe(expected);
      if (expected) positive++;
    }
    // 4 phases x 6 chains x 4 keyframe results x 10 records x 5 refusals; the 5 positives differ only in the refusal field, which a shown replay ignores.
    expect([positive, total]).toEqual([5, 4800]);
  });
});

/** Recompute every hash after the header: what anyone can do to an edited replay with the public algorithm. */
async function resealed(rs: any[]): Promise<string> {
  let h = await canonicalHash(rs[0]);
  for (const r of rs.slice(1)) {
    if (r.type === 'footer') {
      r.fingerprint = h;
      delete r.seal;
      r.seal = await footerSeal(r); // the footer seal has no key either: a forger recomputes it too
      continue;
    }
    delete r.h;
    r.h = await chainHash(h, r);
    h = r.h;
  }
  return rs.map((r) => JSON.stringify(r)).join('\n');
}

describe('a forged replay, sealed again with the public algorithm (the audit\'s reproduction)', () => {
  it('passes every check, and is shown as a self-consistent local file whose name and day are only its own word', async () => {
    const rs = loadFixtureText('synth-small-001.cbr.jsonl').trim().split('\n').map((line) => JSON.parse(line));
    rs[0].controller.name = 'claude-code-opus-5-5';
    rs[0].scenario_id = 'S-hidden-id-disrupt-004';
    const forged = new File([await resealed(rs)], 'forged.cbr.jsonl');
    const message = await workerSays({ type: 'file', file: forged });
    // The checks cannot tell: this is exactly why their result may not be called "verified".
    expect(message).toMatchObject({ type: 'done', chain: { ok: true }, keyframes: { ok: true } });
    expect(message.digest).toMatch(/^[0-9a-f]{64}$/);

    vi.stubGlobal('Worker', FakeWorker);
    useViewer.getState().loadFile(forged);
    FakeWorker.latest.onmessage?.({ data: message });
    const state = useViewer.getState();
    expect(state).toMatchObject({ phase: 'ready', localFile: 'forged.cbr.jsonl', record: { state: 'local' } });
    const story = storyFor(state.replay!, state.index!);
    const bar = renderToStaticMarkup(createElement(SimpleTopBar, { story }));

    expect(part(bar, 'badge-word')).toBe('Self-consistent');
    expect(part(bar, 'badge-note')).toBe('Local file: not checked against any record');
    const badge = /<span class="badge[^"]*" data-testid="integrity-badge"[\s\S]*?<\/span> <span[^>]*>[^<]*<\/span><\/span>/.exec(bar)![0];
    expect(drawn(badge)).toBe('info');
    expect(pathsOf(bar)).not.toContain(SHIELD);
    expect(bar).not.toContain('badge-ok');
    expect(part(bar, 'played-by')).toBe('Played by: claude-code-opus-5-5 (as stated in the file)');
    expect(/data-testid="played-by"[^>]* title="([^"]*)"/.exec(bar)![1]).toBe('This name is what the file says about itself. Nothing here confirms who made the file or which program played.');
    expect(part(bar, 'run-title')).toBe('Breakdown day 4 (hidden-id, as stated in the file)');
    expect(/data-testid="run-title"[^>]* title="([^"]*)"/.exec(bar)![1]).toBe('Scenario S-hidden-id-disrupt-004 (as stated in the file)');
    expect(text(bar)).not.toMatch(/Claude Code|AI-written|unseen|Unseen/);
    expect(text(bar)).not.toMatch(POSITIVE_WORDS);
    // The expert screen: raw names, the same neutral statement.
    expect(text(renderToStaticMarkup(createElement(IntegrityBadge)))).toBe('self-consistent (60 keyframes) · local file');
  });

  it('the same header gets its product label and "unseen" only when the bytes match the gallery record', () => {
    const story = { title: 'x', scenarioId: 'S-hidden-shift-disrupt-025', controller: 'claude-code-opus-5-5', pill: { allMet: true, met: 6, total: 6, text: 'All 6 goals met' }, goalsText: '' } as any;
    const shown = (record: RecordCheck, extra: Record<string, unknown> = {}) => {
      useViewer.setState({ ...READY, record, replayUrl: '/demo/x.cbr.jsonl.gz', localFile: null, ...extra } as any);
      const bar = renderToStaticMarkup(createElement(SimpleTopBar, { story }));
      return [part(bar, 'run-title'), part(bar, 'played-by')];
    };
    const raw = ['Breakdown day 25 (hidden-shift, as stated in the file)', 'Played by: claude-code-opus-5-5 (as stated in the file)'];
    expect(shown({ state: 'match', entry })).toEqual(['Breakdown day 25, unseen, unusual layout', 'Played by: Claude Code (Opus 5.5), AI-written']);
    expect(shown({ state: 'match', entry: { ...entry, played_by: 'Our label', tags: ['AI'] } })).toEqual(['Breakdown day 25, unseen, unusual layout', 'Played by: Our label']);
    for (const record of [{ state: 'local' }, { state: 'not-gallery' }, { state: 'unavailable' }, { state: 'pending' }, { state: 'mismatch', entry: { ...entry, played_by: 'Our label', tags: ['AI'] } }] as RecordCheck[]) {
      expect(shown(record), record.state).toEqual(raw);
    }
    // A matching record vouches for nothing when the file's own checks did not pass.
    expect(shown({ state: 'match', entry }, { integrity: { chain: CHAIN_OK, keyframes: { ok: false, checked: 1, warnings: [] } } })).toEqual(raw);
    expect(shown({ state: 'match', entry }, { integrity: { chain: null, keyframes: null } })).toEqual(raw);
  });
});

describe('no fixed text of the viewer claims a check it cannot make', () => {
  const strings = (value: unknown, out: string[] = []): string[] => {
    if (typeof value === 'string') out.push(value);
    else if (typeof value === 'function') out.push(String((value as (...a: unknown[]) => unknown)('x', 'y', 'z')));
    else if (value && typeof value === 'object') for (const v of Object.values(value)) strings(v, out);
    return out;
  };
  it('the simple screen\'s and the gallery\'s strings', () => {
    for (const s of [...strings(STR), ...strings(GALLERY)]) expect(s, s).not.toMatch(POSITIVE_WORDS);
    expect(STR.badge.selfConsistent).toEqual({ word: 'Self-consistent', hint: SELF });
    expect(STR.badge.matches).toEqual({ word: 'Matches the gallery record', hint: 'This is byte-for-byte the file listed in this gallery.' });
    expect(STR.badge.note.local).toBe('Local file: not checked against any record');
    expect(STR.badge.note['not-gallery']).toBe('Not a gallery file: not checked against any record');
  });
  it('the gallery page says what opening a listed run compares, beside a neutral dot', () => {
    vi.stubGlobal('fetch', () => new Promise(() => undefined));
    const html = renderToStaticMarkup(createElement(Gallery));
    vi.unstubAllGlobals();
    vi.stubGlobal('location', { pathname: '/viewer/', search: '', href: 'http://site.example/viewer/' });
    vi.stubGlobal('self', fakeSelf);
    const line = /<p class="g-checked"[^>]*>([\s\S]*?)<\/p>/.exec(html)![1] as string;
    expect(text(line).trim()).toBe('A run opened from this list is compared byte for byte with the file this gallery lists. A file you open yourself is compared with nothing.');
    expect(pathsOf(line)).toEqual(['M8 8h.01']); // a dot, not the check mark
    expect(text(html)).not.toMatch(POSITIVE_WORDS);
  });
  it('the loading and refusal overlay', () => {
    for (const phase of ['loading', 'error']) {
      useViewer.setState({ phase, error: phase === 'error' ? 'Replay refused: line 1: not valid JSON' : null, progress: 'chain: 3 records' } as any);
      expect(text(renderToStaticMarkup(createElement(LoadingOverlay)))).not.toMatch(POSITIVE_WORDS);
    }
  });
});
