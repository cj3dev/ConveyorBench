import { createElement, type ComponentType } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import * as Icons from './Icons';

/** What a line icon draws (its paths) and the name it gives itself; the checks of the pill and badge rely on both. */
const drawn = (icon: ComponentType) => {
  const html = renderToStaticMarkup(createElement(icon));
  return { name: /data-icon="([^"]+)"/.exec(html)?.[1], hidden: html.includes('aria-hidden="true"'), paths: [...html.matchAll(/ d="([^"]+)"/g)].map((m) => m[1]) };
};
const SHIELD = 'M8 1.8l5 1.9v3.9c0 3.1-2.1 5.4-5 6.6-2.9-1.2-5-3.5-5-6.6V3.7z';
const RING = 'M8 2.2a5.8 5.8 0 1 0 0 11.6a5.8 5.8 0 0 0 0-11.6z';

describe('the marks draw what their names say', () => {
  it('check, cross, the two shields and the five marks that are not shields', () => {
    expect(drawn(Icons.IconCheck)).toEqual({ name: 'check', hidden: true, paths: ['M3.5 8.5l3 3 6-7'] });
    expect(drawn(Icons.IconCross)).toEqual({ name: 'cross', hidden: true, paths: ['M4.5 4.5l7 7M11.5 4.5l-7 7'] });
    expect(drawn(Icons.IconShield)).toEqual({ name: 'shield', hidden: true, paths: [SHIELD, 'M5.7 8l1.6 1.6 3-3.2'] }); // a check inside
    expect(drawn(Icons.IconShieldOff)).toEqual({ name: 'shield-off', hidden: true, paths: [SHIELD, 'M6.2 6.2l3.6 3.6M9.8 6.2l-3.6 3.6'] }); // a cross inside
    // The marks of the states in which nothing vouches for the file: none of them draws the shield.
    expect(drawn(Icons.IconPending)).toEqual({ name: 'pending', hidden: true, paths: [RING, 'M8 4.9V8l2 1.3'] }); // a clock
    expect(drawn(Icons.IconInfo)).toEqual({ name: 'info', hidden: true, paths: [RING, 'M8 7.4v3.3M8 5.2v.1'] }); // an "i"
    expect(drawn(Icons.IconBroken)).toEqual({ name: 'broken', hidden: true, paths: [RING, 'M6 6l4 4M10 6l-4 4'] }); // a cross in a ring
    expect(drawn(Icons.IconUnchecked)).toEqual({ name: 'unchecked', hidden: true, paths: [RING, 'M5.6 8h4.8'] }); // a dash in a ring
    expect(drawn(Icons.IconWarn)).toEqual({ name: 'warn', hidden: true, paths: ['M8 2.4l6 10.6H2z', 'M8 6.4v3.2M8 11.3v.1'] }); // a warning triangle
  });
  it('only the two record marks draw a shield, and only one of them a check inside it', () => {
    const all = Object.entries(Icons).map(([name, icon]) => ({ name, paths: drawn(icon as ComponentType).paths }));
    expect(all.filter((i) => i.paths.includes(SHIELD)).map((i) => i.name).sort()).toEqual(['IconShield', 'IconShieldOff']);
    expect(all.filter((i) => i.paths.includes('M5.7 8l1.6 1.6 3-3.2')).map((i) => i.name)).toEqual(['IconShield']);
    expect('IconShieldPending' in Icons, 'the bare shield is gone: a pending check draws a clock').toBe(false);
  });
  it('every line icon names itself and stays out of the accessible text', () => {
    const line = Object.entries(Icons).filter(([, icon]) => /data-icon=/.test(renderToStaticMarkup(createElement(icon as ComponentType))));
    expect(line.length).toBeGreaterThanOrEqual(10);
    const names = line.map(([, icon]) => drawn(icon as ComponentType).name);
    expect(new Set(names).size).toBe(names.length);
    for (const [, icon] of line) expect(drawn(icon as ComponentType).hidden).toBe(true);
  });
});
