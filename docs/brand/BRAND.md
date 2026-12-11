# ConveyorBench brand

**Name.** ConveyorBench, one word, capital C and B. The plant inside it is called SortHub. Packages and commands
use `conveyorbench` and `cb`. Dated records from before the rename (November 2026) say FactoryBench and `fb`. A few byte strings also keep the old
name on purpose, because changing them would change the practice days or break recorded hashes: the practice key, the
key-derivation prefix, the labels of generator versions 0.1 to 0.4 and the scenario file tag `fb-scenario/0.1`.

**One line.** Can an AI write the software that runs a sorting plant?

**Short description.** A benchmark where AI coding systems write the controller for a simulated parcel-sorting
plant. The program is then tested alone on days it has never seen, with safety as a hard gate.

**Mark.** A belt, a diverter and the lane that leaves it, with one parcel about to be sorted: the single decision
the benchmark is about. Files: [`mark.svg`](mark.svg) (square, for icons), [`logo.svg`](logo.svg) (mark and
name) and [`banner.svg`](banner.svg) (the animated README banner). The viewer draws the same mark (`viewer/src/ui/Icons.tsx`, `BrandMark`).

**Colours.** Taken from the viewer.

| Use | Colour |
| --- | --- |
| Accent (the diverted lane, links, highlights) | `#8ab4f8` |
| Background | `#0b0d11` |
| Belt and hairlines | `#3a4250`, `#262b33` |
| Text on dark | `#e9eaec` |
| Passed / safe | `#4fb286` |
| Critical safety break | `#e04b3c` |

**Type.** The reader's own system font. No font files are shipped.

**Voice.** Plain words. Say what was measured and what was not. No "first", "best" or "tamper-proof"; state the
check that was run and its result.

**Not cleared.** A bounded public search found no other project named ConveyorBench. That is not a trademark
clearance.
