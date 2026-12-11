import { afterEach, describe, expect, it, vi } from 'vitest';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Gallery } from './Gallery';
import { readDrop } from './OpenReplayFile';
import { TopBar } from './TopBar';
import { useViewer } from '../store';

// Server rendering uses a snapshot hook so the assertions observe the current store, not Zustand's initial SSR snapshot.
vi.mock('../store', async (original) => {
  const actual = await original<typeof import('../store')>();
  return { ...actual, useViewer: Object.assign((select: any) => select(actual.useViewer.getState()), actual.useViewer) };
});
vi.stubGlobal('location', { pathname: '/viewer/', search: '' }); // the top bar links back to the gallery by path

afterEach(() => useViewer.setState({ localFile: null, replayUrl: null } as any));

const markup = (component: () => unknown) => renderToStaticMarkup(createElement(component as never));
const fileInput = (html: string) => /<input[^>]*type="file"[^>]*>/.exec(html)?.[0] ?? '';

describe('"Open replay file"', () => {
  for (const [where, component] of [['the gallery', Gallery], ['the top bar', TopBar]] as const) {
    it(`is offered in ${where}, backed by a hidden .gz/.jsonl file input`, () => {
      const html = markup(component);
      expect(html).toMatch(/<button[^>]*data-testid="open-replay-file"[^>]*><svg class="ui-ico"[^>]*aria-hidden="true">[\s\S]*?<\/svg>Open replay file<\/button>/);
      const input = fileInput(html);
      expect(input).toContain('accept=".gz,.jsonl"');
      expect(input).toContain('hidden');
      expect(input).toContain('data-testid="replay-file-input"');
    });
  }
});

describe('the top bar names a local file where the replay is named', () => {
  it('shows the file name, in full on hover for a name too long to fit', () => {
    useViewer.setState({ localFile: 'run.cbr.jsonl.gz' } as any);
    const html = markup(TopBar);
    expect(html).toMatch(/data-testid="local-file"[^>]*>run\.cbr\.jsonl\.gz</);
    expect(html).toMatch(/title="run\.cbr\.jsonl\.gz\nOpened from this computer/);
  });

  it('shows a file name as text, whatever it contains', () => {
    useViewer.setState({ localFile: '<img src=x onerror=alert(1)>.cbr.jsonl.gz' } as any);
    const html = markup(TopBar);
    expect(html).not.toContain('<img');
    expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;.cbr.jsonl.gz');
  });

  it('shows no file name for a replay opened by link', () => {
    useViewer.setState({ replayUrl: '/demo/a.cbr.jsonl.gz', localFile: null } as any);
    expect(markup(TopBar)).not.toContain('data-testid="local-file"');
  });
});

describe('what a drop on the page means', () => {
  const file = (name: string) => new File(['x'], name);
  it('opens exactly one file', () => {
    const one = file('run.cbr.jsonl.gz');
    expect(readDrop([one])).toEqual({ kind: 'file', file: one });
  });
  it('refuses several files instead of guessing which one was meant', () => {
    expect(readDrop([file('a.gz'), file('b.gz'), file('c.gz')])).toEqual({
      kind: 'refused',
      label: '3 files',
      reason: 'drop one replay file at a time (3 files dropped)',
    });
  });
  it('ignores a drop that carries no file', () => {
    expect(readDrop([])).toEqual({ kind: 'ignored' });
  });
});
