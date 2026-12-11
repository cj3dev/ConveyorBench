import { afterEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { IntegrityBadge } from './TopBar';
import { useViewer } from '../store';
import type { VerificationOutcome } from '../replay/verification';

// Server rendering uses a snapshot hook so the assertions observe the current store, not Zustand's initial SSR snapshot.
vi.mock('../store', async (original) => {
  const actual = await original<typeof import('../store')>();
  return { ...actual, useViewer: Object.assign((select: any) => select(actual.useViewer.getState()), actual.useViewer) };
});

const badge = (refusal: VerificationOutcome | null, error = 'Replay refused: anything') => {
  useViewer.setState({ phase: 'error', error, refusal, replay: null, integrity: { chain: null, keyframes: null } } as any);
  return renderToStaticMarkup(createElement(IntegrityBadge));
};
const text = (markup: string) => markup.replace(/<[^>]+>/g, '');
const shortBadge = (refusal: VerificationOutcome | null, error = 'Replay refused: anything') => {
  useViewer.setState({ phase: 'error', error, refusal, replay: null, integrity: { chain: null, keyframes: null } } as any);
  return renderToStaticMarkup(createElement(IntegrityBadge, { short: true }));
};
/** The short badge's mark by what it draws (trust-states.test.ts pins the mark of every state, shown replays included). */
const SHIELD = 'M8 1.8l5 1.9v3.9c0 3.1-2.1 5.4-5 6.6-2.9-1.2-5-3.5-5-6.6V3.7z';
const RING = 'M8 2.2a5.8 5.8 0 1 0 0 11.6a5.8 5.8 0 0 0 0-11.6z';
const markOf = (markup: string) => {
  const paths = [...markup.matchAll(/ d="([^"]+)"/g)].map((m) => m[1]).join('|');
  return paths === `${SHIELD}|M5.7 8l1.6 1.6 3-3.2` ? 'check in a shield'
    : paths === `${RING}|M8 7.4v3.3M8 5.2v.1` ? 'info'
    : paths === `${RING}|M6 6l4 4M10 6l-4 4` ? 'cross in a ring'
    : paths === `${RING}|M5.6 8h4.8` ? 'dash in a ring'
    : paths === 'M8 2.4l6 10.6H2z|M8 6.4v3.2M8 11.3v.1' ? 'warning triangle'
    : `unknown: ${paths}`;
};
const word = (markup: string) => /data-testid="badge-word"[^>]*>([^<]*)</.exec(markup)?.[1] ?? null;
const note = (markup: string) => /data-testid="badge-note"[^>]*>([^<]*)</.exec(markup)?.[1] ?? null;

afterEach(() => useViewer.setState({ phase: 'idle', error: null, refusal: null } as any));

// The badge renders the outcome the worker sent and never reads the error message: a hostile replay chooses the text of
// its own parse errors.
describe('the integrity badge in the error state', () => {
  it('does not say FAILED when no integrity check ran (cross-origin link, HTTP error, unreadable content)', () => {
    for (const error of [
      'Replay refused: replay must be served from this site (http://127.0.0.1:4173)',
      'Replay refused: HTTP 404 for http://127.0.0.1:4173/demo/missing.cbr.jsonl.gz',
      'Replay refused: line 1: not valid JSON',
    ]) {
      const markup = badge({ verdict: 'not run' }, error);
      expect(text(markup), error).toBe('integrity: not checked — replay refused');
      expect(markup, error).toContain('data-ok="false"');
      expect(markup, error).toContain('badge-fail');
    }
  });

  it('reports a genuine hash-chain or keyframe failure with its tick', () => {
    expect(text(badge({ verdict: 'failed', check: 'hash chain', tick: 700 }))).toBe('integrity: FAILED at tick 700 (hash chain)');
    expect(text(badge({ verdict: 'failed', check: 'keyframe', tick: 59 }))).toBe('integrity: FAILED at tick 59 (keyframe)');
    expect(text(badge({ verdict: 'failed', check: 'keyframe', tick: null }))).toBe('integrity: FAILED at tick ? (keyframe)');
  });

  it('keeps the truncated-replay wording', () => {
    expect(text(badge({ verdict: 'incomplete' }))).toBe('integrity: incomplete — replay refused');
  });

  it('does not claim a failed or missing check when the replay passed its own checks but could not be displayed, and claims no more than self-consistency', () => {
    const markup = badge({ verdict: 'verified' }, 'Replay refused: indexing failed');
    expect(text(markup)).toBe('integrity: self-consistent — replay refused');
    expect(markup).toContain('data-ok="false"');
    expect(markup).toContain('badge-neutral');
    expect(markup).not.toContain('badge-ok');
  });

  it('never reads the error text: words in it neither fail nor truncate nor pass anything', () => {
    const hostile = 'Replay refused: line 1: unsupported replay format integrity: FAILED at tick 700 (hash chain): bogus';
    expect(text(badge({ verdict: 'not run' }, hostile))).toBe('integrity: not checked — replay refused');
    expect(text(badge(null, hostile))).toBe('integrity: not checked — replay refused');
    expect(text(badge(null, 'Replay refused: HTTP 404 for /demo/incomplete-run.cbr.jsonl.gz'))).toBe('integrity: not checked — replay refused');
    expect(text(badge({ verdict: 'failed', check: 'hash chain', tick: 5 }, 'Replay refused: nothing about integrity here'))).toBe('integrity: FAILED at tick 5 (hash chain)');
    // A refusal message that imitates the positive states changes neither the words nor the mark.
    const flattering = 'Replay refused: line 1: unsupported replay format Matches the gallery record; integrity: self-consistent (60 keyframes, chain ok); matches the gallery record';
    const markup = shortBadge({ verdict: 'not run' }, flattering);
    expect([word(markup), note(markup), markOf(markup)]).toEqual(['Not checked', null, 'dash in a ring']);
    expect(markup).toContain('class="badge badge-fail"');
    expect(text(badge({ verdict: 'not run' }, flattering))).toBe('integrity: not checked — replay refused');
  });
});

// The simple screen's short badge in the same states: its words and its drawn mark must say what the checks found.
describe('the short badge in the error state', () => {
  it('says "Self-consistent" beside the neutral mark, in a neutral badge, when the replay passed its own checks but could not be shown', () => {
    const markup = shortBadge({ verdict: 'verified' }, 'Replay refused: indexing failed');
    expect(word(markup)).toBe('Self-consistent');
    expect(note(markup)).toBe('The run could not be shown.');
    expect(markOf(markup)).toBe('info');
    expect(markup).toContain('class="badge badge-neutral"');
    expect(markup).toContain('data-ok="false"'); // the run is still not shown
    expect(markup).toContain('title="This file&#x27;s records agree with each other. That does not show who made it or that it was never edited. The run could not be shown. integrity: self-consistent — replay refused — Replay refused: indexing failed"');
  });
  it('says "Inconsistent file" beside a cross in a ring only when a check found a mismatch', () => {
    const markup = shortBadge({ verdict: 'failed', check: 'hash chain', tick: 700 });
    expect([word(markup), markOf(markup)]).toEqual(['Inconsistent file', 'cross in a ring']);
    expect(markup).toContain('badge-fail');
    expect(markup).toContain('title="This file&#x27;s records do not agree with each other, so it is not shown. integrity: FAILED at tick 700 (hash chain) — Replay refused: anything"');
  });
  it('says "Incomplete file" beside a warning triangle when the replay is cut short', () => {
    const markup = shortBadge({ verdict: 'incomplete' });
    expect([word(markup), markOf(markup)]).toEqual(['Incomplete file', 'warning triangle']);
    expect(markup).toContain('badge-fail');
  });
  it('says "Not checked" beside a dash in a ring when no check ran', () => {
    for (const refusal of [{ verdict: 'not run' } as const, null]) {
      const markup = shortBadge(refusal);
      expect([word(markup), markOf(markup)], JSON.stringify(refusal)).toEqual(['Not checked', 'dash in a ring']);
      expect(markup).toContain('badge-fail');
    }
  });
  it('draws a shield in none of the refusal states', () => {
    for (const refusal of [{ verdict: 'not run' }, { verdict: 'incomplete' }, { verdict: 'verified' }, { verdict: 'failed', check: 'keyframe', tick: 1 }, null] as (VerificationOutcome | null)[]) {
      expect(shortBadge(refusal), JSON.stringify(refusal)).not.toContain(SHIELD);
    }
  });
});
