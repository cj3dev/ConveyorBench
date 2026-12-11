/** Plain names for the parts of the plant, from the replay header's layout. */
import type { Destination, Id, Layout, Node } from '../replay/model';

export function ordinal(n: number): string {
  const r = n % 100;
  const suffix = r >= 11 && r <= 13 ? 'th' : n % 10 === 1 ? 'st' : n % 10 === 2 ? 'nd' : n % 10 === 3 ? 'rd' : 'th';
  return `${n}${suffix}`;
}

/** Capitalise the first letter of a sentence. */
export const cap = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1);

export interface PlantNames {
  /** Where a parcel is: "belt SMain0"; a belt in a restricted area is called by the area's name: "the Staff canteen bridge". */
  belt(id: Id): string;
  /** The belt itself, as the subject of a breakdown or a repair: "belt SMain0", "belt feed_D05 (Mezzanine ramps)". */
  beltPart(id: Id): string;
  /** The restricted area a belt is in ("Staff canteen bridge"), or null for an ordinary belt. */
  restrictedArea(id: Id): string | null;
  /** "switch DV1", "junction M0", "dock IN1", "chute C06", "belt joint P1"; a belt id gives its belt name. */
  node(id: Id): string;
  dock(id: Id): string;
  chute(id: Id): string;
  /** "the 2nd truck to D04". */
  truck(dest: Id, index: number): string;
  /** The destination a chute serves, or null. */
  destOfChute(id: Id): Id | null;
  /** The first chute serving a destination (where its trucks load), or null. */
  chuteOf(dest: Id): Id | null;
}

export function plantNames(layout: Layout, destinations: readonly Destination[]): PlantNames {
  const zones = new Map(layout.zones.map((z) => [z.id, z]));
  const nodes = new Map<Id, Node>(layout.nodes.map((n) => [n.id, n]));
  const segments = new Map(layout.segments.map((s) => [s.id, s]));
  const chuteDest = new Map<Id, Id>();
  for (const n of layout.nodes) if (n.kind === 'CHUTE') chuteDest.set(n.id, n.dest);
  const firstChute = new Map<Id, Id>(destinations.map((d) => [d.id, d.chutes[0]]));
  const restrictedArea = (id: Id): string | null => {
    const seg = segments.get(id);
    if (!seg) return null;
    const zone = zones.get(seg.zone);
    return zone && (seg.tags.length > 0 || zone.tags.length > 0) ? zone.name : null;
  };
  const belt = (id: Id): string => {
    const area = restrictedArea(id);
    return area ? `the ${area}` : `belt ${id}`;
  };
  const beltPart = (id: Id): string => {
    const area = restrictedArea(id);
    return area ? `belt ${id} (${area})` : `belt ${id}`;
  };
  const node = (id: Id): string => {
    const n = nodes.get(id);
    if (!n) return segments.has(id) ? belt(id) : id;
    switch (n.kind) {
      case 'DIVERT':
        return `switch ${id}`;
      case 'MERGE':
        return `junction ${id}`;
      case 'INDUCT':
        return `dock ${id}`;
      case 'CHUTE':
        return `chute ${id}`;
      default:
        return `belt joint ${id}`;
    }
  };
  return {
    belt,
    beltPart,
    restrictedArea,
    node,
    dock: (id) => `dock ${id}`,
    chute: (id) => `chute ${id}`,
    truck: (dest, index) => `the ${ordinal(index + 1)} truck to ${dest}`,
    destOfChute: (id) => chuteDest.get(id) ?? null,
    chuteOf: (dest) => firstChute.get(dest) ?? null,
  };
}
