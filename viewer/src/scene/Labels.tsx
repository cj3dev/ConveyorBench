import { placeLabels, type LabelEntry } from "./labelFrame";
import { SCENE_DEBUG } from "./presentation";
import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useLayoutEffect,
  type ReactNode,
} from "react";
import { useFrame, useThree } from "@react-three/fiber";
import * as THREE from "three";
import type { Vec3 } from "./layoutGeometry";

let fontPromise: Promise<void> | undefined;
export function loadSceneFont() {
  return (fontPromise ??= new FontFace(
    "PlantMono",
    `url(${import.meta.env.BASE_URL}fonts/jetbrains-mono-latin.woff2)`,
  )
    .load()
    .then((font) => {
      document.fonts.add(font);
    })
    .catch(() => {
      /* CSS monospace remains available, including offline/subpath failures. */
    }));
}
export interface Label {
  text: string;
  /** Absent means expert-only. Explicit opt-in keeps code labels out of simple mode. */
  simpleText?: string;
  simpleOnly?: boolean;
  p: Vec3;
  width?: number;
  height?: number;
  color?: string;
  background?: string;
  priority?: number;
  detail?: boolean;
  /** Optional wayfinding. Warnings and selections never opt out. */
  location?: boolean;
  opacity?: number;
}
type Entry = LabelEntry;
const Registry = createContext<Set<Entry> | null>(null);
/** One projection/collision pass; DOM text stays upright, fixed-size and above the plant. */
export function LabelLayer({ children, locations }: { children: ReactNode; locations: boolean }) {
  const entries = useMemo(() => new Set<Entry>(), []);
  const { gl, invalidate } = useThree();
  const point = useMemo(() => new THREE.Vector3(), []);
  useEffect(() => {
    void loadSceneFont().then(() => invalidate());
  }, [invalidate]);
  // A paused demand-driven scene also needs to refresh when just this preference changes.
  useEffect(() => invalidate(), [invalidate, locations]);
  useFrame(({ camera, size }) => {
    const visible = placeLabels(entries, camera, size, point, locations);
    if (SCENE_DEBUG) gl.domElement.dataset.visibleLabels = String(visible);
  });
  return <Registry.Provider value={entries}>{children}</Registry.Provider>;
}
export function Labels({ labels }: { labels: Label[] }) {
  const registry = useContext(Registry),
    { gl, invalidate } = useThree();
  const pool = useRef<Entry[]>([]);
  useLayoutEffect(() => {
    if (!registry) return;
    const parent = gl.domElement.parentElement;
    labels.forEach((label, i) => {
      let entry = pool.current[i];
      if (!entry) {
        const el = document.createElement("div");
        el.className = "plant-label";
        el.appendChild(document.createElement("span"));
        el.style.display = "none";
        parent?.appendChild(el);
        entry = { label, el };
        pool.current.push(entry);
        registry.add(entry);
      }
      entry.label = label;
      entry.el.style.background = label.background ?? "#162630ed";
    });
    while (pool.current.length > labels.length) {
      const entry = pool.current.pop();
      if (entry) {
        registry.delete(entry);
        entry.el.remove();
      }
    }
    invalidate();
  }, [labels, registry, gl, invalidate]);
  useEffect(
    () => () => {
      for (const entry of pool.current) {
        registry?.delete(entry);
        entry.el.remove();
      }
      pool.current = [];
    },
    [registry],
  );
  return null;
}
