import { describe, expect, it } from 'vitest';
import { itemStatus } from './status';
import type { ItemLoc, PlantState } from './reconstruct';
import type { ItemFacts, ReplayIndex } from './derive';

const ITEM = 7;
/** Minimal state: item 7 for D01 booked on truck D01#0, which departs at tick `departs`. */
function fixture(loc: ItemLoc, opts: { t?: number; departs?: number | null; dl?: 'OK' | 'MISSORTED' | null; chute?: string } = {}) {
  const t = opts.t ?? 1000;
  const departs = opts.departs === undefined ? t + 50 : opts.departs;
  const state = {
    t,
    items: new Map([[ITEM, { id: ITEM, dest: 'D01', prio: 'STANDARD', hazmat: false, weight: 'L', due_truck: 0, arrival: 0 }]]),
    loc: new Map([[ITEM, loc]]),
    trucks: new Map(departs === null ? [] : [['D01#0', departs]]),
  } as unknown as PlantState;
  const dl = opts.dl === undefined ? (loc.kind === 'bin' ? 'OK' : null) : opts.dl;
  const facts = {
    id: ITEM, dest: 'D01', due_truck: 0, arrival: 0,
    outcome: dl === 'MISSORTED' ? 'MISSORTED' : 'UNDELIVERED',
    outcomeT: dl === 'MISSORTED' ? t - 10 : null,
    chute: dl ? (opts.chute ?? (loc.kind === 'bin' ? loc.chute : null)) : null,
    binEntryT: dl ? t - 10 : null,
  } as unknown as ItemFacts;
  const index = { items: new Map([[ITEM, facts]]) } as unknown as ReplayIndex;
  return { state, index };
}

describe('itemStatus', () => {
  it('shows a correctly binned parcel as on track within 120 ticks of its booked departure', () => {
    for (const slack of [0, 1, 50, 119]) {
      const { state, index } = fixture({ kind: 'bin', chute: 'C01' }, { departs: 1000 + slack });
      expect(itemStatus(state, index, ITEM)).toBe('on_track');
    }
  });
  it('keeps the same parcel at risk while it is still on a belt', () => {
    const { state, index } = fixture({ kind: 'seg', seg: 's1', slot: 0 });
    expect(itemStatus(state, index, ITEM)).toBe('at_risk');
  });
  it('shows a parcel recorded into the wrong chute as missorted', () => {
    const { state, index } = fixture({ kind: 'bin', chute: 'C02' }, { dl: 'MISSORTED' });
    expect(itemStatus(state, index, ITEM)).toBe('missorted');
  });
  it('shows a parcel whose booked truck has gone as late, even in a correct bin', () => {
    const { state, index } = fixture({ kind: 'bin', chute: 'C01' }, { departs: null });
    expect(itemStatus(state, index, ITEM)).toBe('late');
  });
  it('does not treat a bin without a recorded OK delivery as correct', () => {
    const { state, index } = fixture({ kind: 'bin', chute: 'C01' }, { dl: null });
    expect(itemStatus(state, index, ITEM)).toBe('at_risk');
  });
});
