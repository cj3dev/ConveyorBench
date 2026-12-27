import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useViewer } from "../store";
import {
  graphicsKey,
  pixelRatio,
  PRESETS,
  readGraphics,
  type GraphicsSettings,
  type Quality,
} from "./quality";

export function useGraphics(ready: boolean) {
  const [settings, setSettings] = useState(readGraphics);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const toolbar = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const container = toolbar.current?.parentElement;
    if (!container) return;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry) return;
      const { width, height } = entry.contentRect;
      setSize({ width, height });
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, [ready]);
  const dpr = pixelRatio(settings.quality, size.width, size.height);
  function change(patch: Partial<GraphicsSettings>) {
    const next = { ...settings, ...patch };
    setSettings(next);
    try {
      // Only these two display preferences survive a reload. No replay data is stored.
      sessionStorage.setItem(graphicsKey, JSON.stringify(next));
    } catch {
      /* The active scene still uses the setting. */
    }
  }
  return {
    toolbar,
    settings,
    change,
    dpr,
    size,
    resolution: [Math.floor(size.width * dpr), Math.floor(size.height * dpr)] as const,
  };
}

export function Graphics({ settings, change, resolution, size }: ReturnType<typeof useGraphics>) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const id = useId();
  const reduced = useViewer((s) => s.reducedMotion);
  const setReduced = useViewer((s) => s.setReducedMotion);
  useEffect(() => {
    if (!open) return;
    panel.current?.querySelector<HTMLButtonElement>('[aria-pressed="true"]')?.focus({ preventScroll: true });
    function dismiss(event: Event) {
      if (
        event.target instanceof Node &&
        !panel.current?.contains(event.target) &&
        !button.current?.contains(event.target)
      )
        setOpen(false);
    }
    function escape(event: KeyboardEvent) {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setOpen(false);
      button.current?.focus({ preventScroll: true });
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
      document.removeEventListener("keydown", escape, true);
    };
  }, [open]);
  return (
    <div
      className="graphics"
      onKeyDown={(e) => {
        if (open) e.stopPropagation();
      }}
    >
      <button
        ref={button}
        type="button"
        className="graphics-toggle"
        data-testid="graphics-toggle"
        aria-label="Graphics settings"
        aria-haspopup="dialog"
        aria-controls={open ? id : undefined}
        aria-expanded={open}
        title={`Graphics · ${PRESETS[settings.quality].title}`}
        onClick={() => setOpen(!open)}
      >
        <svg
          width="16"
          height="16"
          viewBox="0 0 20 20"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
          aria-hidden="true"
        >
          <path d="M2 5h4m4 0h8M2 15h8m4 0h4" />
          <circle cx="8" cy="5" r="2" />
          <circle cx="12" cy="15" r="2" />
        </svg>
        <span>Graphics</span>
      </button>
      {open && (
        <div
          ref={panel}
          id={id}
          role="dialog"
          aria-label="Graphics settings"
          className="graphics-panel"
          data-testid="graphics-panel"
          style={{ maxHeight: Math.max(100, size.height - 84), width: Math.min(290, size.width - 30) }}
        >
          <div className="graphics-heading">
            <strong>Graphics</strong>
            <span title="Rendered scene resolution" data-testid="render-resolution">
              {resolution.join(" × ")}
            </span>
            <button
              type="button"
              aria-label="Close graphics settings"
              onClick={() => {
                setOpen(false);
                button.current?.focus();
              }}
            >
              ×
            </button>
          </div>
          <div role="group" aria-label="Render quality" className="graphics-options">
            {(Object.keys(PRESETS) as Quality[]).map((quality) => (
              <button
                type="button"
                key={quality}
                data-testid={`graphics-${quality}`}
                aria-pressed={quality === settings.quality}
                onClick={() => change({ quality })}
              >
                <span>{PRESETS[quality].title}</span>
                <small>{PRESETS[quality].hint}</small>
              </button>
            ))}
          </div>
          <label>
            <input
              type="checkbox"
              checked={settings.locations}
              onChange={(e) => change({ locations: e.target.checked })}
            />
            Location labels
          </label>
          <label>
            <input type="checkbox" checked={reduced} onChange={(e) => setReduced(e.target.checked)} />
            Reduce motion
          </label>
        </div>
      )}
    </div>
  );
}
