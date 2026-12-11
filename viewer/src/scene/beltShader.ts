/**
 * The belt shader. Compact chevrons use world-space dimensions, independent of parcel slot length.
 * They ride the recorded running clock and are bright only on a RUNNING belt (status 0):
 * a stopped, faulted or locked-out belt keeps dim chevrons, so a still frame tells a moving belt from a standing one.
 */
export const CHEVRON_STRENGTH = { running: 0.82, stopped: 0.18 } as const;

export const BELT_VERTEX = `attribute float slotSize; attribute float offset; attribute float span; attribute float phase; attribute float status; attribute float picked;
varying float vSlotSize; varying float vOffset; varying vec2 vUv; varying float vSpan; varying float vPhase; varying float vStatus; varying float vPicked;
void main(){vSlotSize=slotSize;vOffset=offset;vUv=uv;vSpan=span;vPhase=phase;vStatus=status;vPicked=picked;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}`;

export const BELT_FRAGMENT = `varying float vSlotSize; varying float vOffset; varying vec2 vUv; varying float vSpan; varying float vPhase; varying float vStatus; varying float vPicked;
void main(){
 float along=vUv.y*vSpan+vOffset; float roller=step(.90,fract(along*1.65));
 vec3 c=mix(vec3(.055,.085,.10),vec3(.11,.16,.19),roller);
 if(vStatus>0.5)c=vec3(.19,.30,.40)+roller*.065;
 float stripe=step(.5,fract(along*.7+vUv.x));
 if(vStatus>1.5)c=mix(vec3(.87,.32,.29),vec3(.95,.94,.89),stripe);
 if(vStatus>2.5)c=mix(vec3(.05,.065,.07),vec3(.92,.67,.16),stripe);
 float slot=along/max(vSlotSize,.001);
 float divider=step(.965,fract(slot));
 c=mix(c,vec3(.57,.67,.70),divider*.65);
 // Physical spacing and shape: a long parcel slot must never stretch the marking.
 float mark=mod(along-vPhase*vSlotSize,3.2);
 float across=abs(vUv.x-.5);
 float edge=abs(mark-(.70-across*1.1));
 float arrow=(1.-smoothstep(.045,.045+fwidth(along),edge))*(1.-smoothstep(.30,.34,across));
 float moving=step(vStatus,.5);
 c=mix(c,vec3(.43,.57,.60),arrow*(moving*${CHEVRON_STRENGTH.running}+(1.-moving)*${CHEVRON_STRENGTH.stopped}));
 if(vUv.x<.055||vUv.x>.945)c=vec3(.22,.30,.34);
 if(vPicked>.5&&(vUv.x<.08||vUv.x>.92))c=vec3(.90,.97,1.);
 c=mix(c/12.92,pow((c+.055)/1.055,vec3(2.4)),step(vec3(.04045),c));
 gl_FragColor=vec4(c,1.);
 #include <tonemapping_fragment>
 #include <colorspace_fragment>
}`;
