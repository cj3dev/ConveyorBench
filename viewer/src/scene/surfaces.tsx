import { createContext, useContext, useEffect, useMemo, type ReactNode } from "react";
import * as THREE from "three";
import { PRESETS, type Quality } from "./quality";

/** One tile, four independent linear material channels. All scales wrap at the same seam. */
export function surfacePixels(size: number) {
  const pixels = new Uint8ClampedArray(size * size * 4);
  let seed = 7521;
  const sample = () => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296 - 0.5;
  };
  // Periodic value noise. Precompute the lattice so neighbouring tiles share the edge samples.
  const layer = (n: number) => {
    const grid = Float32Array.from({ length: n * n }, sample);
    const scale = n / size,
      mask = n - 1;
    return (x: number, y: number) => {
      const fx = x * scale,
        fy = y * scale;
      const i = Math.floor(fx),
        j = Math.floor(fy);
      const u = fx - i,
        v = fy - j,
        a = u * u * (3 - 2 * u),
        b = v * v * (3 - 2 * v);
      const left = i & mask,
        right = (i + 1) & mask,
        top = (j & mask) * n,
        bottom = ((j + 1) & mask) * n;
      return (
        (grid[top + left]! * (1 - a) + grid[top + right]! * a) * (1 - b) +
        (grid[bottom + left]! * (1 - a) + grid[bottom + right]! * a) * b
      );
    };
  };
  const cloud = layer(8),
    wear = layer(32),
    tooth = layer(128);
  for (let y = 0; y < size; y++) {
    const brush = sample() * 86;
    for (let x = 0; x < size; x++) {
      const p = (y * size + x) * 4;
      const stain = cloud(x, y),
        mottling = wear(x, y),
        pulp = tooth(x, y);
      const grain = sample(),
        fleck = sample();
      pixels[p] = 128 + stain * 82 + mottling * 54 + pulp * 44 + grain * 72 - (fleck > 0.483 ? 78 : 0);
      pixels[p + 1] = 128 + brush + mottling * 60 + grain * 36;
      pixels[p + 2] = 128 + pulp * 66 + mottling * 20 + fleck * 88 + (grain > 0.46 ? 40 : 0);
      pixels[p + 3] = 128 + grain * 108 + mottling * 29 + ((x + y) % 4 < 2 ? 18 : -18);
    }
  }
  return new Uint8Array(pixels.buffer);
}

function makeTile(quality: Quality) {
  const { texture: size, anisotropy } = PRESETS[quality];
  const tile = new THREE.DataTexture(surfacePixels(size), size, size);
  tile.name = "Concrete / steel / paper / rubber";
  tile.wrapS = tile.wrapT = THREE.RepeatWrapping;
  tile.generateMipmaps = true;
  tile.magFilter = THREE.LinearFilter;
  tile.minFilter = THREE.LinearMipmapLinearFilter;
  tile.anisotropy = anisotropy;
  tile.needsUpdate = true;
  return { quality, tile };
}

const SurfaceContext = createContext<ReturnType<typeof makeTile> | null>(null);
export function Surfaces({ quality, children }: { quality: Quality; children: ReactNode }) {
  const value = useMemo(() => makeTile(quality), [quality]);
  useEffect(() => () => value.tile.dispose(), [value]);
  return <SurfaceContext.Provider value={value}>{children}</SurfaceContext.Provider>;
}
export function useSurfaces() {
  const result = useContext(SurfaceContext);
  if (!result) throw new Error("Missing scene surfaces");
  return result;
}

/** Longitudinal UVs follow the rail around corners. Box faces use their actual instance dimensions. */
export function Metal({ rail = false }: { rail?: boolean }) {
  const { tile, quality } = useSurfaces();
  const material = useMemo(() => {
    const m = new THREE.MeshPhongMaterial({
      vertexColors: rail,
      specular: "#475563",
      shininess: 28,
    });
    m.customProgramCacheKey = () => (rail ? "rail-grain" : "case-grain");
    m.onBeforeCompile = (shader) => {
      shader.uniforms.finish = { value: tile };
      shader.vertexShader =
        (rail ? "attribute float faceWidth;\n" : "") +
        "varying vec2 vMetal; varying vec2 vExtent;\n" +
        shader.vertexShader;
      const coords = rail
        ? "vMetal=uv; vExtent=vec2(0.,faceWidth);"
        : `vec3 dim=vec3(length(instanceMatrix[0].xyz),length(instanceMatrix[1].xyz),length(instanceMatrix[2].xyz));
           vec2 size=abs(normal.x)>.5?dim.zy:abs(normal.y)>.5?dim.xz:dim.xy;
           vMetal=uv*size;
           vExtent=size;`;
      shader.vertexShader = shader.vertexShader.replace(
        "#include <begin_vertex>",
        "#include <begin_vertex>\n" + coords,
      );
      shader.fragmentShader =
        "uniform sampler2D finish; varying vec2 vMetal; varying vec2 vExtent;\n" + shader.fragmentShader;
      shader.fragmentShader = shader.fragmentShader.replace(
        "#include <color_fragment>",
        `#include <color_fragment>
        float grain=texture2D(finish,vMetal*vec2(.35,1.3)).g-.5;
        vec2 edgeDist=min(vMetal,vExtent-vMetal);
        float dist=${rail ? "edgeDist.y" : "min(edgeDist.x,edgeDist.y)"};
        float lip=(1.-smoothstep(.004,.028+fwidth(dist),dist))*(1.-smoothstep(.018,.12,fwidth(dist)));
        diffuseColor.rgb *= 1.+grain*.38;
        diffuseColor.rgb += lip*.09;
        ${
          rail
            ? `
        // Flush fasteners sit on the narrow rail tops. Fade them out before they become speckles.
        float pitch=mod(vMetal.x+.6,2.4)-1.2;
        float radius=length(vec2(pitch,vMetal.y-.065));
        float footprint=max(.0001,fwidth(vMetal.x)+fwidth(vMetal.y));
        float screw=(1.-smoothstep(.017,.032+footprint*.35,radius))*(1.-smoothstep(.036,.16,footprint));
        if(abs(vExtent.y-.13)<.001) diffuseColor.rgb*=1.-screw*.66;
        `
            : ""
        }
      `,
      );
    };
    return m;
  }, [tile, rail]);
  useEffect(() => () => material.dispose(), [material]);
  return quality === "performance" ? (
    <meshLambertMaterial vertexColors={rail} />
  ) : (
    <primitive object={material} attach="material" />
  );
}
