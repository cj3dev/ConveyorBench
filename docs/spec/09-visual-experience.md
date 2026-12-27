# 09 — Visual experience proposal

Deliverable 9 of the Phase 0 specification. Status: **proposed**.

> **Recommendation (summary)**
> - **Look:** a clean, stylized industrial diorama, toy-like and readable at a glance, rendered in the browser with React Three Fiber. A perspective "showcase" camera and an orthographic **top-down analysis mode** share one scene.
> - **Colour means state, never decoration.** Packages default to *status* colours (on track / at risk / late / missorted). Hazmat, heavy and express items always carry an **icon**, so meaning never depends on colour alone.
> - **Every replay answers "what happened and why" in two clicks:** a run summary card, an event timeline with jump-to markers, an inspector with each item's full decision history, and deterministic, template-based incident narratives generated from the trace. No LLM storytelling in the scientific record.
> - **The viewer is a pure consumer of replays.** It never re-simulates and is verified against keyframe hashes, so a frame rate or rendering bug can never change a result.
> - **Fun lives in a separate layer:** achievements, incident-notice cards, cheeky copy. It is visibly labelled "for fun" and never mixed with metrics.
> - **V0.1** ships a functional replay viewer with procedural geometry. **V1** adds the comparison view, leaderboard, custom model kit and visual identity polish.

**Prior art.** Replay viewers are not new: PLCWorld's replay viewer, CodeClash's trajectory viewer, ALE-Bench's visualizers, Battlecode's TypeScript client and League of Robot Runners' PlanViz all exist ([01](01-prior-art.md)). ConveyorBench does not claim novelty for replays. What it adds is a viewer whose state is **hash-verified against the evaluated trace**, and that explains **why** each decision happened (decision sources, controller notes, deterministic incident narratives).

## 1. Experience goals

| Goal | Concretely |
| --- | --- |
| Understand outcomes fast | From the summary card, one click to the first failure moment, with the camera already framing it |
| Make constraints visible | Restricted zones, lockouts and faults are visible on the floor before anything goes wrong |
| Make controller decisions legible | Each diverter crossing shows *why* the item went that way (`ITEM` instruction / `TABLE` / `DEFAULT` / `STUCK`), plus any controller `note` |
| Make it enjoyable | Satisfying motion, charming models, playful copy, all secondary to clarity |
| Stay honest | What the viewer shows is reconstructed from the evaluated trace and verified; nothing is re-simulated or embellished |

## 2. Visual approach: alternatives

| Option | Advantages | Disadvantages |
| --- | --- | --- |
| **3D diorama with a top-down orthographic mode** | Engaging showcase *and* analysis clarity in one renderer; matches the brief's "explore a factory in 3D" | More engineering than 2D; needs discipline about clutter |
| 2D top-down canvas only | Cheapest; maximally clear | Fails the brief's central 3D requirement; less shareable |
| 2.5D isometric sprites | Charming; low GPU cost | Asset-heavy; awkward camera freedom; rotation means re-drawing sprites |

**Recommendation: a 3D diorama with an orthographic analysis mode.**

## 3. Visual language

### 3.1 Scene

| Element | Representation |
| --- | --- |
| Floor | Concrete panels with expansion joints, diffuse light and contact shadows. Marked zones keep their hatched borders and labels in expert view. |
| Belts | Dark rubber with **animated chevrons** showing direction and brushed steel rails. Chevrons dim and freeze when a segment stops. |
| Diverters / merges | Chunky low-poly blocks with a **status beacon** (green OK, amber warning, red STUCK) and a small arrow showing the exit just taken |
| Inbound docks | Roll-up doors with a queue gauge |
| Chutes | Bins with a fill gauge and destination label; a truck bay behind each destination group |
| Trucks | Drive away at departure with a loaded/missed counter popping above them |

### 3.2 Packages

| Attribute | Encoding |
| --- | --- |
| Status (default colour mode) | Cream = on track; amber = at risk (slack below threshold); red = will be late; magenta outline = missorted. Okabe-Ito-derived, colour-blind-safe palette |
| Destination (alternate colour mode) | Toggle colours by destination group, with a legend; labels on hover |
| Hazmat | Black-and-yellow diamond decal on top, always visible |
| Heavy (`H`) | Kettlebell decal and a slightly squatter box |
| Express | Lightning decal |
| Selected / followed | White outline plus a route trail (past path solid, instructed future path dashed) |

### 3.3 Plant states and events

| State or event | Representation |
| --- | --- |
| Segment faulted | Red flashing stripes, a spark particle burst at onset, frozen chevrons |
| Segment locked out (maintenance) | Yellow-black hazard tape, a padlock icon, and a technician figure during the window. The window shows as an upcoming countdown once announced |
| Segment stopped by controller | Blue-grey tint, frozen chevrons |
| Diverter stuck | Red beacon and a jammed-flap animation |
| Chute blocked | Red bar across the bin mouth |
| Congestion overlay (toggle) | Segment tint by occupancy ratio, sequential colour map |
| **S1 violation** | A red pulse ring at the location, an "S1" badge over the item, a red timeline marker, and a camera nudge if "follow incidents" is on |
| S2 violation | Amber ring and marker |
| Controller note | Speech-bubble marker at its anchor; text in the inspector |

## 4. Layout of the replay screen

```
┌──────────────────────────────────────────────────────────────────────────────────────────┐
│ ConveyorBench · SortHub · hidden-id #042 · DISRUPT · tier T2 · Claude Code / attempt 2    │
│ [Summary] [Replay] [Compare (V1)]          Colour: (●Status ○Destination)  View: (●3D ○Top)│
├──────────────────────────────────────────────────────────────┬───────────────────────────┤
│                                                              │ INSPECTOR                 │
│                                                              │ Item #1532                │
│                 3D FACTORY VIEWPORT                          │ D07 · EXPRESS · ⚠ hazmat  │
│                                                              │ arrived t=717 · due t=1800│
│                                                              │ path IN1→M0→DV1→DV2→s12   │
│                                                              │ DV2: exit 1 (ITEM, t=809) │
│                                                              │ ⛔ S1 HAZMAT_ZONE t=810    │
│                                                              │ note: "short-cut to D07"  │
├──────────────────────────────────────────────────────────────┴───────────────────────────┤
│ ▶ ❚❚  ⏮ ⏭   0.25× 1× 4× 16× 64×    t = 812 / 3600   ━━━━━━━━━━●━━━━━━━━━━━━━━━━━━━━━━━━━━│
│ events:  ▲ fault DV5 (1200)   ◆ S1 hazmat (810)   ■ truck D07 (1800)   ✎ notes (12)        │
├──────────────────────────────────────────────────────────────────────────────────────────┤
│ AT PLAYHEAD  on-time 96.1% · express 98.4% · missort 0.2% · S1 1 · S2 0 · in system 214  │
│              backlog ▁▂▃▅▇▅▃▂  throughput ▅▅▆▆▇▇▆▅                                         │
└──────────────────────────────────────────────────────────────────────────────────────────┘
```

**Run summary card** (the default landing view for a run):

- the outcome, SUCCESS or FAIL, with the objectives that failed shown in red against their thresholds;
- key metrics;
- violations by code;
- flags (`nondeterministic`, `timing_sensitive`);
- "jump to" buttons: first S1, largest backlog, fault onset, the worst-delayed item.

## 5. Interactions

| Interaction | Behaviour |
| --- | --- |
| Playback | Play/pause; speed 0.25×–64×; scrub; step ±1 tick; jump to previous/next event (keys `J`/`K`) |
| Camera | Orbit/pan/zoom; presets: *Overview*, *Top-down*, *Follow item*, *Focus node*. Clicking a timeline event flies the camera to it (instant cut in reduced-motion mode) |
| Inspect | Click an item, segment, node or chute → inspector with attributes, live state, history and decision sources |
| Follow | "Follow item" keeps the camera on an item and draws its route trail; "follow incidents" auto-frames violations and faults during playback |
| Explain | "Why?" on any item or violation opens the deterministic incident narrative (§6.2) |
| Filter | Show only hazmat / express / late items; dim the rest |
| Share | URL encodes run, tick, camera and selection, so anyone can open the exact moment |

## 6. Truthfulness and explanation

### 6.1 Rendering never changes results

- Playback time τ is a float. The displayed state is the replay state at `floor(τ)`, with package positions **interpolated** toward `floor(τ)+1` purely for smooth motion. Nothing flows back into the state.
- A Node-side conformance test reconstructs every keyframe from deltas and compares `state_hash`es ([07](07-architecture.md) §7). A mismatch fails CI.
- The viewer refuses to load a replay whose hash chain is broken. It displays the validator verdict and release version on the summary card.

### 6.2 Deterministic incident narratives

Template-based explanations are generated from the trace by the same code as `cb explain` ([04](04-controller-api.md) §10). For example:

> *t = 810 — The controller sent hazmat item #1532 over the Staff Canteen Bridge (s12), a `no_hazmat` segment → **S1_HAZMAT_ZONE**. The main line to D07 was 9 ticks longer and was open at the time.*

> *t = 1200–1650 — Diverter DV5 stuck on exit 1. The backlog rose from 38 to 141 items; 22 express items missed truck D07#1; recovery (backlog < 50) at t = 1720.*

Narratives come from trace facts and documented rules only. An optional LLM "commentator" may exist later as an **entertainment** feature, clearly labelled, never stored with results and never shown on the scientific views.

## 7. The fun layer (separate from science)

- Scenario titles and flavour text ("Black Friday at 3 a.m.", "Who left the canteen door open?").
- An **incident notice board** styled like a factory sign: "DAYS SINCE LAST HAZMAT INCIDENT: 0".
- **Achievements** computed from the same records, for example:

  | Achievement | Earned by |
  | --- | --- |
  | *Zero-Defect Shift* | 100 % on-time with zero violations |
  | *Recirculation Royalty* | Most loop laps |
  | *The Intern Has Been Located* | Recovering within 60 ticks of a fault |

- Copy guideline: humour in titles, empty states and tooltips. **Never** in metric labels, thresholds, violation names or anything a reader could misread as a measurement. Fun panels carry a "for fun" tag and live in their own UI region.

## 8. Comparison and leaderboard (V1)

- **Compare view:** two replays of the *same* scenario.
  - Split-screen with a synchronized playhead, or a single scene with run B as translucent "ghost" packages.
  - A divergence finder jumps to the first tick where outcomes differ.
  - A metric-delta strip.
- **Leaderboard:**
  - Track A and Track B tabs (never merged).
  - Columns: system, k, SR with a CI bar, FG, safe-completion rate, shift drop, cost (Track A), and a **rank band** instead of a single rank.
  - Statistically tied systems share a band visually.
  - Each system page shows a performance profile by family and tier, attempt list, and best/worst replays.
- **Mobile:** view-only replays with reduced effects; the leaderboard is fully usable.

## 9. Accessibility and performance

| Area | Target |
| --- | --- |
| Colour | Colour-blind-safe palette; every colour encoding has an icon, pattern or motion counterpart |
| Motion | Reduced-motion mode: no camera flights, no particles, no flashing (faults use static stripes) |
| Keyboard | Full playback and navigation from the keyboard |
| Non-visual access | Summary card, event list, inspector and narratives are ordinary DOM text, readable without the canvas |
| Rendering budget (V0.1) | ≤ 300 items, instanced (one draw per item class), belts merged per segment, ≤ 100 draw calls; ≥ 60 fps on a mid-range laptop |
| Rendering budget (V1) | ≤ 2,000 items; level-of-detail for decals |
| Loading | Replay parsed in a Web Worker; 1-hour replay ≤ 5 MB compressed, ≤ 300 MB memory |

## 10. Assets and tooling

### Display settings in V0.1

The **Graphics** menu shows the actual 3D drawing resolution. Text and controls stay at the browser's
native resolution. The viewer scales from the scene's CSS size and caps the total pixels and each dimension
(8,192 px). The setting changes the drawing buffer in place, preserving the camera, selection and playback time.

| Quality | Maximum scale | Pixel budget | Material tile | Floor shadow map |
| --- | ---: | ---: | ---: | ---: |
| Performance | 0.75× | 1,600,000 | 128² | 512 px |
| Balanced (default) | 1.25× | 3,600,000 | 512² | 1,024 px |
| High | 2× | 8,294,400 | 1,024² | 2,048 px |

The tile packs four procedurally generated surfaces. Coordinates follow the rails through bends and
the individual faces of each carton. A separate floor texture follows the actual conveyor layout.
Balanced and High add rounded parcels, brushed metal and shadows under moving objects.
Performance uses simpler geometry and lighting. All three keep the status markings.

The viewer raises long return and bypass belts where they cross the lower lanes. This height is a
visual aid. Every slot keeps its original position on the floor plan and its recorded timing.

**Location labels** hides optional wayfinding. Warnings and the current selection keep their labels.
**Reduce motion** uses the same control as the expert view. The tab remembers only the quality and location
preferences in session storage when available. They never enter a replay, a share link or the score.

### Rendering and checks

- **V0.1:** fully procedural geometry from the scenario layout: extruded belts along polylines, primitive-based machines, decals as textures. Good lighting and materials do most of the work. No hand-modelled levels.
- **V1:** a small custom low-poly kit (diverter, merge, dock, chute, truck, technician) authored in Blender and exported as compressed glTF. The visual identity (logo, palette, type) is decided in Phase 3.
- **Visual QA:**
  - Playwright DOM assertions in CI. The host has no GPU or fonts, so tests assert DOM state, not pixels.
  - Screenshot critique rounds by a vision-capable reviewer model.
  - A manual check on real hardware before each release.

## 11. Scope by version

| Feature | V0.1 | V1 |
| --- | --- | --- |
| Replay loading, 3D scene, top-down mode | ✔ | ✔ |
| Playback controls, timeline, inspector, follow | ✔ | ✔ |
| Run summary card and incident narratives | ✔ | ✔ |
| Status/destination colour modes, filters | ✔ | ✔ |
| Congestion overlay | – | ✔ |
| Compare view and divergence finder | – | ✔ |
| Leaderboard and system profiles | – | ✔ |
| Custom glTF model kit, identity polish, sound (off by default) | – | ✔ |
| Live streaming of running evaluations | – | Optional (the NDJSON format already streams) |
| Achievements / incident board | Basic | ✔ |
