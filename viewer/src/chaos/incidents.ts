/**
 * CHAOS mode (just for fun, not part of the benchmark): the incident catalogue and its ticker lines.
 * The tone is a mock-serious operations log. Pure text, no React or three.js.
 */
import type { Rng } from './rng';

export const INCIDENT_KINDS = [
  'reverse',
  'turbo',
  'spasm',
  'cannon',
  'jam',
  'lowGravity',
  'robot',
  'earthquake',
  'wind',
  'trampoline',
  'magnet',
  'sneeze',
] as const;
export type IncidentKind = (typeof INCIDENT_KINDS)[number];

/** How long each incident lasts, in simulated seconds (0: it happens in one go). */
export const INCIDENT_SECONDS: Record<IncidentKind, number> = {
  reverse: 6,
  turbo: 6,
  spasm: 5,
  cannon: 3.5,
  jam: 6,
  lowGravity: 6,
  robot: 5,
  earthquake: 4,
  wind: 5,
  trampoline: 6,
  magnet: 4,
  sneeze: 0,
};

const pick = (rng: Rng, lines: readonly string[]): string => lines[Math.floor(rng() * lines.length) % lines.length] as string;

/** The ticker line announcing an incident; `what` names its target (a belt, a diverter or a dock), if any. */
export function incidentLine(kind: IncidentKind, what: string, rng: Rng): string {
  switch (kind) {
    case 'reverse':
      return what === 'all'
        ? pick(rng, ['Every belt reversed on request. Nobody asked why.', 'All belts now run backwards. Operations calls this a review of the flow.'])
        : pick(rng, [`Belt ${what} now runs in reverse. A ticket has been opened.`, `Belt ${what} has reconsidered its direction.`]);
    case 'turbo':
      return pick(rng, [`Belt ${what} at 500% speed. Throughput is technically up.`, `Belt ${what} motor set to "ambitious".`]);
    case 'spasm':
      return pick(rng, [`Diverter ${what} paddle reports feeling expressive.`, `Diverter ${what} is batting parcels across the hall. Under review.`]);
    case 'cannon':
      return pick(rng, [`${what} reclassified as a parcel cannon. Stand clear.`, `${what} is shipping parcels by air. Unscheduled.`]);
    case 'jam':
      return pick(rng, [`Jam forming on belt ${what}. Engineering expects it to clear itself.`, `Belt ${what} gate stuck shut. Parcels are queueing politely, for now.`]);
    case 'lowGravity':
      return pick(rng, ['Gravity reduced to 15% for unscheduled maintenance.', 'Local gravity is out of office until further notice.']);
    case 'robot':
      return pick(rng, [`Maintenance robot dispatched to tidy belt ${what}.`, `Cleaning robot sweeping belt ${what}. It is very thorough.`]);
    case 'earthquake':
      return pick(rng, ['Seismic event in the hall. Parcels advised to hold on.', 'Earthquake. The floor plan is now a suggestion.']);
    case 'wind':
      return pick(rng, ['Roof fans stuck on HURRICANE.', 'Ventilation upgraded to gale force without approval.']);
    case 'trampoline':
      return pick(rng, ['Floor resurfaced with an experimental bouncy compound.', 'Floor elasticity out of tolerance. Very out.']);
    case 'magnet':
      return pick(rng, ['Lost-and-found magnet switched on. It finds everything.', 'Overhead magnet engaged. Nobody knows who installed it.']);
    case 'sneeze':
      return pick(rng, [`Belt ${what} sneezed.`, `Belt ${what} hiccup. Parcels briefly airborne.`]);
  }
}

/** The line when a jam finally lets go. */
export const jamBurstLine = (belt: string): string => `Jam on belt ${belt} has cleared itself, energetically.`;
