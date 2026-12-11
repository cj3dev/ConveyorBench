import { readFileSync } from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { buildIndex } from './derive';
import { parseReplay } from './parse';
import { fixturesDir } from './test-util';

// Engine replay of the safe_static baseline on dev-nominal-001 (2026-10-22). Expected numbers
// come from the independent official scorer: cb_validator.score.score_file(...) -> success True,
// eligible {EXPRESS: 415, STANDARD: 1341}, on_time {EXPRESS: 415, STANDARD: 1341}, undelivered 0.
describe('viewer summary agrees with the official scorer on an engine replay', () => {
  const text = gunzipSync(readFileSync(path.join(fixturesDir, 'engine-dev-nominal-001-safe_static.cbr.jsonl.gz'))).toString('utf8');
  const replay = parseReplay(text);
  const summary = buildIndex(replay).summary;

  it('counts on-time parcels over eligible parcels only (never above 100 %)', () => {
    expect(summary.eligible).toEqual({ EXPRESS: 415, STANDARD: 1341 });
    expect(summary.onTime).toEqual({ EXPRESS: 415, STANDARD: 1341 });
    expect(summary.success).toBe(true);
  });
});
