import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { chmodSync, copyFileSync, existsSync, mkdirSync, readFileSync, rmSync, statSync, symlinkSync, utimesSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';
import { afterEach, describe, expect, it } from 'vitest';
import { tempDir } from './replay/test-util';
// @ts-expect-error plain ES module without types (tests are not type-checked)
import * as gaps from '../e2e/shell-gaps.mjs';

// tools/score-engine-replays.py end to end, against a fake validator in a throwaway git checkout (so the real
// validator, the real scenarios and the viewer's own replays are not involved).
const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../tools/score-engine-replays.py');
const cleanEnv: NodeJS.ProcessEnv = { ...process.env, GIT_CONFIG_NOSYSTEM: '1' };
for (const name of ['PYTHONDONTWRITEBYTECODE', 'PYTHONPYCACHEPREFIX', 'PYTHONPATH', 'PYTHONHOME']) delete cleanEnv[name];

const MAIN = `import gzip, json, sys
import cb_validator
with gzip.open(sys.argv[2], 'rt') as stream:
    footer = json.loads([line for line in stream.read().split('\\n') if line][-1])
print(json.dumps({'fingerprint': footer['fingerprint'], 'success': True, 'failed_objectives': [], 'validator_errors': [], 'status': 'OK', 'api_errors': {'ran': cb_validator.VALUE}}))
`;

const dirs: string[] = [];
afterEach(() => {
  for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true });
});

function run(command: string, args: string[], options: { cwd?: string; env?: NodeJS.ProcessEnv } = {}) {
  return spawnSync(command, args, { encoding: 'utf8', cwd: options.cwd, env: options.env ?? cleanEnv });
}

/** A viewer-like tree holding a copy of the tool, one fake engine replay, a scenario and a fake validator checkout. */
function world() {
  const base = tempDir('cb-score-tool-');
  dirs.push(base);
  const env = { ...cleanEnv, TMPDIR: path.dirname(base) };
  const viewer = path.join(base, 'viewer');
  const repo = path.join(base, 'repo');
  const src = path.join(repo, 'packages', 'cb-validator', 'src');
  const pkg = path.join(src, 'cb_validator');
  for (const dir of [path.join(viewer, 'tools'), path.join(viewer, 'public', 'demo'), path.join(viewer, 'test-fixtures'), path.join(base, 'scenarios'), pkg]) mkdirSync(dir, { recursive: true });
  copyFileSync(tool, path.join(viewer, 'tools', 'score-engine-replays.py'));
  writeFileSync(path.join(viewer, 'public', 'demo', 'index.json'), JSON.stringify({ replays: [{ file: 'engine-fake.cbr.jsonl.gz' }] }));
  const scenario = '{"horizon":10,"id":"S-fake-001"}'; // canonical JSON: sorted keys, no spaces
  writeFileSync(path.join(base, 'scenarios', 'fake-001.json'), scenario);
  const header = { type: 'header', scenario_id: 'S-fake-001', scenario_sha256: createHash('sha256').update(scenario).digest('hex') };
  const footer = { type: 'footer', fingerprint: 'ab'.repeat(32), ticks: 0, status: 'OK' };
  writeFileSync(path.join(viewer, 'public', 'demo', 'engine-fake.cbr.jsonl.gz'), gzipSync([header, footer].map((r) => JSON.stringify(r)).join('\n') + '\n'));

  // The fake validator: version OLD is compiled into a bytecode cache, then replaced by equal-length NEW source with the
  // same mtime, so Python still believes the cache is current (the hazard: `python -B` reads existing caches).
  const init = path.join(pkg, '__init__.py');
  writeFileSync(init, "VALUE = 'old'\n");
  writeFileSync(path.join(pkg, '__main__.py'), MAIN);
  expect(run('python3', ['-c', 'import cb_validator'], { env: { ...env, PYTHONPATH: src } }).status).toBe(0);
  const before = statSync(init);
  writeFileSync(init, "VALUE = 'new'\n");
  utimesSync(init, before.atime, before.mtime);
  writeFileSync(path.join(repo, '.gitignore'), '__pycache__/\n*.pyc\n');
  const git = (...args: string[]) => run('git', ['-C', repo, '-c', 'user.name=test', '-c', 'user.email=test@example.com', '-c', 'commit.gpgsign=false', ...args], { env });
  git('init', '-q');
  git('add', '-A');
  expect(git('commit', '-q', '-m', 'fake validator').status).toBe(0);

  const out = path.join(base, 'out.json');
  const score = () => run('python3', ['-I', path.join(viewer, 'tools', 'score-engine-replays.py'), 'python3', path.join(base, 'scenarios'), out], { env: { ...env, PYTHONPATH: src } });
  return { env, src, pkg, init, out, git, score, base, scenario };
}

describe('tools/score-engine-replays.py scores the source it digests, from an isolated copy', () => {
  it('finds the exact historical scenario hash when the current day has the same ID', () => {
    const w = world();
    const archive = path.join(w.base, 'retired', 'practice-old');
    mkdirSync(archive, { recursive: true });
    writeFileSync(path.join(archive, 'fake-001.json'), w.scenario);
    writeFileSync(path.join(w.base, 'scenarios', 'fake-001.json'), '{"horizon":20,"id":"S-fake-001"}');
    const done = w.score();
    expect(done.status, done.stderr).toBe(0);
    expect(JSON.parse(readFileSync(w.out, 'utf8')).replays['engine-fake.cbr.jsonl.gz'].result.success).toBe(true);
  });

  it('refuses a matching ID when neither current nor historical content matches the replay', () => {
    const w = world();
    writeFileSync(path.join(w.base, 'scenarios', 'fake-001.json'), '{"horizon":20,"id":"S-fake-001"}');
    const done = w.score();
    expect(done.status).not.toBe(0);
    expect(done.stderr).toMatch(/no exact canonical SHA-256 match/);
    expect(existsSync(w.out)).toBe(false);
  });

  it('does not run a stale bytecode cache planted next to the source', () => {
    const w = world();
    // Control: the planted cache is live. Plain `python -B` runs the OLD code although the source on disk says NEW.
    const control = run('python3', ['-B', '-c', 'import cb_validator; print(cb_validator.VALUE)'], { env: { ...w.env, PYTHONPATH: w.src } });
    expect(control.stdout.trim()).toBe('old');
    const done = w.score();
    expect(done.status, done.stderr).toBe(0);
    const pins = JSON.parse(readFileSync(w.out, 'utf8'));
    expect(pins.replays['engine-fake.cbr.jsonl.gz'].result.api_errors).toEqual({ ran: 'new' });
    expect(pins.validator.source_digest).toBe(gaps.sourceDigest(w.pkg));
    expect(pins.validator.uncommitted_changes).toBe(false);
    expect(pins.validator.git_tree).toBe(w.git('rev-parse', 'HEAD:packages/cb-validator/src/cb_validator').stdout.trim());
    // The tool left the planted cache untouched: it writes no bytecode into the validator tree either.
    expect(run('python3', ['-B', '-c', 'import cb_validator; print(cb_validator.VALUE)'], { env: { ...w.env, PYTHONPATH: w.src } }).stdout.trim()).toBe('old');
  });

  it('refuses to pin from a modified checkout, an untracked file or a symlink, and writes nothing', () => {
    const modified = world();
    writeFileSync(modified.init, "VALUE = 'xxx'\n");
    let done = modified.score();
    expect(done.status).not.toBe(0);
    expect(done.stderr).toMatch(/refusing to pin/);
    expect(existsSync(modified.out)).toBe(false);

    const untracked = world();
    writeFileSync(path.join(untracked.pkg, 'extra.py'), 'X = 1\n');
    done = untracked.score();
    expect(done.status).not.toBe(0);
    expect(done.stderr).toMatch(/refusing to pin/);
    expect(existsSync(untracked.out)).toBe(false);

    const moded = world();
    expect(moded.git('config', 'core.filemode', 'false').status).toBe(0);
    chmodSync(moded.init, 0o755);
    done = moded.score();
    expect(done.status).not.toBe(0);
    expect(done.stderr).toMatch(/refusing to pin/);
    expect(existsSync(moded.out)).toBe(false);

    const linked = world();
    symlinkSync('__init__.py', path.join(linked.pkg, 'alias.py'));
    linked.git('add', '-A');
    linked.git('commit', '-q', '-m', 'symlink');
    done = linked.score();
    expect(done.status).not.toBe(0);
    expect(done.stderr).toMatch(/symlink/);
    expect(existsSync(linked.out)).toBe(false);
  });
});
