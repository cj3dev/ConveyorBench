import { describe, expect, it } from 'vitest';
import { GALLERY, dayOf, playedBy, playerOf, runTitle, statusWords } from './index';
import { resultOf } from '../ui/Gallery';

// IN-05: a replay chooses its controller name (any printable ASCII) and its scenario id (any Id). Neither may be used
// as a key into a plain object: `__proto__`, `constructor` and `toString` are members of every such object.
const INHERITED = ['__proto__', 'constructor', 'toString', 'hasOwnProperty', 'valueOf', '__defineGetter__'];

describe('names taken from a replay never reach an inherited property', () => {
  it('a controller named after an inherited property is shown as its own name, a string', () => {
    for (const name of INHERITED) {
      expect(playedBy(name), name).toBe(name);
      expect(playerOf(name), name).toEqual({ name });
      expect(playedBy(name, { tags: ['AI'] }), name).toBe(`${name}, AI-written`);
      expect(playerOf(name, { tags: ['AI'] }), name).toEqual({ name, author: 'ai' });
    }
  });
  it('a scenario id whose family or split is an inherited property is not given a title it does not have', () => {
    expect(runTitle('S-dev-constructor-1')).toBe('S-dev-constructor-1');
    expect(runTitle('S-dev-constructor-1', true)).toBe('S-dev-constructor-1');
    for (const family of ['constructor', 'toString', 'valueOf', 'hasOwnProperty']) expect(dayOf(`S-dev-${family}-1`), family).toBeNull();
    // An undocumented split is named in the title, never read as a documented one.
    for (const split of ['__proto__', 'constructor', 'toString']) {
      expect(dayOf(`S-${split}-nominal-7`), split).toEqual({ title: `Normal day 7 (${split})`, family: 'nominal', split, unseen: false, unusualLayout: false });
    }
  });
  it('a footer status or a goal id named after an inherited property is spelled out, not looked up', () => {
    for (const name of INHERITED) expect(statusWords(name), name).toBe(`the run ended with status ${name}`);
    for (const id of ['constructor', '__proto__', 'toString']) {
      expect(resultOf({ title: '', file: 'x', description: '', goals: { met: 5, total: 6, failed: [id] } })?.missed, id).toBe(GALLERY.missed(id));
    }
  });
});
