import type { IconName } from '../../story';

/** Small inline icons for the story (the host fonts may lack the emoji the mock-up used). */
const PATHS: Record<IconName, string> = {
  safety: 'M8 1.5 15 14.5H1zM7.2 6h1.6v4.2H7.2zM7.2 11.2h1.6v1.6H7.2z',
  warning: 'M8 1.5 15 14.5H1zM7.2 6h1.6v4.2H7.2zM7.2 11.2h1.6v1.6H7.2z',
  breakdown: 'M9.5 1 3 9h4l-1.5 6L13 6H9z',
  repair: 'M4 7V5a4 4 0 0 1 8 0v2h1v8H3V7zm1.6 0h4.8V5a2.4 2.4 0 0 0-4.8 0z',
  stop: 'M2 2h12v12H2zm2 2v8h8V4z',
  truck: 'M1 4h8v6h3l3 3v1h-1.5a1.8 1.8 0 0 1-3.6 0h-3a1.8 1.8 0 0 1-3.6 0H1zm8 2v2.5h4.4L11.8 6z',
  refused: 'M8 1a7 7 0 1 1 0 14A7 7 0 0 1 8 1zm0 2a5 5 0 0 0-3.9 8.1l7-7A5 5 0 0 0 8 3zm3.9 1.9-7 7A5 5 0 0 0 11.9 4.9z',
  missort: 'M2 2h12v12H2zm2.2 2.2L8 7.9l3.8-3.7 1 1L9.1 9l3.7 3.8-1 1L8 10.1l-3.8 3.7-1-1L7 9 3.2 5.2z',
  note: 'M1 2h14v9H6l-3.5 3v-3H1z',
  pileup: 'M2 9h5v6H2zm7 0h5v6H9zM4.5 2h5v6h-5z',
  end: 'M3 1h2v14H3zm2 1h9l-2 3.5 2 3.5H5z',
  start: 'M3 2l11 6-11 6z',
  late: 'M8 1a7 7 0 1 1 0 14A7 7 0 0 1 8 1zm0 2a5 5 0 1 0 0 10A5 5 0 0 0 8 3zm-.8 1.5h1.6v3.6l2.4 1.5-.8 1.3-3.2-2z',
};

export function StoryIcon({ name }: { name: IconName }) {
  return (
    <svg className={`s-ico ico-${name}`} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
      <path d={PATHS[name]} />
    </svg>
  );
}
