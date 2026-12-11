/** Inline SVG icons (the host fonts may lack the Unicode media glyphs and marks). */
const base = { width: 14, height: 14, viewBox: '0 0 16 16', fill: 'currentColor', 'aria-hidden': true } as const;
export const IconPlay = () => (<svg {...base}><path d="M3 2l11 6-11 6z" /></svg>);
export const IconPause = () => (<svg {...base}><path d="M3 2h4v12H3zM9 2h4v12H9z" /></svg>);
export const IconStepBack = () => (<svg {...base}><path d="M11 2L4 8l7 6z" /></svg>);
export const IconStepFwd = () => (<svg {...base}><path d="M5 2l7 6-7 6z" /></svg>);
export const IconPrevEvent = () => (<svg {...base}><path d="M2 2h2v12H2zM13 2L6 8l7 6z" /></svg>);
export const IconNextEvent = () => (<svg {...base}><path d="M12 2h2v12h-2zM3 2l7 6-7 6z" /></svg>);

/**
 * Line icons for buttons, marks and badges: drawn in the text colour, sized by the `ui-ico` class. Each names itself in
 * `data-icon`; a check of what a mark says reads the paths it draws (Icons.test.ts pins every drawing).
 *
 * The trust badge's marks: the shield is the gallery's record and nothing else. A check inside it (`IconShield`) is drawn
 * only for a replay whose bytes match that record, a cross inside it (`IconShieldOff`) for one that should match and
 * does not. A file that merely agrees with itself gets the neutral `IconInfo`, never a shield.
 */
const line = (icon: string) => ({ className: 'ui-ico', 'data-icon': icon, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true }) as const;
const SHIELD = 'M8 1.8l5 1.9v3.9c0 3.1-2.1 5.4-5 6.6-2.9-1.2-5-3.5-5-6.6V3.7z';
export const IconCheck = () => (<svg {...line('check')}><path d="M3.5 8.5l3 3 6-7" /></svg>);
export const IconCross = () => (<svg {...line('cross')}><path d="M4.5 4.5l7 7M11.5 4.5l-7 7" /></svg>);
export const IconBack = () => (<svg {...line('back')}><path d="M10 3.5L5.5 8l4.5 4.5" /></svg>);
export const IconShield = () => (<svg {...line('shield')}><path d={SHIELD} /><path d="M5.7 8l1.6 1.6 3-3.2" /></svg>);
export const IconShieldOff = () => (<svg {...line('shield-off')}><path d={SHIELD} /><path d="M6.2 6.2l3.6 3.6M9.8 6.2l-3.6 3.6" /></svg>);
const RING = 'M8 2.2a5.8 5.8 0 1 0 0 11.6a5.8 5.8 0 0 0 0-11.6z';
/** A clock: the checks are still running. */
export const IconPending = () => (<svg {...line('pending')}><path d={RING} /><path d="M8 4.9V8l2 1.3" /></svg>);
/** An "i" in a ring: read the note, nothing is vouched for. */
export const IconInfo = () => (<svg {...line('info')}><path d={RING} /><path d="M8 7.4v3.3M8 5.2v.1" /></svg>);
/** A cross in a ring: the file's records disagree. */
export const IconBroken = () => (<svg {...line('broken')}><path d={RING} /><path d="M6 6l4 4M10 6l-4 4" /></svg>);
/** A dash in a ring: nothing was checked. */
export const IconUnchecked = () => (<svg {...line('unchecked')}><path d={RING} /><path d="M5.6 8h4.8" /></svg>);
/** A warning triangle: the file is cut short. */
export const IconWarn = () => (<svg {...line('warn')}><path d="M8 2.4l6 10.6H2z" /><path d="M8 6.4v3.2M8 11.3v.1" /></svg>);
export const IconOpen = () => (<svg {...line('open')}><path d="M2 4.2c0-.4.3-.7.7-.7h3.2l1.5 1.6h5.9c.4 0 .7.3.7.7v6.5c0 .4-.3.7-.7.7H2.7a.7.7 0 0 1-.7-.7z" /></svg>);
export const IconPanels = () => (<svg {...line('panels')}><rect x="2" y="2.5" width="12" height="11" rx="1.5" /><path d="M10 2.5v11M2 10h8" /></svg>);
export const IconSimple = () => (<svg {...line('simple')}><rect x="2" y="2.5" width="12" height="11" rx="1.5" /><path d="M2 10.5h12" /></svg>);
export const IconSummary = () => (<svg {...line('summary')}><path d="M4 2.5h8v11H4z" /><path d="M6 5.5h4M6 8h4M6 10.5h2.5" /></svg>);

/** The ConveyorBench mark: a belt, a diverter, the lane that leaves it and one parcel (same drawing as docs/brand/mark.svg). */
export const BrandMark = () => (
  <svg className="brand-mark" viewBox="0 0 64 64" aria-hidden>
    <rect x="0.5" y="0.5" width="63" height="63" rx="14" fill="#0b0d11" stroke="#262b33" />
    <path d="M10 24h44" stroke="#3a4250" strokeWidth="7" strokeLinecap="round" />
    <path d="M30 24l12 20h12" fill="none" stroke="#8ab4f8" strokeWidth="7" strokeLinecap="round" strokeLinejoin="round" />
    <circle cx="30" cy="24" r="5" fill="#0b0d11" stroke="#8ab4f8" strokeWidth="3" />
    <rect x="11" y="18.5" width="11" height="11" rx="2.5" fill="#e9eaec" />
  </svg>
);
