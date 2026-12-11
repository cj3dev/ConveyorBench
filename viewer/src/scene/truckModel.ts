/**
 * The low-poly delivery truck parked at each bay, as data for two instanced meshes: boxes and wheels. Metres from the
 * bay's origin on the floor; the cab faces -z (away from the plant, the way a departing truck drives) and the cargo
 * doors face the dock at +z. Wheels are unit cylinders laid on their side: `s` is [diameter, width, diameter] and the
 * axle runs along x.
 */
import type { Vec3 } from './layoutGeometry';

export interface TruckPiece {
  p: Vec3;
  s: Vec3;
  color: string;
  /** A lamp: drawn unlit, so it reads on a front the scene's main light does not reach. */
  lamp?: boolean;
}

const CAB = '#528d9c';
const CAB_DARK = '#3d6f7c';
const GLASS = '#15303b';
const BODY = '#b9c4c7';
const BODY_TRIM = '#8f9ca0';
const DARK = '#232b31';
const CHROME = '#a9b8bd';
const LAMP = '#fff4cf';
const AMBER = '#ffa63d';
const TAIL = '#d0463b';

const pair = (x: number, make: (x: number) => TruckPiece): TruckPiece[] => [make(-x), make(x)];

const FRONT_AXLE = -3.0;
const REAR_AXLE = 1.45;
const WHEEL = 0.9;

export const TRUCK_BOXES: readonly TruckPiece[] = [
  // Chassis rails under everything, and side guards between the axles.
  { p: [0, 0.36, -0.8], s: [1.9, 0.2, 6.2], color: DARK },
  ...pair(1.3, (x) => ({ p: [x, 0.62, -0.75], s: [0.05, 0.08, 2.9], color: BODY_TRIM })),
  // Cargo box: body above the wheels, roof cap, bottom rail, a stripe along each side.
  { p: [0, 1.8, 0.05], s: [2.8, 1.7, 4.5], color: BODY },
  { p: [0, 2.68, 0.05], s: [2.84, 0.06, 4.54], color: '#d4ddda' },
  { p: [0, 0.98, 0.05], s: [2.86, 0.1, 4.56], color: BODY_TRIM },
  ...pair(1.405, (x) => ({ p: [x, 1.35, 0.05], s: [0.02, 0.22, 4.3], color: CAB })),
  // Rear: door frame, two doors with a seam, handles, the underrun bar with tail lights, mud flaps.
  { p: [0, 1.8, 2.31], s: [2.84, 1.74, 0.04], color: BODY_TRIM },
  ...pair(0.68, (x) => ({ p: [x, 1.8, 2.335], s: [1.3, 1.6, 0.03], color: '#c6d0d3' })),
  ...pair(0.12, (x) => ({ p: [x, 1.6, 2.36], s: [0.05, 0.55, 0.03], color: '#5f6b70' })),
  { p: [0, 0.7, 2.32], s: [2.6, 0.16, 0.12], color: DARK },
  ...pair(1.15, (x) => ({ p: [x, 0.84, 2.35], s: [0.3, 0.12, 0.05], color: TAIL, lamp: true })),
  ...pair(1.3, (x) => ({ p: [x, 0.45, 2.02], s: [0.42, 0.5, 0.03], color: '#1a1f24' })),
  // Cab: a narrow skirt between the front wheels, the wide body above them, the upper cab set back behind a hood line.
  { p: [0, 0.73, -3.05], s: [2.2, 0.56, 1.6], color: CAB_DARK },
  { p: [0, 1.33, -3.05], s: [2.7, 0.66, 1.6], color: CAB },
  { p: [0, 2.05, -2.97], s: [2.62, 0.8, 1.44], color: CAB },
  // Cab front: split windscreen, sun visor with marker lamps, grille with bars, headlamps and indicators.
  ...pair(0.6, (x) => ({ p: [x, 2.05, -3.705], s: [1.12, 0.6, 0.03], color: GLASS })),
  { p: [0, 2.43, -3.76], s: [2.5, 0.07, 0.18], color: CAB_DARK },
  ...[-0.5, 0, 0.5].map((x): TruckPiece => ({ p: [x, 2.48, -3.72], s: [0.16, 0.05, 0.06], color: AMBER, lamp: true })),
  { p: [0, 1.28, -3.865], s: [1.4, 0.5, 0.03], color: '#1b2830' },
  ...[1.12, 1.28, 1.44].map((y): TruckPiece => ({ p: [0, y, -3.882], s: [1.32, 0.05, 0.02], color: CHROME })),
  ...pair(1.0, (x) => ({ p: [x, 1.3, -3.865], s: [0.4, 0.26, 0.04], color: LAMP, lamp: true })),
  ...pair(1.28, (x) => ({ p: [x, 1.3, -3.865], s: [0.12, 0.2, 0.04], color: AMBER, lamp: true })),
  // Bumper, valance and number plate.
  { p: [0, 0.68, -3.93], s: [2.84, 0.28, 0.2], color: '#c9d3d6' },
  { p: [0, 0.48, -3.9], s: [2.4, 0.12, 0.12], color: DARK },
  { p: [0, 0.7, -4.04], s: [0.55, 0.16, 0.02], color: '#e9ecd8' },
  // Cab sides: windows, door handles, steps, mirrors on arms.
  ...pair(1.316, (x) => ({ p: [x, 2.05, -3.05], s: [0.03, 0.52, 0.8], color: GLASS })),
  ...pair(1.36, (x) => ({ p: [x, 1.5, -2.7], s: [0.03, 0.06, 0.25], color: '#2b4a54' })),
  ...pair(1.25, (x) => ({ p: [x, 0.62, -2.35], s: [0.3, 0.06, 0.2], color: DARK })),
  ...pair(1.5, (x) => ({ p: [x, 2.0, -3.45], s: [0.36, 0.04, 0.04], color: DARK })),
  ...pair(1.72, (x) => ({ p: [x, 1.88, -3.45], s: [0.07, 0.42, 0.22], color: DARK })),
  // Cab roof cap.
  { p: [0, 2.47, -2.97], s: [2.5, 0.05, 1.3], color: '#6a9eab' },
  // Fenders over the wheels.
  ...[FRONT_AXLE, REAR_AXLE].flatMap((z) => pair(1.3, (x) => ({ p: [x, WHEEL + 0.06, z], s: [0.42, 0.06, 1.05], color: DARK }))),
];

export const TRUCK_WHEELS: readonly TruckPiece[] = [FRONT_AXLE, REAR_AXLE].flatMap((z) =>
  [-1.3, 1.3].flatMap((x): TruckPiece[] => [
    { p: [x, WHEEL / 2, z], s: [WHEEL, 0.38, WHEEL], color: '#15191d' }, // tyre
    { p: [x, WHEEL / 2, z], s: [0.46, 0.4, 0.46], color: '#8d989d' }, // hub, a little proud of the tyre
    { p: [x, WHEEL / 2, z], s: [0.16, 0.42, 0.16], color: '#2b3238' }, // axle cap
  ]),
);
