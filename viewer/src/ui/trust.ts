/**
 * What the trust badge says, as data: one state, one mark, one set of words, decided in one place from what the
 * worker's checks and the comparison with the gallery's record concluded. The components only draw it.
 *
 * The rules (audit IN-01, IN-02):
 *  - The checks the worker runs (hash chain, keyframes) compare a file with itself. The chain has no key, so a file that
 *    passes is "self-consistent" and nothing more: anyone can edit a replay and seal it again. The closing record's
 *    status is not covered by the chain at all. No word here says "verified", "authentic" or "not altered".
 *  - The only positive state is `matches-record`: checks passed AND the fetched bytes are exactly the ones the gallery's
 *    own list records. It is the last branch of a chain of conditions, never a default: every missing, failed, skipped
 *    or unknown input lands in a neutral or failing state.
 *  - The words never come from the refusal message: a replay chooses the text of its own parse errors.
 */
import type { RecordCheck } from '../record';
import type { ChainResult } from '../replay/parse';
import type { KeyframeVerification } from '../replay/reconstruct';
import { NOT_RUN, type VerificationOutcome } from '../replay/verification';
import { STR } from '../story/strings';

export type TrustState = 'pending' | 'self-consistent' | 'matches-record' | 'record-mismatch' | 'inconsistent' | 'incomplete' | 'not-checked';
/** The drawing beside the words (`Icons.tsx`): `shield` is the check inside a shield. */
export type TrustMark = 'pending' | 'info' | 'shield' | 'shield-off' | 'broken' | 'warn' | 'unchecked';
/** The badge's colour: `ok` (green) belongs to `matches-record` alone. */
export type TrustTone = 'pending' | 'neutral' | 'ok' | 'fail';

export interface TrustBadge {
  state: TrustState;
  mark: TrustMark;
  tone: TrustTone;
  /** Whether the file's own checks passed (`data-ok`): says nothing about where the file comes from. */
  consistent: 'true' | 'false' | 'pending';
  /** The simple screen's badge: its word, and for a self-consistent file what it was (not) compared with. */
  word: string;
  note: string | null;
  /** The plain sentence of the hover. */
  hint: string;
  /** The expert screen's badge text: short, because the expert top bar shares one line with the run's identity. */
  text: string;
  /** The expert badge's hover: the fingerprint, the failing check's reason or the refusal message (shown as data). */
  detail: string;
}

export interface TrustInput {
  phase: 'idle' | 'loading' | 'ready' | 'error';
  integrity: { chain: ChainResult | null; keyframes: KeyframeVerification | null };
  refusal: VerificationOutcome | null;
  error: string | null;
  record: RecordCheck | null | undefined;
}

const B = STR.badge;
/** The expert badge's words for what a self-consistent file was compared with; the full sentence is in the hover. */
const COMPARED = { pending: 'not compared', local: 'local file', 'not-gallery': 'not a gallery file', unavailable: 'no gallery record' } as const;

const pending = (): TrustBadge => ({
  state: 'pending', mark: 'pending', tone: 'pending', consistent: 'pending', word: B.pending.word, note: null, hint: B.pending.hint,
  text: 'integrity: checking…', detail: 'The hash chain and every keyframe are recomputed in a worker before the replay is shown.',
});
const inconsistent = (check: string, tick: number | null | undefined, detail: string): TrustBadge => ({
  state: 'inconsistent', mark: 'broken', tone: 'fail', consistent: 'false', word: B.inconsistent.word, note: null, hint: B.inconsistent.hint,
  text: `integrity: FAILED at tick ${tick ?? '?'} (${check})`, detail,
});
const incomplete = (detail: string): TrustBadge => ({
  state: 'incomplete', mark: 'warn', tone: 'fail', consistent: 'false', word: B.incomplete.word, note: null, hint: B.incomplete.hint,
  text: 'integrity: incomplete — replay refused', detail,
});

export function trustBadge(s: TrustInput): TrustBadge {
  if (s.phase === 'error') {
    const outcome = s.refusal ?? NOT_RUN;
    const detail = s.error ?? 'Replay refused';
    if (outcome.verdict === 'failed') return inconsistent(outcome.check, outcome.tick, detail);
    if (outcome.verdict === 'incomplete') return incomplete(detail);
    if (outcome.verdict === 'verified') {
      // The file passed its own checks and could not be shown: still only self-consistent, and nothing was compared.
      return {
        state: 'self-consistent', mark: 'info', tone: 'neutral', consistent: 'false', word: B.selfConsistent.word, note: B.cannotShow,
        hint: `${B.selfConsistent.hint} ${B.cannotShow}`, text: 'integrity: self-consistent — replay refused', detail,
      };
    }
    return {
      state: 'not-checked', mark: 'unchecked', tone: 'fail', consistent: 'false', word: B.notChecked.word, note: null, hint: B.notChecked.hint,
      text: 'integrity: not checked — replay refused', detail,
    };
  }
  if (s.phase !== 'ready') return pending();
  const { chain, keyframes } = s.integrity;
  if (!chain || !keyframes) return pending(); // shown without results: nothing can be said yet
  if (chain.ok !== true) return chain.verdict === 'incomplete' ? incomplete(chain.reason ?? '') : inconsistent('hash chain', chain.failedAt, chain.reason ?? '');
  if (keyframes.ok !== true) return inconsistent('keyframe', keyframes.firstMismatch, keyframes.reason ?? '');

  const checks = `self-consistent (${keyframes.checked} keyframes)`;
  const checked = `(${keyframes.checked} keyframes)`;
  const warnings = keyframes.warnings?.length ? `; ${keyframes.warnings.length} reconstruction warnings` : '';
  const fingerprint = `fingerprint ${String(chain.fingerprint).slice(0, 16)}…${warnings}`;
  const record = s.record ?? { state: 'pending' as const };
  if (record.state === 'mismatch') {
    return {
      state: 'record-mismatch', mark: 'shield-off', tone: 'fail', consistent: 'true', word: B.mismatch.word, note: null, hint: B.mismatch.hint,
      text: 'DOES NOT MATCH the gallery record', detail: `${B.mismatch.hint} The file's own records agree with each other ${checked}. ${fingerprint}`,
    };
  }
  if (record.state !== 'match') {
    const compared = Object.hasOwn(B.note, record.state) ? record.state : 'pending';
    const note = B.note[compared];
    return {
      state: 'self-consistent', mark: 'info', tone: 'neutral', consistent: 'true', word: B.selfConsistent.word, note,
      hint: `${note}. ${B.selfConsistent.hint}`, text: `${checks} · ${COMPARED[compared]}`, detail: `${note}. ${B.selfConsistent.hint} Hash chain ok. ${fingerprint}`,
    };
  }
  return {
    state: 'matches-record', mark: 'shield', tone: 'ok', consistent: 'true', word: B.matches.word, note: null, hint: B.matches.hint,
    text: `matches the gallery record ${checked}`, detail: `${B.matches.hint} The file's own records agree with each other (hash chain ok). ${fingerprint}`,
  };
}

/** The gallery entry that vouches for what the loaded replay says about itself, or null: only a shown replay whose bytes match. */
export function vouchingEntry(s: TrustInput): Extract<RecordCheck, { state: 'match' }>['entry'] | null {
  return trustBadge(s).state === 'matches-record' && s.record?.state === 'match' ? s.record.entry : null;
}
