import { describe, expect, it } from 'vitest';
import { gzipSync } from 'node:zlib';
import { OLDER_REPLAY_FORMATS, REPLAY_FORMAT, ReplayParseError, decodeReplayBytes, parseReplay, verifyChain } from './parse';
import { chainHash, footerSeal } from './canon';
import { loadFixtureText } from './test-util';

const text = loadFixtureText('synth-small-001.cbr.jsonl');

describe('parseReplay on the synthetic small fixture', () => {
  const replay = parseReplay(text);

  it('reads header, 3600 ticks, keyframes every 60 ticks and the footer', () => {
    expect(replay.header.format).toBe('cbr/0.2');
    expect(REPLAY_FORMAT).toBe('cbr/0.2');
    expect(replay.header.scenario_id).toBe('synth-small-001');
    expect(replay.ticks).toHaveLength(3600);
    expect(replay.footer?.ticks).toBe(3600);
    expect(replay.footer?.status).toBe('OK');
    const ts = [...replay.keyframes.keys()].sort((a, b) => a - b);
    expect(ts).toHaveLength(60);
    expect(ts[0]).toBe(59);
    expect(ts[ts.length - 1]).toBe(3599);
    for (const t of ts) expect((t + 1) % 60).toBe(0);
  });

  it('keeps records in file order with the keyframe after its tick', () => {
    const idx = replay.records.findIndex((r) => r.type === 'keyframe');
    const prev = replay.records[idx - 1];
    expect(prev?.type).toBe('tick');
    expect((prev as { t: number }).t).toBe(59);
  });

  it('recomputes the hash chain and the footer fingerprint', async () => {
    const res = await verifyChain(replay);
    expect(res.ok).toBe(true);
    expect(res.fingerprint).toBe(replay.footer?.fingerprint);
  });

  it('detects a tampered record (negative case)', async () => {
    const lines = text.split('\n');
    const i = lines.findIndex((l) => l.includes('"t":1200,') && l.startsWith('{"type":"tick"'));
    const tampered = (lines[i] as string).replace('"mv":[]', '"mv":[424242]').replace('"mv":[', '"mv":[424242,');
    expect(tampered).not.toBe(lines[i]);
    lines[i] = tampered;
    const res = await verifyChain(parseReplay(lines.join('\n')));
    expect(res.ok).toBe(false);
    expect(res.failedAt).toBe(1200);
  });

  it('detects a wrong footer fingerprint', async () => {
    const bad = text.replace(/"fingerprint":"[0-9a-f]{64}"/, `"fingerprint":"${'0'.repeat(64)}"`);
    const res = await verifyChain(parseReplay(bad));
    expect(res.ok).toBe(false);
    expect(res.reason).toMatch(/fingerprint/);
  });
});

// Audit finding IN-02: in fbr/0.1 the footer was outside the hash chain, so its status and counts could be edited
// without recomputing anything and the check still passed. cbr/0.2 seals the footer.
describe('footer seal (cbr/0.2)', () => {
  const replay = parseReplay(text);
  const lines = text.trimEnd().split('\n');
  const footerLine = lines.at(-1) as string;
  const withFooter = (edit: (footer: any) => void) => {
    const footer = JSON.parse(footerLine);
    edit(footer);
    return [...lines.slice(0, -1), JSON.stringify(footer)].join('\n') + '\n';
  };

  it('is the chain step applied to the footer without its seal', async () => {
    const { seal, ...body } = replay.footer!;
    expect(seal).toMatch(/^[0-9a-f]{64}$/);
    expect(seal).toBe(await chainHash(replay.footer!.fingerprint, body));
    expect(seal).toBe(await footerSeal(replay.footer!));
    expect(seal).not.toBe(replay.footer!.fingerprint);
  });

  it('leaves the fingerprint as the last chained h', async () => {
    const last = replay.records.at(-2) as { h: string };
    expect(replay.footer!.fingerprint).toBe(last.h);
    expect((await verifyChain(replay)).fingerprint).toBe(last.h);
  });

  it.each([
    ['status', (f: any) => { f.status = 'CONTROLLER_CRASH'; }],
    ['blame', (f: any) => { f.status = 'EVAL_INFRA_ERROR'; }],
    ['a counter', (f: any) => { f.engine_metrics.on_time += 1; }],
    ['an added counter', (f: any) => { f.engine_metrics.bonus = 7; }],
  ])('fails the check when %s is edited and nothing is recomputed', async (_name, edit) => {
    const res = await verifyChain(parseReplay(withFooter(edit)));
    expect(res.ok).toBe(false);
    expect(res.verdict).toBe('failed');
    expect(res.reason).toMatch(/footer seal does not recompute/);
  });

  it('fails the check for a seal that is another valid hash', async () => {
    const res = await verifyChain(parseReplay(withFooter((f) => { f.seal = f.fingerprint; })));
    expect(res.ok).toBe(false);
    expect(res.reason).toMatch(/seal/);
  });

  it('refuses a footer without a seal, and one whose seal is not a hash', () => {
    expect(() => parseReplay(withFooter((f) => { delete f.seal; }))).toThrow(ReplayParseError);
    expect(() => parseReplay(withFooter((f) => { f.seal = 'not-a-hash'; }))).toThrow(ReplayParseError);
    expect(() => parseReplay(withFooter((f) => { f.seal = null; }))).toThrow(ReplayParseError);
  });

  it('fails closed if a footer without a seal ever reaches the check', async () => {
    const copy = { ...replay, footer: { ...replay.footer! } } as any;
    delete copy.footer.seal;
    const res = await verifyChain(copy);
    expect(res.ok).toBe(false);
    expect(res.reason).toBe('footer has no seal');
  });
});

describe('parseReplay structural errors', () => {
  it('rejects a missing header', () => {
    expect(() => parseReplay('{"type":"tick","t":0}\n')).toThrow(ReplayParseError);
  });
  it('rejects an unsupported format', () => {
    expect(() => parseReplay('{"type":"header","format":"cbr/9.9"}\n')).toThrow(/unsupported replay format/);
  });
  it('refuses the older format by name, with what to do about it', () => {
    expect(OLDER_REPLAY_FORMATS).toEqual(['fbr/0.1']);
    const old = text.replace('"format":"cbr/0.2"', '"format":"fbr/0.1"');
    expect(old).not.toBe(text);
    expect(() => parseReplay(old)).toThrow(/older replay format fbr\/0\.1: this viewer reads cbr\/0\.2 only/);
    expect(() => parseReplay(old)).toThrow(/record the run again/);
    expect(() => parseReplay(old)).not.toThrow(/unsupported/);
  });
  it('rejects out-of-order ticks', () => {
    const lines = text.split('\n');
    const removed = lines.filter((l) => !l.startsWith('{"type":"tick","t":5,'));
    expect(() => parseReplay(removed.join('\n'))).toThrow(/expected tick 5/);
  });
  it('rejects invalid JSON with the line number', () => {
    const lines = text.split('\n');
    lines[3] = '{not json';
    expect(() => parseReplay(lines.join('\n'))).toThrow(/line 4/);
  });
});

describe('decodeReplayBytes', () => {
  it('gunzips with DecompressionStream and passes plain text through', async () => {
    const plain = new TextEncoder().encode(text);
    expect(await decodeReplayBytes(plain)).toBe(text);
    const gz = new Uint8Array(gzipSync(Buffer.from(text, 'utf8')));
    expect(await decodeReplayBytes(gz)).toBe(text);
  });
});
