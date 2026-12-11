/**
 * URL state: ?replay=<url>&t=<tick>&sel=<kind>:<id>&view=expert,top&color=destination (spec 09 section 5, Share).
 * `view` lists what is not the default: `expert` for the expert screen (the simple one is the default) and `top` for the
 * top-down camera, so `view=expert`, `view=top` and `view=expert,top` are all links.
 */
import type { ColorMode, Selection, UiMode, ViewMode } from './store';

export interface UrlState {
  replay: string | null;
  t: number;
  selection: Selection | null;
  view: ViewMode;
  color: ColorMode;
  ui: UiMode;
}

export function readUrlState(search: string = location.search): UrlState {
  const p = new URLSearchParams(search);
  const t = Number(p.get('t') ?? '0');
  const sel = p.get('sel');
  let selection: Selection | null = null;
  if (sel) {
    const [kind, id] = sel.split(':');
    if (kind === 'item' && id && /^\d+$/.test(id)) selection = { kind: 'item', id: Number(id) };
    else if ((kind === 'seg' || kind === 'node' || kind === 'chute') && id) selection = { kind, id };
  }
  const views = (p.get('view') ?? '').split(',');
  return {
    replay: p.get('replay'),
    t: Number.isFinite(t) && t >= 0 ? Math.floor(t) : 0,
    selection,
    view: views.includes('top') ? 'top' : '3d',
    color: p.get('color') === 'destination' ? 'destination' : 'status',
    ui: views.includes('expert') ? 'expert' : 'simple',
  };
}

export function writeUrlState(s: UrlState): void {
  if (!s.replay) return;
  const p = new URLSearchParams();
  p.set('replay', s.replay);
  p.set('t', String(s.t));
  if (s.selection) p.set('sel', `${s.selection.kind}:${s.selection.id}`);
  const views = [s.ui === 'expert' ? 'expert' : null, s.view === 'top' ? 'top' : null].filter((v): v is string => v !== null);
  if (views.length) p.set('view', views.join(','));
  if (s.color !== 'status') p.set('color', s.color);
  const next = `${location.pathname}?${p.toString()}`;
  if (next !== `${location.pathname}${location.search}`) history.replaceState(null, '', next);
}

/**
 * A file the user opened has no link: take the replay and everything that only means something with it (t, sel, the
 * view settings) out of the address bar, so that it never names a replay that a reload or a shared link cannot reopen.
 */
export function clearUrlState(): void {
  if (location.search) history.replaceState(null, '', location.pathname);
}
