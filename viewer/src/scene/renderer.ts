import * as THREE from "three";
let software: boolean | undefined;
/** Hardware GPUs get MSAA. The user's quality setting controls the drawing buffer separately. */
export function isSoftwareRenderer() {
  if (software !== undefined) return software;
  const probe = document.createElement("canvas");
  const context = probe.getContext("webgl2", { antialias: false });
  const info = context?.getExtension("WEBGL_debug_renderer_info");
  software = !!(
    context &&
    info &&
    /swiftshader|llvmpipe|software/i.test(
      String(context.getParameter(info.UNMASKED_RENDERER_WEBGL)),
    )
  );
  context?.getExtension("WEBGL_lose_context")?.loseContext();
  return software;
}
export function sceneRenderer(defaults: THREE.WebGLRendererParameters) {
  return new THREE.WebGLRenderer({
    ...defaults,
    antialias: !isSoftwareRenderer(),
    powerPreference: "high-performance",
  });
}
