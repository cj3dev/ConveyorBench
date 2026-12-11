import { useViewer } from "../store";
import { STR } from "../story";
import { DESTINATION_HUES, destinationColor } from "./presentation";
export const LEGEND = [
  ["hazmat", "Hazmat", "#ffdb60"],
  ["heavy", "Heavy", "#e8e3d6"],
  ["express", "Express", "#e8e3d6"],
  ["track", "On track", "#f1e7d0"],
  ["risk", "At risk", "#e69f00"],
  ["late", "Late", "#d55e00"],
  ["missort", "Missorted outline", "#cc79a7"],
  ["running", "Running / one slot per tick", "#9eafb8"],
  ["stopped", "Stopped", "#7096b6"],
  ["fault", "Fault / stuck / blocked", "#de5149"],
  ["lock", "Lockout / countdown", "#e6c66c"],
  ["ok", "Plant OK / fill gauge", "#64b7b1"],
  ["s1", "S1 safety incident", "#ff5d62"],
  ["s2", "S2 incident", "#ffcb57"],
  ["note", "Controller note", "#bde5ef"],
  ["selected", "Selected / recorded route", "#ffffff"],
  ["hover", "Hovered parcel", "#78d4ff"],
  ["future", "Pending instruction", "#adcbe2"],
] as const;
export function Mark({
  kind,
  color = "currentColor",
}: {
  kind: string;
  color?: string;
}) {
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 24 24"
      aria-hidden="true"
      style={{ color }}
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      {kind === "hazmat" ? (
        <>
          <path d="M12 2 22 12 12 22 2 12Z" fill="currentColor" />
          <path d="M12 7v7m0 2v2" stroke="#15232c" />
        </>
      ) : kind === "heavy" ? (
        <>
          <circle cx="12" cy="6" r="4" />
          <path d="M6 9h12l2 12H4Z" fill="currentColor" />
        </>
      ) : kind === "express" ? (
        <path d="m12 2-7 12h6l-1 8 9-13h-7l4-7Z" fill="currentColor" />
      ) : kind === "track" ||
        kind === "ok" ||
        kind === "selected" ||
        kind === "hover" ? (
        <circle cx="12" cy="12" r="8" />
      ) : kind === "risk" ? (
        <path d="M12 3v12m0 3v3" strokeWidth="3" />
      ) : kind === "late" ? (
        <>
          <circle cx="12" cy="12" r="9" />
          <path d="M12 5v7l5 3" />
        </>
      ) : kind === "missort" ? (
        <path d="m5 5 14 14M19 5 5 19" />
      ) : kind === "lock" ? (
        <>
          <rect x="5" y="10" width="14" height="12" rx="2" />
          <path d="M8 10V6a4 4 0 0 1 8 0v4" />
        </>
      ) : kind === "fault" ? (
        <>
          <path d="M3 3v18m6-18v18m6-18v18m6-18v18" strokeWidth="3" />
          <path d="M1 6h22M1 18h22" stroke="#fff" />
        </>
      ) : kind === "stopped" ? (
        <>
          <rect x="3" y="3" width="18" height="18" rx="3" />
          <path d="M9 7v10m6-10v10" />
        </>
      ) : kind === "s1" || kind === "s2" ? (
        <>
          <circle cx="12" cy="12" r="10" />
          <text
            x="12"
            y="15"
            fill="currentColor"
            stroke="none"
            textAnchor="middle"
            fontSize="10"
          >
            {kind.toUpperCase()}
          </text>
        </>
      ) : kind === "note" ? (
        <path d="M3 3h18v14H10l-6 5v-5H3Z" />
      ) : kind === "future" ? (
        <path d="M2 12h20" strokeDasharray="3 3" />
      ) : (
        <path d="m4 4 8 8-8 8m8-16 8 8-8 8" />
      )}
    </svg>
  );
}
const SIMPLE_KEY: Partial<Record<typeof LEGEND[number][0], string>> = {
  hazmat: "Hazardous · striped wrap",
  heavy: "Heavy · squat box",
  express: "Express · twin bands",
  track: "On track",
  risk: "At risk · amber rim",
  late: "Late · red rim",
  missort: "Wrong destination · pink rim",
  fault: "Broken, stuck or blocked",
  lock: "Locked for maintenance",
};
export function Legend() {
  const simple = useViewer((s) => s.uiMode) === "simple";
  const mode = useViewer((s) => s.colorMode),
    replay = useViewer((s) => s.replay);
  const dests = replay?.header.destinations.map((d) => d.id) ?? [];
  const destinationSwatches =
    mode === "destination" &&
    dests.map((id, i) => (
      <span key={id}>
        <i style={{ background: destinationColor(dests, id) }} />
        {String(i + 1).padStart(2, "0")} / {id}
      </span>
    ));
  if (simple) {
    // The simple screen's key: plain words only, collapsed until asked for, no engineering notes.
    return (
      <details className="scene-key scene-key-simple">
        <summary>{STR.colourKey}</summary>
        <div className="legend-grid">
          {LEGEND.filter(([kind]) => SIMPLE_KEY[kind]).map(([kind, , color]) => (
            <span key={kind} data-legend={kind}>
              <Mark kind={kind} color={color} />
              {SIMPLE_KEY[kind]}
            </span>
          ))}
          {destinationSwatches}
          <span className="legend-wide">{STR.sceneHelp}</span>
        </div>
      </details>
    );
  }
  return (
    <details className="scene-key">
      <summary>
        Visual key <span>marks · states · routes</span>
      </summary>
      <div className="legend-grid">
        {LEGEND.map(([kind, text, color]) => (
          <span key={kind} data-legend={kind}>
            <Mark kind={kind} color={color} />
            {text}
          </span>
        ))}
        <span className="legend-wide">
          Diverter decision: I item · T table · D default · S stuck
        </span>
        <span className="legend-wide">
          Floor stripes: restricted zone · dashed perimeter: announced
          maintenance
        </span>
        <span className="legend-wide">
          Destination chips use cool hues; parcel numbers identify destinations
          in destination mode.
        </span>
        {destinationSwatches}
      </div>
      <small>
        {DESTINATION_HUES.length} destination hues maximum; numbers disambiguate
        repeats.
      </small>
    </details>
  );
}
