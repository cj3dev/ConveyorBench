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
uniform sampler2D surfaceMap;
void main(){
 float along=vUv.y*vSpan+vOffset;
 float travel=along-vPhase*vSlotSize;
 float footprint=max(.0001,fwidth(along));
 float rim=min(vUv.x,1.-vUv.x);
 float grain=texture2D(surfaceMap,vec2(vUv.x,travel/1.65)).a-.5;
 // Recessed rubber slats and smoother longitudinal wear tracks, filtered at a distance.
 float roller=(1.-smoothstep(.0,.018+footprint,abs(fract(along*1.65)-.5)/1.65))*min(1.,.04/footprint);
 vec3 c=vec3(.132,.169,.192)+grain*.098;
 c+=.035*(1.-smoothstep(.01,.105,abs(rim-.23)));
 c-=roller*.064;
 c*=.77+.23*smoothstep(.04,.23,rim);
 if(vStatus>0.5)c=vec3(.19,.30,.40)+roller*.065;
 float stripe=step(.5,fract(along*.7+vUv.x));
 if(vStatus>1.5)c=mix(vec3(.87,.32,.29),vec3(.95,.94,.89),stripe);
 if(vStatus>2.5)c=mix(vec3(.05,.065,.07),vec3(.92,.67,.16),stripe);
 float slot=along/max(vSlotSize,.001);
 float divider=(1.-smoothstep(.0,.012+fwidth(slot),abs(fract(slot+.5)-.5)))*min(1.,.055/max(.0001,fwidth(slot)));
 c=mix(c,vec3(.57,.67,.70),divider*.5);
 // Physical spacing and shape: a long parcel slot must never stretch the marking.
 float mark=mod(travel,3.2);
 float across=abs(vUv.x-.5);
 float edge=abs(mark-(.70-across*1.1));
 float arrow=(1.-smoothstep(.036,.036+footprint,edge))*(1.-smoothstep(.28,.34,across))*min(1.,.16/footprint);
 float moving=step(vStatus,.5);
 c=mix(c,vec3(.46,.59,.63),arrow*(moving*${CHEVRON_STRENGTH.running}+(1.-moving)*${CHEVRON_STRENGTH.stopped}));
 if(rim<.055)c=vec3(.235,.30,.34)+.14*smoothstep(.018,.04,rim);
 if(vPicked>.5&&(vUv.x<.08||vUv.x>.92))c=vec3(.90,.97,1.);
 c=mix(c/12.92,pow((c+.055)/1.055,vec3(2.4)),step(vec3(.04045),c));
 gl_FragColor=vec4(c,1.);
 #include <tonemapping_fragment>
 #include <colorspace_fragment>
}`;
