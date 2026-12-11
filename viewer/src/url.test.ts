import { afterEach, describe, expect, it, vi } from 'vitest';
import { clearUrlState, readUrlState, writeUrlState, type UrlState } from './url';

afterEach(() => vi.unstubAllGlobals());

/** A page at `pathname` + `search`; `history.replaceState` records the address it is given. */
function page(pathname: string, search: string) {
  const replaceState = vi.fn();
  vi.stubGlobal('location', { pathname, search });
  vi.stubGlobal('history', { replaceState });
  return replaceState;
}
const state = (over: Partial<UrlState> = {}): UrlState => ({ replay: '/demo/a.cbr.jsonl.gz', t: 12, selection: null, view: '3d', color: 'status', ui: 'simple', ...over });

describe('the address bar of a replay that has no link (a local file)', () => {
  it('drops the replay and everything that only means something with it', () => {
    const replaceState = page('/viewer/', '?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=300&sel=item%3A5&view=top&color=destination');
    clearUrlState();
    expect(replaceState).toHaveBeenCalledTimes(1);
    expect(replaceState).toHaveBeenCalledWith(null, '', '/viewer/');
    expect(readUrlState('').replay).toBeNull();
  });

  it('leaves an address bar that has no parameters alone', () => {
    const replaceState = page('/viewer/', '');
    clearUrlState();
    expect(replaceState).not.toHaveBeenCalled();
  });

  it('still writes the link of a replay that has one', () => {
    const replaceState = page('/viewer/', '?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=0');
    writeUrlState(state());
    expect(replaceState).toHaveBeenCalledWith(null, '', '/viewer/?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=12');
  });
});

describe('the screen and the camera share the `view` parameter', () => {
  it('reads the simple screen and the 3D camera as the defaults', () => {
    expect(readUrlState('?replay=x')).toMatchObject({ ui: 'simple', view: '3d' });
    expect(readUrlState('?replay=x&view=')).toMatchObject({ ui: 'simple', view: '3d' });
    expect(readUrlState('?replay=x&view=bogus')).toMatchObject({ ui: 'simple', view: '3d' });
  });
  it('reads view=expert, view=top and view=expert,top', () => {
    expect(readUrlState('?replay=x&view=expert')).toMatchObject({ ui: 'expert', view: '3d' });
    expect(readUrlState('?replay=x&view=top')).toMatchObject({ ui: 'simple', view: 'top' });
    expect(readUrlState('?replay=x&view=expert,top')).toMatchObject({ ui: 'expert', view: 'top' });
    expect(readUrlState('?replay=x&view=top,expert')).toMatchObject({ ui: 'expert', view: 'top' });
  });
  it('writes only what is not the default, and reads its own links back', () => {
    for (const [ui, view, expected] of [
      ['simple', '3d', '/viewer/?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=12'],
      ['expert', '3d', '/viewer/?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=12&view=expert'],
      ['simple', 'top', '/viewer/?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=12&view=top'],
      ['expert', 'top', '/viewer/?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=12&view=expert%2Ctop'],
    ] as const) {
      const replaceState = page('/viewer/', '');
      writeUrlState(state({ ui, view }));
      expect(replaceState).toHaveBeenCalledWith(null, '', expected);
      const back = readUrlState(expected.slice(expected.indexOf('?')));
      expect([back.ui, back.view, back.replay, back.t]).toEqual([ui, view, '/demo/a.cbr.jsonl.gz', 12]);
    }
  });
  it('keeps the selection and colour next to the screen', () => {
    const replaceState = page('/viewer/', '');
    writeUrlState(state({ ui: 'expert', selection: { kind: 'item', id: 5 }, color: 'destination' }));
    expect(replaceState).toHaveBeenCalledWith(null, '', '/viewer/?replay=%2Fdemo%2Fa.cbr.jsonl.gz&t=12&sel=item%3A5&view=expert&color=destination');
  });
});
