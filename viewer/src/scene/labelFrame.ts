/** Per-frame label pass, kept out of the React component so its mode and DOM writes are testable. */
import * as THREE from "three";
import { useViewer } from "../store";
import { labelForMode } from "./visualEncoding";
import type { Label } from "./Labels";

export interface LabelEntry {
  label: Label;
  el: HTMLDivElement;
}

const far = new THREE.Vector3();

/**
 * Show each label in the current UI mode, highest priority first, skipping collisions. Writes the
 * DOM only where the shown text changes. Returns the number of visible labels.
 */
export function placeLabels(
  entries: Iterable<LabelEntry>,
  camera: THREE.Camera,
  size: { width: number; height: number },
  point: THREE.Vector3 = new THREE.Vector3(),
  locations = true,
): number {
  const mode = useViewer.getState().uiMode;
  const occupied: { x: number; y: number; w: number; h: number }[] = [];
  for (const { label, el } of [...entries].sort(
    (a, b) => (b.label.priority ?? 0) - (a.label.priority ?? 0),
  )) {
    const shownText = labelForMode(label, mode);
    if (!shownText || (!locations && label.location)) {
      el.style.display = "none";
      continue;
    }
    point.set(...label.p).project(camera);
    const text = el.firstElementChild;
    if (text && text.textContent !== shownText) text.textContent = shownText;
    if (el.title !== shownText) el.title = shownText;
    el.style.color = label.color ?? "#dfebef";
    const w = Math.min(420, shownText.length * 7.1 + 22),
      h = 22;
    const x = ((point.x + 1) * size.width) / 2 - w / 2;
    const y = ((1 - point.y) * size.height) / 2 - h - 8;
    const detailHidden =
      label.detail && camera.position.distanceTo(far.set(...label.p)) > 85;
    const hidden =
      (label.opacity ?? 1) <= 0 ||
      detailHidden ||
      point.z > 1 ||
      point.z < -1 ||
      x < 5 ||
      x + w > size.width - 5 ||
      y < 76 ||
      y + h > size.height - 80 ||
      occupied.some(
        (r) =>
          x < r.x + r.w + 7 &&
          x + w + 7 > r.x &&
          y < r.y + r.h + 8 &&
          y + h + 8 > r.y,
      );
    el.style.display = hidden ? "none" : "block";
    if (!hidden) {
      occupied.push({ x, y, w, h });
      el.style.transform = `translate(${x}px,${y}px)`;
      el.style.width = `${w}px`;
      el.style.opacity = String(label.opacity ?? 1);
    }
  }
  return occupied.length;
}
