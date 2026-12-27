import { useEffect, useMemo, useRef } from "react";
import { useFrame, useThree, type ThreeEvent } from "@react-three/fiber";
import * as THREE from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";
import { useSurfaces } from "./surfaces";
import { ContactPads } from "./ContactShadows";
import { beltNormal } from "./bridges";
import { playhead, useViewer } from "../store";
import { itemStatus, STATUS_COLORS } from "../replay/status";
import { type LayoutGeometry, type Vec3 } from "./layoutGeometry";

import {
  cachedColor,
  destinationColor,
  plantSphere,
  presentedPosition,
} from "./presentation";

import { Labels, type Label } from "./primitives";
import { FLAG_EXPRESS, FLAG_HAZMAT, FLAG_HEAVY, parcelFlags } from "./visualEncoding";

function makeMarks(dests: string[]) {
  const canvas = document.createElement("canvas");
  canvas.width = 1024;
  canvas.height = 512;
  const c = canvas.getContext("2d");
  if (!c) throw new Error("Parcel decal context unavailable");
  for (let status = 0; status < 4; status++)
    for (let flags = 0; flags < 8; flags++) {
      const id = status * 8 + flags,
        x = (id % 8) * 128,
        y = Math.floor(id / 8) * 128;
      c.save();
      c.translate(x, y);
      // Carton seam under translucent tape, plus a small, unnumbered shipping label.
      c.fillStyle = "#f7deabd9";
      c.fillRect(54, 0, 20, 128);
      c.fillStyle = "#ffefca";
      c.fillRect(54, 0, 2, 128);
      c.fillStyle = "#9c784a99";
      c.fillRect(63, 0, 2, 128);
      if (!(flags & FLAG_HEAVY)) {
        c.fillStyle = "#fbf7ea";
        c.fillRect(81, 13, 36, 31);
        c.fillStyle = "#344149";
        c.fillRect(85, 17, 16, 3);
        c.fillRect(85, 22, 26, 1);
        for (const x of [85, 88, 92, 94, 97, 102, 106, 109, 112])
          c.fillRect(x, 28, x % 3 === 0 ? 2 : 1, 11);
      }
      c.fillStyle = "#13232d";
      if (flags & FLAG_HAZMAT) {
        c.save();
        c.translate(34, 35);
        c.rotate(Math.PI / 4);
        c.fillRect(-23, -23, 46, 46);
        c.fillStyle = "#ffd44d";
        c.fillRect(-17, -17, 34, 34);
        c.fillStyle = "#151c22";
        c.fillRect(-4, -13, 8, 16);
        c.fillRect(-4, 8, 8, 6);
        c.restore();
      }
      if (flags & FLAG_HEAVY) {
        // kettlebell: handle + weight
        c.lineWidth = 5;
        c.beginPath();
        c.arc(97, 24, 9, 0, Math.PI * 2);
        c.stroke();
        c.fillRect(82, 28, 30, 24);
      }
      if (flags & FLAG_EXPRESS) {
        c.fillStyle = "#fff7dc";
        c.fillRect(4, 65, 56, 59);
        c.fillStyle = "#13232d";
        c.beginPath();
        c.moveTo(34, 73);
        c.lineTo(21, 102);
        c.lineTo(33, 102);
        c.lineTo(27, 122);
        c.lineTo(53, 92);
        c.lineTo(39, 92);
        c.lineTo(48, 73);
        c.fill();
      }
      // Distinct status glyphs: circle, !, clock, X. Colour is not the sole encoding.
      c.lineWidth = 5;
      c.strokeStyle = "#17232b";
      if (status === 0) {
        c.beginPath();
        c.arc(95, 96, 10, 0, Math.PI * 2);
        c.stroke();
      }
      if (status === 1) {
        c.fillRect(92, 80, 6, 19);
        c.fillRect(92, 105, 6, 6);
      }
      if (status === 2) {
        c.beginPath();
        c.arc(96, 96, 14, 0, Math.PI * 2);
        c.stroke();
        c.beginPath();
        c.moveTo(96, 85);
        c.lineTo(96, 96);
        c.lineTo(104, 100);
        c.stroke();
      }
      if (status === 3) {
        c.beginPath();
        c.moveTo(84, 83);
        c.lineTo(108, 109);
        c.moveTo(108, 83);
        c.lineTo(84, 109);
        c.stroke();
      }
      c.restore();
    }
  const numbers = document.createElement("canvas");
  numbers.width = 512;
  numbers.height = 512;
  const nc = numbers.getContext("2d");
  if (nc) {
    nc.fillStyle = "#101e29";
    nc.font = "bold 34px monospace";
    nc.textAlign = "center";
    nc.textBaseline = "middle";
    dests
      .slice(0, 64)
      .forEach((_, i) =>
        nc.fillText(
          String(i + 1).padStart(2, "0"),
          (i % 8) * 64 + 32,
          Math.floor(i / 8) * 64 + 32,
        ),
      );
  }
  const numbersTexture = new THREE.CanvasTexture(numbers);
  numbersTexture.colorSpace = THREE.SRGBColorSpace;
  const t = new THREE.CanvasTexture(canvas);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  return { texture: t, numbersTexture };
}
export function Items({ geo }: { geo: LayoutGeometry }) {
  const { invalidate, gl } = useThree();
  const { tile, quality } = useSurfaces();
  const frames = useViewer((s) => s.frames),
    index = useViewer((s) => s.index),
    replay = useViewer((s) => s.replay);
  const selection = useViewer((s) => s.selection),
    mode = useViewer((s) => s.colorMode);
  const boxes = useRef<THREE.InstancedMesh>(null),
    contacts = useRef<THREE.InstancedMesh>(null),
    marks = useRef<THREE.InstancedMesh>(null),
    outlines = useRef<THREE.InstancedMesh>(null);
  const sphere = useMemo(() => plantSphere(geo), [geo]);
  const hover = useRef<number | null>(null),
    ids = useRef<number[]>([]);
  const capacity = Math.max(1, index?.items.size ?? 1);
  const dests = useMemo(
    () => replay?.header.destinations.map((d) => d.id) ?? [],
    [replay],
  );
  const badges = useMemo(
    () =>
      [...(index?.items.values() ?? [])].flatMap((info) => {
        const first = info.violations.find((v) => v.code.startsWith("S1_"));
        return first
          ? [
              {
                id: info.id,
                t: first.t,
                label: {
                  text: `S1 · #${info.id}`,
                  p: [1e8, 0, 0] as Vec3,
                  priority: 12,
                  color: "#ffb0a9",
                },
              },
            ]
          : [];
      }),
    [index],
  );
  const labels = useMemo<Label[]>(
    () => [
      { text: "", p: [1e8, 0, 0], priority: 30 },
      ...badges.map((b) => b.label),
    ],
    [badges],
  );
  const tmp = useMemo(
    () => ({
      obj: new THREE.Object3D(),
      up: new THREE.Vector3(0, 1, 0),
      normal: new THREE.Vector3(),
      orientation: new THREE.Quaternion(),
      flat: new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), -Math.PI / 2),
      color: new THREE.Color(),
      a: [0, 0, 0] as Vec3,
      b: [0, 0, 0] as Vec3,
    }),
    [],
  );
  const asset = useMemo(() => {
    const { texture, numbersTexture } = makeMarks(dests),
      geometry = new THREE.PlaneGeometry(1, 1);
    geometry.setAttribute(
      "destination",
      new THREE.InstancedBufferAttribute(
        new Float32Array(capacity).fill(-1),
        1,
      ),
    );
    geometry.setAttribute(
      "mark",
      new THREE.InstancedBufferAttribute(new Float32Array(capacity), 1),
    );
    const material = new THREE.ShaderMaterial({
      transparent: true,
      depthWrite: false,
      uniforms: {
        atlas: { value: texture },
        numbers: { value: numbersTexture },
      },
      vertexShader: `attribute float mark; attribute float destination; varying float vDest; varying vec2 localUv; varying vec2 vUv; void main(){vDest=destination;localUv=uv;vUv=(uv+vec2(mod(mark,8.),3.-floor(mark/8.)))/vec2(8.,4.);gl_Position=projectionMatrix*modelViewMatrix*instanceMatrix*vec4(position,1.);}`,
      fragmentShader:
        `uniform sampler2D atlas; uniform sampler2D numbers; varying float vDest; varying vec2 localUv; varying vec2 vUv;void main(){gl_FragColor=texture2D(atlas,vUv);if(vDest>=0.&&localUv.x>.35&&localUv.x<.75&&localUv.y>.35&&localUv.y<.7){vec2 q=(localUv-vec2(.35,.35))/vec2(.4,.35);vec4 n=texture2D(numbers,(q+vec2(mod(vDest,8.),7.-floor(vDest/8.)))/8.);gl_FragColor=mix(gl_FragColor,n,n.a);}if(gl_FragColor.a<.1)discard; #include <colorspace_fragment>\n}`.replace(
          " #include",
          "\n#include",
        ),
    });
    const body = quality === "performance" ? new THREE.BoxGeometry()
      : new RoundedBoxGeometry(1, 1, 1, quality === "high" ? 2 : 1, 0.045);
    body.setAttribute("parcelFlags", new THREE.InstancedBufferAttribute(new Float32Array(capacity), 1));
    const bodyMaterial = new THREE.MeshLambertMaterial();
    bodyMaterial.onBeforeCompile = shader => {
      shader.uniforms.hazardGold = { value: cachedColor("#ffd34d") };
      shader.uniforms.ink = { value: cachedColor("#15232c") };
      shader.uniforms.tape = { value: cachedColor("#fff3ce") };
      shader.uniforms.paper = { value: tile };
      // Interpolating a bit mask can round e.g. 8 down to 7.999 and invent a warning.
      shader.vertexShader = "attribute float parcelFlags; flat out float vFlags; varying vec3 vParcel; varying vec3 vFace;\n" + shader.vertexShader;
      shader.vertexShader = shader.vertexShader.replace("#include <begin_vertex>", "#include <begin_vertex>\nvFlags=parcelFlags;vParcel=position+.5;vFace=normal;");
      shader.fragmentShader = "flat in float vFlags; varying vec3 vParcel; varying vec3 vFace; uniform vec3 hazardGold; uniform vec3 ink; uniform vec3 tape; uniform sampler2D paper;\n" + shader.fragmentShader;
      shader.fragmentShader = shader.fragmentShader.replace("#include <color_fragment>", `#include <color_fragment>
        float haz=mod(floor(vFlags/${FLAG_HAZMAT}.),2.); float heavy=mod(floor(vFlags/${FLAG_HEAVY}.),2.); float express=mod(floor(vFlags/${FLAG_EXPRESS}.),2.);
        // A separate UV chart on each face keeps paper fibres and tape upright.
        vec2 face=abs(vFace.y)>.5?vParcel.xz:abs(vFace.z)>.5?vParcel.xy:vParcel.zy;
        float fibre=texture2D(paper,face).b-.5;
        float pulp=texture2D(paper,face*.22).b-.5;
        vec2 edge=min(face,1.-face);
        float fold=1.-smoothstep(.0,.046,min(edge.x,edge.y));
        // Only neutral stock takes the warm paper tint. Keep status and destination hues intact.
        if(vFlags>=8.)diffuseColor.rgb*=vec3(.92,.78,.62);
        diffuseColor.rgb*=1.+fibre*.32+pulp*.21-fold*.16;
        float wrap=(vParcel.x+vParcel.z+vParcel.y)*4.;
        float footprint=max(.001,fwidth(wrap));
        float stripe=smoothstep(-footprint*.5,footprint*.5,.25-abs(fract(wrap+.25)-.5));
        stripe=mix(1.-stripe,.5,smoothstep(.35,1.1,footprint));
        // A wide warning wrap stays visible on every side, leaving the destination colour above it.
        if(abs(vFace.y)<.5){
          diffuseColor.rgb*=.72+.28*smoothstep(.0,.32,vParcel.y);
          float flap=1.-smoothstep(.0,.007+fwidth(vParcel.y),abs(vParcel.y-.91));
          diffuseColor.rgb*=1.-flap*.22;
          if(abs(vFace.z)>.5&&abs(vParcel.x-.5)<.076&&vParcel.y>.72)
            diffuseColor.rgb=mix(diffuseColor.rgb,tape,.64);
          if(abs(vFace.x)>.5 && vParcel.y>.87)diffuseColor.rgb*=.84;
          if(haz>.5 && vParcel.y<.48)diffuseColor.rgb=mix(ink,hazardGold,stripe);
          if(express>.5 && vParcel.y>.61){float band=step(.73,vParcel.y)*step(vParcel.y,.82)+step(.9,vParcel.y);diffuseColor.rgb=mix(ink,tape,band);}
          if(heavy>.5 && vParcel.y<.13)diffuseColor.rgb=ink;
        }
      `);
    };
    return { texture, numbersTexture, geometry, material, body, bodyMaterial };
  }, [capacity, dests, quality, tile]);
  useEffect(
    () => () => {
      asset.texture.dispose();
      asset.numbersTexture.dispose();
      asset.geometry.dispose();
      asset.material.dispose();
      asset.body.dispose();
      asset.bodyMaterial.dispose();
    },
    [asset],
  );
  useFrame(() => {
    const box = boxes.current,
      mark = marks.current,
      outline = outlines.current;
    if (!frames || !box || !mark || !outline) return;
    const frame = frames.frameAt(playhead.tau);
    let shadowCount = 0;
    const shadow = contacts.current;
    let i = 0,
      j = 0,
      skipped = 0,
      aggregated = 0;
    if (!replay) return;
    const hoverLabel = labels[0],
      hovered = hover.current;
    if (hoverLabel) {
      const p =
        hovered === null
          ? null
          : presentedPosition(
              geo,
              frame,
              replay,
              hovered,
              useViewer.getState().playing,
            );
      hoverLabel.p = p ? [p[0], p[1] + 3, p[2]] : [1e8, 0, 0];
      hoverLabel.text =
        hovered === null
          ? ""
          : `#${hovered} / ${frame.state.items.get(hovered)?.dest ?? ""}`;
    }
    for (const badge of badges) {
      const p =
        frame.t >= badge.t
          ? presentedPosition(
              geo,
              frame,
              replay,
              badge.id,
              useViewer.getState().playing,
            )
          : null;
      badge.label.p = p ? [p[0], p[1] + 3, p[2]] : [1e8, 0, 0];
    }
    const attr = asset.geometry.getAttribute(
      "mark",
    ) as THREE.InstancedBufferAttribute;
    const flagsAttr = asset.body.getAttribute("parcelFlags") as THREE.InstancedBufferAttribute;
    const destAttr = asset.geometry.getAttribute(
      "destination",
    ) as THREE.InstancedBufferAttribute;
    for (const [id, info] of frame.state.items) {
      const a = presentedPosition(
        geo,
        frame,
        replay,
        id,
        useViewer.getState().playing,
        tmp.a,
      );
      if (!a) {
        const loc = frame.state.loc.get(id);
        if (loc?.kind === "bin" && geo.nodePos.has(loc.chute)) aggregated++;
        else skipped++;
        continue;
      }
      const x = a[0],
        z = a[2];
      const location = frame.state.loc.get(id);
      const inBin = location?.kind === "bin";
      const width = inBin ? 0.55 : info.weight === "H" ? 1.08 : 0.96;
      const h = info.weight === "H" ? 0.48 : 0.75;
      const normal = beltNormal(location?.kind === "seg" ? geo.segments.get(location.seg) : undefined, a, tmp.normal);
      tmp.orientation.setFromUnitVectors(tmp.up, normal);
      const y = a[1] + 0.94 + h / (2 * normal.y);
      if (shadow) {
        tmp.obj.position.set(x + 0.055, a[1] + 0.934, z + 0.04);
        tmp.obj.quaternion.copy(tmp.orientation).multiply(tmp.flat);
        tmp.obj.scale.set(width + 0.5, width + 0.5, 1);
        tmp.obj.updateMatrix();
        shadow.setMatrixAt(shadowCount++, tmp.obj.matrix);
      }
      const status = itemStatus(frame.state, index, id);
      tmp.obj.position.set(x, y, z);
      tmp.obj.scale.set(width, h, width);
      tmp.obj.quaternion.copy(tmp.orientation);
      tmp.obj.updateMatrix();
      box.setMatrixAt(i, tmp.obj.matrix);
      box.setColorAt(
        i,
        cachedColor(
          mode === "status"
            ? STATUS_COLORS[status]
            : destinationColor(dests, info.dest),
        ),
      );
      const selected = selection?.kind === "item" && selection.id === id;
      if (selected || hover.current === id || status !== "on_track") {
        tmp.obj.scale.set(width + 0.08, h + 0.08, width + 0.08);
        tmp.obj.updateMatrix();
        outline.setMatrixAt(j, tmp.obj.matrix);
        outline.setColorAt(
          j,
          cachedColor(
            selected ? "#ffffff" : hover.current === id ? "#78d4ff" : status === "missorted" ? "#e085c8" : status === "late" ? "#ff775d" : "#ffd166",
          ),
        );
        j++;
      }
      tmp.obj.position.addScaledVector(normal, h / 2 + 0.012);
      tmp.obj.quaternion.copy(tmp.orientation).multiply(tmp.flat);
      tmp.obj.scale.set(width - 0.02, width - 0.02, 1);
      tmp.obj.updateMatrix();
      mark.setMatrixAt(i, tmp.obj.matrix);
      const flags = parcelFlags(info);
      // The material's fourth bit is presentation only. The decal atlas still uses the three recorded flags.
      flagsAttr.setX(i, flags + (mode === "status" && status === "on_track" ? 8 : 0));
      attr.setX(
        i,
        (status === "on_track"
          ? 0
          : status === "at_risk"
            ? 8
            : status === "late"
              ? 16
              : 24) + flags,
      );
      destAttr.setX(i, mode === "destination" ? dests.indexOf(info.dest) : -1);
      ids.current[i] = id;
      i++;
    }
    gl.domElement.dataset.skippedItems = String(skipped);
    gl.domElement.dataset.aggregatedItems = String(aggregated);
    box.count = mark.count = i;
    if (shadow) {
      shadow.count = shadowCount;
      shadow.instanceMatrix.needsUpdate = true;
    }
    outline.count = j;
    attr.needsUpdate = destAttr.needsUpdate = flagsAttr.needsUpdate = true;
    box.instanceMatrix.needsUpdate =
      mark.instanceMatrix.needsUpdate =
      outline.instanceMatrix.needsUpdate =
        true;
    if (box.instanceColor) box.instanceColor.needsUpdate = true;
    if (outline.instanceColor) outline.instanceColor.needsUpdate = true;
  });
  function hit(e: ThreeEvent<MouseEvent | PointerEvent>, click: boolean) {
    const id =
      e.instanceId === undefined ? undefined : ids.current[e.instanceId];
    if (id === undefined) return;
    e.stopPropagation();
    if (click) useViewer.getState().select({ kind: "item", id });
    else {
      hover.current = id;
      invalidate();
    }
  }
  return (
    <>
      <Labels labels={labels} />
      {quality !== "performance" && (
        <ContactPads mesh={contacts} capacity={capacity} />
      )}
      <instancedMesh
        ref={outlines}
        args={[undefined, undefined, capacity]}
        frustumCulled={false}
        raycast={() => null}
      >
        <primitive object={asset.body} attach="geometry" />
        <meshBasicMaterial side={THREE.BackSide} />
      </instancedMesh>
      <instancedMesh
        ref={boxes}
        args={[asset.body, asset.bodyMaterial, capacity]}
        boundingSphere={sphere}
        frustumCulled={false}
        onClick={(e) => hit(e, true)}
        onPointerMove={(e) => hit(e, false)}
        onPointerOut={() => {
          hover.current = null;
          invalidate();
        }}
      />
      <instancedMesh
        ref={marks}
        args={[asset.geometry, asset.material, capacity]}
        frustumCulled={false}
        raycast={() => null}
      />
    </>
  );
}
