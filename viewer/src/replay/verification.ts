/**
 * What integrity verification concluded about a replay that was refused.
 *
 * The worker states this from the verification results themselves, and the top-bar badge renders only this. It must
 * never be inferred from the refusal message: a replay chooses the text of its own parse errors (a header whose
 * "format" is "integrity: FAILED at tick 700 (hash chain): bogus" is rejected before any check runs).
 */
import type { ChainResult } from './parse';
import type { KeyframeVerification } from './reconstruct';

export type VerificationOutcome =
  /** A check ran and found a mismatch. `tick` is null when the check cannot name one. */
  | { verdict: 'failed'; check: 'hash chain' | 'keyframe'; tick: number | null }
  /** The replay ends before its footer: nothing can be concluded about the rest. */
  | { verdict: 'incomplete' }
  /** Chain and keyframes verified; the replay was refused for another reason (it could not be indexed or shown). */
  | { verdict: 'verified' }
  /** Refused before any check: a refused link, an HTTP error, unreadable or unsupported content, a limit, a deadline. */
  | { verdict: 'not run' };

export const NOT_RUN: VerificationOutcome = { verdict: 'not run' };
export const VERIFIED: VerificationOutcome = { verdict: 'verified' };
export const INCOMPLETE: VerificationOutcome = { verdict: 'incomplete' };

export function chainOutcome(chain: ChainResult): VerificationOutcome {
  return chain.verdict === 'incomplete' ? INCOMPLETE : { verdict: 'failed', check: 'hash chain', tick: chain.failedAt ?? null };
}

export function keyframeOutcome(keyframes: KeyframeVerification): VerificationOutcome {
  return { verdict: 'failed', check: 'keyframe', tick: keyframes.firstMismatch ?? null };
}

/** A refusal whose cause is a verification result; carries the outcome next to the human-readable message. */
export class VerificationFailure extends Error {
  override name = 'VerificationFailure';
  constructor(message: string, readonly outcome: VerificationOutcome) {
    super(message);
  }
}
