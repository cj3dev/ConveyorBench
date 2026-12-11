// Compile-time wire regressions: included by tsconfig (test.ts files are excluded).
import type { ReplayTick, KeyframeState, XY } from './types';
const tx: ReplayTick['tx'] = [[9007199254740991, 'a', 'b', 'PASS']];
const st: ReplayTick['st'] = [['seg', 'a', 'RUNNING'], ['div', 'b', 'STUCK', 1], ['merge', 'm', 'PRIORITY', ['a','b']]];
const xy: XY = [1, 2];
// @ts-expect-error transfer tuple fields must retain schema types
const badTx: ReplayTick['tx'] = [[true, {}, null, 123]];
// @ts-expect-error status field is an array of tuples
const badSt: ReplayTick['st'] = [1, 2, 3];
// @ts-expect-error wrong status kind/value pair
const badStatus: ReplayTick['st'] = [['seg', 'a', 'BLOCKED']];
// @ts-expect-error coordinates have exactly two integers
const badXY: XY = [1,2,3];
// @ts-expect-error belt tuples contain slot then numeric item id
const badBelt: KeyframeState['belts'] = {a: [['slot', 'item']]};
const rej: ReplayTick['act']['rej'] = [[0,'E_SCHEMA',null],[1,'E_SCHEMA',true],[2,'E_SCHEMA',[1,2]]];
void [tx,st,xy,rej,badTx,badSt,badStatus,badXY,badBelt];
