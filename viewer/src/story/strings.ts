/**
 * Every fixed string of the simple screen, in plain words. The simple components render these and the sentences the
 * other story modules compose; they carry no English of their own (`strings.test.ts` checks them for stray text).
 */
const secondsPerMinuteAt = (speed: number): string => {
  if (speed === 1) return 'a minute';
  const s = Math.max(1, Math.round(60 / speed));
  return `${s} second${s === 1 ? '' : 's'}`;
};

export const STR = {
  playedBy: 'Played by',
  openFile: 'Open file',
  gallery: 'Gallery',
  expertView: 'Expert view',
  simpleView: 'Simple view',
  keyMoments: 'Key moments',
  shiftResults: 'Shift results',
  allGoals: 'All 6 goals',
  highlights: 'Highlights',
  hideDetails: 'Hide results and key moments',
  showDetails: 'Show results and key moments',
  loading: 'Opening the run…',
  cannotOpen: 'This run could not be opened',
  nothingOpen: 'No run open',
  fromThisComputer: 'Opened from this computer: a file has no link to share.',
  /** A name or an id that only the file itself vouches for: shown raw, and marked. */
  asStated: (what: string) => `${what} (as stated in the file)`,
  /** The split of a day whose id only the file vouches for, inside the title's brackets. */
  splitAsStated: (split: string) => `${split}, as stated in the file`,
  /** The hover of "Played by" for a run that matches the gallery's record. */
  controllerNameHint: (name: string) => `The program's name in the replay: ${name}`,
  /** The hover of "Played by" for every other run. */
  selfDeclaredHint: 'This name is what the file says about itself. Nothing here confirms who made the file or which program played.',
  scenarioHint: (id: string) => `Scenario ${id}`,
  goalsHint: 'The six goals of a shift (hover for the list)',
  play: 'Play (space)',
  pause: 'Pause (space)',
  playhead: 'Where you are in the shift',
  speedChoice: 'Playback speed',
  speed: (x: number) => `${x}×`,
  /** "minute 7 of 60 · 8×". */
  clockLine: (readout: string, speed: number) => `${readout} · ${speed}×`,
  dotHint: (when: string, what: string) => `${when} · ${what}`,
  /** A dot that stands for several marks close together on the bar. */
  dotGroupHint: (when: string, what: string, more: number) => `${when} · ${what} (and ${more} more close by)`,
  speedHint: (x: number) => `Play at ${x}× speed: one minute of the shift takes ${secondsPerMinuteAt(x)}`,
  expertHint: 'The full screen: every panel, code and number',
  simpleHint: 'Back to the plain-language screen',
  galleryHint: 'Back to the list of runs',
  openFileHint: 'Open a run file from this computer (or drop it anywhere on the page)',
  jumpHint: 'Jump to this moment',
  /**
   * The trust badge, one entry per state: the word on the badge and the sentence of its hover. A mark is drawn beside the
   * word (`src/ui/trust.ts` pairs each state with its mark). The checks compare a file with itself; they cannot show who
   * made it or that it was never edited, and no word here says so. The one positive state, `matches`, is a statement
   * about the gallery's list: these are the bytes it lists.
   */
  badge: {
    pending: { word: 'Checking…', hint: 'The file is being read and its records compared with each other. Nothing is shown before that is done.' },
    selfConsistent: { word: 'Self-consistent', hint: "This file's records agree with each other. That does not show who made it or that it was never edited." },
    matches: { word: 'Matches the gallery record', hint: 'This is byte-for-byte the file listed in this gallery.' },
    mismatch: { word: 'Does not match the gallery record', hint: "Warning: this is not the file listed in this gallery. Its bytes differ from the gallery's record, so nothing it says about itself is confirmed." },
    inconsistent: { word: 'Inconsistent file', hint: "This file's records do not agree with each other, so it is not shown." },
    incomplete: { word: 'Incomplete file', hint: 'This file stops before its closing record, so it is not shown.' },
    notChecked: { word: 'Not checked', hint: 'The file could not be read, so nothing was checked.' },
    /** Why a self-consistent file has no positive mark: what it was (not) compared with. */
    note: {
      pending: 'Not yet compared with any record',
      local: 'Local file: not checked against any record',
      'not-gallery': 'Not a gallery file: not checked against any record',
      unavailable: 'Gallery record unavailable: not checked against any record',
    },
    /** A file that passed its own checks but could not be shown. */
    cannotShow: 'The run could not be shown.',
  },
  dot: { safety: 'safety break', breakdown: 'breakdown' },
  /** The second line of a score row: "goal: at least 98%". */
  goalLine: (goal: string) => `goal: ${goal}`,
  /** The picture key over the 3D view (its entries live with the scene's legend). */
  colourKey: 'What do the colours mean?',
  sceneHelp: 'Drag to turn the view · scroll to zoom · T for the plan view',
} as const;

/** Every fixed string of the gallery (the list of runs). */
export const GALLERY = {
  title: 'Replay gallery',
  intro: 'Watch different programs run SortHub, a parcel-sorting plant, through one simulated shift.',
  /** What opening a listed run checks, and what it does not. Drawn beside a neutral dot, not a check mark. */
  checked: 'A run opened from this list is compared byte for byte with the file this gallery lists. A file you open yourself is compared with nothing.',
  dropHint: 'or drop a replay file anywhere on this page',
  loading: 'Loading the runs…',
  cannotLoad: (why: string) => `Could not load the list of runs (${why}).`,
  /** What a day of each family brings (spec 03 section 4). */
  family: {
    nominal: 'Parcels arrive at a steady pace and nothing breaks.',
    surge: 'Rush hours: bursts of extra parcels pour in at the docks.',
    disrupt: 'Things go wrong: switches can jam, and belts can break down or close for planned repairs.',
  },
  unseen: 'Unseen day',
  unseenHint: 'From the hidden set: the AIs never saw this day while they wrote their programs.',
  unusualLayout: 'Unusual layout',
  unusualLayoutHint: 'This plant is drawn from wider ranges than the practice days: its size and load can differ.',
  /** The visible line under a day's description, for days of the hidden splits. */
  aboutDay: (unseen: boolean, unusualLayout: boolean) =>
    [unseen ? 'The AIs never saw this day while they wrote their programs.' : '', unusualLayout ? 'Its plant is drawn from wider ranges than the practice days.' : ''].filter(Boolean).join(' '),
  runs: (n: number) => `${n} run${n === 1 ? '' : 's'}`,
  ai: 'AI',
  aiHint: 'An AI agent wrote this program by itself',
  handWritten: 'hand-written',
  handWrittenHint: 'A yardstick program written by people',
  allMet: (total: number) => `All ${total} goals met`,
  someMet: (met: number, total: number) => `${met} of ${total} goals met`,
  /** Each goal by what it asks, for the list of missed ones: naming a goal says it was missed, not what happened. */
  goals: {
    status: 'a full shift',
    on_time_express: 'express on time',
    on_time_standard: 'standard on time',
    missort: 'wrong-chute limit',
    refused: 'turned-away limit',
    s1: 'safety limit',
  } as Record<string, string>,
  missed: (goals: string) => `Missed: ${goals}`,
  watch: 'Watch',
  /** The picture's caption; `at` is a clock reading such as "30:00". */
  pictureOf: (who: string, at: string) => `${who}, minute ${at}`,
  pictureAlt: (day: string, who: string, at: string) => `The plant on ${day} during ${who}'s run, minute ${at}`,
  otherRuns: 'Other runs',
  tests: 'Test replays',
  testsHint: 'Made-up runs the viewer is tested with; no program played them.',
  developers: 'For developers: open any replay by link with',
  linkPattern: '?replay=<url>&t=<tick>',
} as const;
