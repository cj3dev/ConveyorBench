import { useEffect, useMemo } from "react";
import * as THREE from "three";
import type { LayoutGeometry } from "./layoutGeometry";
import { useSurfaces } from "./surfaces";

/** Baked floor occlusion for stationary machinery only. No animation, per-frame lights or shadow pass. */
function floorMask(geo: LayoutGeometry, width: number, depth: number, resolution: number) {
  const c = document.createElement("canvas");
  const scale = resolution / Math.max(width, depth);
  c.width = Math.max(1, Math.round(width * scale));
  c.height = Math.max(1, Math.round(depth * scale));
  const ctx = c.getContext("2d");
  if (!ctx) throw new Error("Floor texture context unavailable");
  ctx.fillStyle = "white";
  ctx.fillRect(0, 0, c.width, c.height);
  ctx.scale(c.width / width, c.height / depth);
  ctx.translate(width / 2 - geo.bounds.center[0], depth / 2 - geo.bounds.center[2] - 1);
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  const paths = new Path2D();
  for (const seg of geo.segments.values()) {
    seg.points.forEach(([x, , z], index) => {
      if (index === 0) paths.moveTo(x, z);
      else paths.lineTo(x, z);
    });
  }
  ctx.strokeStyle = ctx.fillStyle = "#000";
  // A soft contact directly below the frame, plus a short shadow away from the key light.
  for (const [extent, opacity, offset] of [
    [4.6, 0.045, 0],
    [3.7, 0.075, 0],
    [3, 0.11, 0],
    [2.4, 0.18, 0.36],
    [2, 0.24, 0.52],
    [1.8, 0.21, 0],
  ] as const) {
    ctx.save();
    ctx.translate(offset, offset * 0.75);
    ctx.globalAlpha = opacity;
    ctx.lineWidth = extent;
    ctx.stroke(paths);
    ctx.restore();
  }
  const texture = new THREE.CanvasTexture(c);
  texture.name = "Static conveyor shadows";
  texture.anisotropy = 4;
  return texture;
}

const VERTEX = `varying vec2 vUv;
void main(){
  vUv=uv;
  gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);
}`;

// The UV scale is fixed in world units, independent of the plant dimensions.
const FRAGMENT = `uniform sampler2D finish;
uniform sampler2D occlusion;
uniform vec2 extent;
varying vec2 vUv;
void main(){
  vec2 p = (vUv-.5)*extent;
  vec2 pixel=max(fwidth(p),vec2(.0001));
  float broad=texture2D(finish, p/29.).r-.5;
  float fine=texture2D(finish, p/5.7).r-.5;
  // Cast concrete panels, with a rebated expansion joint and a narrow highlight.
  vec2 side=(fract((p+.46)/6.)-.5)*6.;
  vec2 seam=1.-smoothstep(vec2(0.),pixel+.018,abs(side));
  vec2 fade=min(vec2(1.),.058/pixel);
  vec2 edge=1.-smoothstep(vec2(0.),pixel+.016,abs(side-.06));
  float panel=texture2D(finish,(floor((p+.46)/6.+.5)+.5)/32.).r;
  vec3 c=vec3(.385,.447,.475);
  c+=broad*.106+fine*.068+(panel-.5)*.032;
  c-=.114*max(seam.x*fade.x,seam.y*fade.y);
  c+=.058*max(edge.x*fade.x,edge.y*fade.y);
  // A bank of high windows creates broad pools of diffuse light across the slab.
  float sky=cos((p.x+.27*p.y)*.243);
  float daylight=.5+.5*sky;
  c+=vec3(.052,.049,.043)*daylight*daylight;
  vec2 room=(vUv-.5)*2.;
  c*=1.-.19*smoothstep(.15,1.52,dot(room,room));
  c*=mix(.12,1.,texture2D(occlusion,vUv).r);
  gl_FragColor=sRGBTransferEOTF(vec4(c,1.));
  #include <colorspace_fragment>
}`;

export function Floor({ geo, width, depth }: { geo: LayoutGeometry; width: number; depth: number }) {
  const { quality, tile } = useSurfaces();
  const resolution = quality === "performance" ? 512 : quality === "balanced" ? 1024 : 2048;
  const mask = useMemo(() => floorMask(geo, width, depth, resolution), [geo, width, depth, resolution]);
  useEffect(() => () => mask.dispose(), [mask]);
  const uniforms = useMemo(
    () => ({
      extent: { value: new THREE.Vector2(width, depth) },
      finish: { value: tile },
      occlusion: { value: mask },
    }),
    [width, depth, tile, mask],
  );
  return (
    <mesh
      position={[geo.bounds.center[0], -0.015, geo.bounds.center[2] + 1]}
      rotation={[-Math.PI / 2, 0, 0]}
      raycast={() => null}
    >
      <planeGeometry args={[width, depth]} />
      <shaderMaterial uniforms={uniforms} vertexShader={VERTEX} fragmentShader={FRAGMENT} />
    </mesh>
  );
}
