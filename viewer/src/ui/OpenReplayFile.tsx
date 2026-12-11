import { useEffect, useRef } from 'react';
import { useViewer } from '../store';
import { IconOpen } from './Icons';

/** "Open replay file": a button for the system file picker, backed by a hidden file input. The simple screen relabels it. */
export function OpenReplayFile({ label = 'Open replay file', hint = 'Open a replay file from this computer (or drop it anywhere on the page)' }: { label?: string; hint?: string } = {}) {
  const input = useRef<HTMLInputElement>(null);
  const loadFile = useViewer((s) => s.loadFile);
  return (
    <>
      <button type="button" className="btn" data-testid="open-replay-file" title={hint} onClick={() => input.current?.click()}>
        <IconOpen />
        {label}
      </button>
      <input
        ref={input}
        type="file"
        accept=".gz,.jsonl"
        hidden
        tabIndex={-1}
        data-testid="replay-file-input"
        onChange={(e) => {
          const file = e.currentTarget.files?.[0];
          e.currentTarget.value = ''; // choosing the same file again must fire another change event
          if (file) loadFile(file);
        }}
      />
    </>
  );
}

export type Drop = { kind: 'file'; file: File } | { kind: 'refused'; label: string; reason: string } | { kind: 'ignored' };

/** What a drop on the page means: one file opens, several are refused rather than guessed at, none is not ours to handle. */
export function readDrop(files: ArrayLike<File>): Drop {
  if (files.length === 0) return { kind: 'ignored' };
  if (files.length > 1) return { kind: 'refused', label: `${files.length} files`, reason: `drop one replay file at a time (${files.length} files dropped)` };
  return { kind: 'file', file: files[0]! };
}

/** Drag-and-drop of one replay file anywhere on the page. */
export function useDropReplayFile(): void {
  useEffect(() => {
    // Only a drag that carries files is taken over: dragged text or a link keeps the browser's own behaviour.
    const carriesFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes('Files');
    const accept = (e: DragEvent) => {
      if (!carriesFiles(e)) return;
      e.preventDefault(); // without this the browser would navigate to the dropped file and the viewer would be lost
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    };
    const drop = (e: DragEvent) => {
      if (!carriesFiles(e)) return;
      e.preventDefault();
      const result = readDrop(e.dataTransfer?.files ?? []);
      const viewer = useViewer.getState();
      if (result.kind === 'file') viewer.loadFile(result.file);
      else if (result.kind === 'refused') viewer.refuseFile(result.label, result.reason);
    };
    window.addEventListener('dragenter', accept);
    window.addEventListener('dragover', accept);
    window.addEventListener('drop', drop);
    return () => {
      window.removeEventListener('dragenter', accept);
      window.removeEventListener('dragover', accept);
      window.removeEventListener('drop', drop);
    };
  }, []);
}
