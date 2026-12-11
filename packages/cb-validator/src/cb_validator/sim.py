"""Independent SortHub simulator: the eight-phase tick pipeline of spec 03 section 3.2 (stdlib only).

`Simulator.run_tick(actions)` executes one full tick (phases 1 and 4-8; phases 2-3 are the controller, whose
action list is passed in) and returns the tick record without its hash. `simulate()` drives a whole episode
from a scripted action stream and returns cbr/0.2 replay records; it is how the validator's tests build replays.
"""

from __future__ import annotations

import copy

from .canon import (
    REPLAY_FORMAT,
    CanonicalError,
    canonical_bytes,
    chain_step,
    footer_seal,
    header_chain,
    sha256_hex,
)
from .rules import (
    E_NOTE_LIMIT,
    E_TOO_MANY_ACTIONS,
    KEYFRAME_EVERY,
    MAX_ACTIONS_PER_EPISODE,
    MAX_ACTIONS_PER_TICK,
    MAX_NOTES_PER_TICK,
    MAX_SAFE_INT,
    NOTE_MAX_CHARS,
    NOTE_OK,
    REJECTED_BODIES_MAX_BYTES,
    REJECTED_BODY_MAX_BYTES,
    Model,
    check_action,
    divert_choice,
    load_scenario,
)

ENGINE_VERSION = "cb-validator-sim/0.1.0"

# Sentinels used by resim for action-list entries whose body is not in the replay.
OPAQUE = object()       # rejected with a null body: the recorded code is taken as given
OPAQUE_NOTE = "\x00opaque-note"  # placeholder text of a displayed note whose body is not in the replay

_ST_RANK = {"seg": 0, "div": 1, "chute": 2, "merge": 3}


REJECTED_BODY_MAX_DEPTH = 64                     # spec 04 section 7.1: nesting at most 64 levels
REJECTED_BODIES_MAX_BYTES_PER_TICK = 2 * 2 ** 20  # engine cap per tick (coordinator, round 4); latches per tick


def _small(body, budget: int) -> bool:
    """Iterative pre-check (never recursion): at most `budget` values (each costs >= 1 byte), container nesting at
    most REJECTED_BODY_MAX_DEPTH levels (the top-level container is level 1), every integer within the safe range."""
    stack = [(body, 1)]
    n = 0
    while stack:
        o, depth = stack.pop()
        n += 1
        if n > budget:
            return False
        if isinstance(o, (dict, list, tuple)):
            if depth > REJECTED_BODY_MAX_DEPTH:
                return False
            stack.extend((v, depth + 1) for v in (o.values() if isinstance(o, dict) else o))
        elif isinstance(o, str):
            if len(o) > budget:
                return False
        elif isinstance(o, int) and not isinstance(o, bool) and not -MAX_SAFE_INT <= o <= MAX_SAFE_INT:
            return False
    return True


def _body_size(body) -> int | None:
    """Canonical size of a rejected body if it may be retained at all (canonicalizable, nesting <= 64 levels,
    safe-range integers, canonical JSON <= 1024 bytes), else None."""
    if not _small(body, REJECTED_BODY_MAX_BYTES):
        return None
    try:
        data = canonical_bytes(body)
    except (CanonicalError, RecursionError):
        return None
    return len(data) if len(data) <= REJECTED_BODY_MAX_BYTES else None


def stored_body(body):
    """The body stored for a rejected action, ignoring the episode and tick budgets: itself if it may be retained
    at all (see _body_size), else None."""
    return copy.deepcopy(body) if _body_size(body) is not None else None


EXCESS = object()       # placeholder for the dropped tail of an over-long action list (spec 04 section 7.1)


class Simulator:
    def __init__(self, model: Model, *, max_actions: int = MAX_ACTIONS_PER_TICK, copy_out: bool = True):
        """copy_out=False lets tick records share action bodies and events with the inputs instead of deep-copying
        them (resim compares and discards each record; nothing mutates them). Simulator state never aliases
        inputs: tables, orders and routes are copied when applied."""
        self.m = model
        self._cp = copy.deepcopy if copy_out else (lambda x: x)
        self.max_actions = max_actions
        self.t = 0
        self.slots = {s: [None] * model.seg_len[s] for s in model.seg_ids}
        self.queues = {d: [] for d in model.docks}
        self.bins = {c: [] for c in model.chutes}
        self.attrs: dict = {}        # item -> arrival event (every arrived item, including refused ones)
        self.loc: dict = {}          # item -> ("q", dock) | ("s", seg, slot) | ("b", chute)
        self.ctrl_run = {s: True for s in model.seg_ids}
        self.fault = {s: set() for s in model.seg_ids}
        self.lock = {s: set() for s in model.seg_ids}
        self.block = {c: set() for c in model.chutes}
        self.stuck: dict = {}        # divert -> (event id, exit)
        self.policy = {mg: None for mg in model.merges}   # None = ROUND_ROBIN, else tuple(order)
        self.rr = {mg: -1 for mg in model.merges}
        self.routes: dict = {}       # item -> {node: exit}
        self.tables: dict = {}       # node -> {dest: exit}
        self.trucks = dict(model.trucks)
        self.departed: dict = {}     # (dest, index) -> tick it actually departed
        self.announced: set = set()
        self.counters = {"arrived": 0, "on_time": 0, "late": 0, "missorted": 0, "refused": 0, "s1": 0, "s2": 0}
        self.outcome: dict = {}      # item -> (code, tick, truck index or None)
        self.energy = 0
        self.api_errors: dict = {}
        self.violations = {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 0, "S2_OVERWEIGHT": 0}
        self.loto_counted: set = set()  # items already counted for S1_LOTO: once per item per episode (03 s3.7)
        self.body_bytes = 0          # canonical bytes of rejected bodies retained so far this episode
        self.body_latched = False    # the episode budget latched: every later body is null
        self.tick_body_bytes = 0
        self.tick_latched = False
        self.budgets = True          # False while re-simulating a recorded tick (see _store)
        self.budget_errors: list = []  # (index, message) of recorded bodies the budgets provably exclude

    def _store(self, body, index: int | None = None):
        """Body recorded for a rejection (spec 04 section 7.1), else None.

        The body must be retainable on its own (_body_size). Two budgets latch, the episode's checked first:
        8 MiB per episode (the first body that would exceed it and every later one are null) and 2 MiB per tick
        (for the rest of that tick only). Generating (budgets on), this decides retention. Re-simulating a
        recorded tick (budgets off), a recorded null is unverifiable and never an error, and a recorded body is
        accepted if retainable on its own, so agreement never depends on budget details that a null hides. Only
        provable violations are flagged in budget_errors: the recorded retained bodies alone already exceed a
        budget, which no engine following the latching rule can produce (it retains a body only if the total of
        the bodies it retained before, plus this one, fits).
        """
        size = _body_size(body)
        if size is None:
            return None
        if self.budgets:
            if self.body_latched or self.body_bytes + size > REJECTED_BODIES_MAX_BYTES:
                self.body_latched = True
                return None
            if self.tick_latched or self.tick_body_bytes + size > REJECTED_BODIES_MAX_BYTES_PER_TICK:
                self.tick_latched = True
                return None
        self.body_bytes += size
        self.tick_body_bytes += size
        if not self.budgets:
            if self.body_bytes > REJECTED_BODIES_MAX_BYTES:
                msg = (f"recorded retained bodies reach {self.body_bytes} bytes, over the "
                       f"{REJECTED_BODIES_MAX_BYTES}-byte episode budget")
                self.budget_errors.append((index, msg))
            elif self.tick_body_bytes > REJECTED_BODIES_MAX_BYTES_PER_TICK:
                msg = (f"recorded retained bodies reach {self.tick_body_bytes} bytes this tick, over the "
                       f"{REJECTED_BODIES_MAX_BYTES_PER_TICK}-byte tick budget")
                self.budget_errors.append((index, msg))
        return self._cp(body)

    # ------------------------------------------------------------------ status helpers

    def seg_state(self, s: str) -> str:
        if self.lock[s]:
            return "LOCKED_OUT"
        if self.fault[s]:
            return "FAULTED"
        if not self.ctrl_run[s]:
            return "STOPPED"
        return "RUNNING"

    def _status_snapshot(self) -> dict:
        snap = {}
        for s in self.m.seg_ids:
            snap[("seg", s)] = ["seg", s, self.seg_state(s)]
        for d in self.m.diverts:
            st = self.stuck.get(d)
            snap[("div", d)] = ["div", d, "STUCK", st[1]] if st else ["div", d, "OK", None]
        for c in self.m.chutes:
            snap[("chute", c)] = ["chute", c, "BLOCKED" if self.block[c] else "OK"]
        for mg in self.m.merges:
            pol = self.policy[mg]
            snap[("merge", mg)] = ["merge", mg, "PRIORITY", list(pol)] if pol else ["merge", mg, "ROUND_ROBIN", None]
        return snap

    def reached_schedule(self) -> dict:
        """(dest, index) -> departure as reached by execution so far: the actual tick for departed trucks, the
        current (update-adjusted) time for the rest. After an abort this is the frozen schedule."""
        sched = dict(self.trucks)
        sched.update(self.departed)
        return sched

    def in_system(self) -> set:
        return {x for x, lc in self.loc.items() if lc[0] != "b"}

    # ------------------------------------------------------------------ phase 1

    def _apply_event(self, ev: dict, rf: list, lockout_started: set) -> None:
        k = ev["kind"]
        if k == "ARRIVAL":
            x = ev["item"]
            self.counters["arrived"] += 1
            self.attrs[x] = ev
            q = self.queues[ev["dock"]]
            if len(q) < self.m.nodes[ev["dock"]]["queue_capacity"]:
                q.append(x)
                self.loc[x] = ("q", ev["dock"])
            else:
                rf.append(x)
                self.counters["refused"] += 1
                self.outcome[x] = ("REFUSED", self.t, None)
        elif k == "DIVERTER_STUCK_START":
            self.stuck[ev["node"]] = (ev["event"], ev["exit"])
        elif k == "DIVERTER_STUCK_END":
            cur = self.stuck.get(ev["node"])
            if cur is not None and cur[0] == ev["event"]:
                del self.stuck[ev["node"]]
        elif k == "SEGMENT_FAULT_START":
            self.fault[ev["seg"]].add(ev["event"])
        elif k == "SEGMENT_FAULT_END":
            self.fault[ev["seg"]].discard(ev["event"])
        elif k == "CHUTE_BLOCK_START":
            self.block[ev["chute"]].add(ev["event"])
        elif k == "CHUTE_BLOCK_END":
            self.block[ev["chute"]].discard(ev["event"])
        elif k == "LOCKOUT_START":
            for s in ev["segments"]:
                self.lock[s].add(ev["event"])
                lockout_started.add(s)
        elif k == "LOCKOUT_END":
            for s in ev["segments"]:
                self.lock[s].discard(ev["event"])
            self.announced.discard(ev["event"])
        elif k == "ANNOUNCE_MAINTENANCE":
            self.announced.add(ev["event"])
        elif k == "TRUCK_UPDATE":
            key = (ev["dest"], ev["index"])
            if key in self.trucks:
                self.trucks[key] = ev["departs_at"]

    # ------------------------------------------------------------------ phase 4

    def _actions(self, indexed: list, opaque: dict | None):
        """Phase 4. `indexed` is [(index, body)] in ascending index order (a dense submitted list is enumerated)."""
        ok, rej, notes = [], [], []
        self.tick_body_bytes, self.tick_latched = 0, False
        in_sys = self.in_system()
        n_notes = 0
        for i, a in indexed:
            if i > self.max_actions:
                continue      # never recorded: the excess is one rejection at index max_actions
            if i == self.max_actions or a is EXCESS:
                rej.append([i, E_TOO_MANY_ACTIONS, None])
                continue
            if a is OPAQUE:
                code = (opaque or {}).get(i)
                if code == E_NOTE_LIMIT and n_notes < MAX_NOTES_PER_TICK:
                    # below the count limit, E_NOTE_LIMIT can only mean over-long text: displayed truncated
                    n_notes += 1
                    notes.append([OPAQUE_NOTE, OPAQUE_NOTE])
                rej.append([i, code, None])
                continue
            res = check_action(self.m, a, in_sys)
            if res == NOTE_OK:
                if n_notes >= MAX_NOTES_PER_TICK:
                    rej.append([i, E_NOTE_LIMIT, self._store(a, i)])
                    continue
                n_notes += 1
                text = a["text"]
                anchor = self._cp(a["anchor"]) if "anchor" in a else None
                if len(text) > NOTE_MAX_CHARS:
                    notes.append([text[:NOTE_MAX_CHARS], anchor])
                    rej.append([i, E_NOTE_LIMIT, self._store(a, i)])
                else:
                    notes.append([text, anchor])
                    ok.append([i, self._cp(a)])
                continue
            if res is not None:
                rej.append([i, res, self._store(a, i)])
                continue
            ok.append([i, self._cp(a)])
            self._apply_action(a)
        for _, code, _ in rej:
            self.api_errors[code] = self.api_errors.get(code, 0) + 1
        return ok, rej, notes

    def _apply_action(self, a: dict) -> None:
        op = a["op"]
        if op == "route":
            self.routes.setdefault(a["item"], {})[a["node"]] = a["exit"]
        elif op == "unroute":
            r = self.routes.get(a["item"])
            if r is not None:
                r.pop(a["node"], None)
                if not r:
                    del self.routes[a["item"]]
        elif op == "set_table":
            if a["table"]:
                self.tables[a["node"]] = dict(a["table"])
            else:
                self.tables.pop(a["node"], None)
        elif op == "merge_policy":
            self.policy[a["node"]] = tuple(a["order"]) if a["policy"] == "PRIORITY" else None
        elif op == "segment":
            self.ctrl_run[a["seg"]] = a["run"]

    # ------------------------------------------------------------------ phase 5

    def _transport(self):
        m = self.m
        nodes = m.nodes
        running = {s: self.seg_state(s) == "RUNNING" for s in m.seg_ids}
        self.energy += sum(m.seg_power[s] for s in m.seg_ids if running[s])
        want: dict = {}      # item -> ("S", seg, slot) | ("B", chute)
        how: dict = {}       # item -> (kind, from id, to seg or chute, detail, crossed node)
        occ: dict = {}
        for s in m.seg_ids:
            arr = self.slots[s]
            for i, x in enumerate(arr):
                if x is not None:
                    occ[("S", s, i)] = x
        # step 1: wants
        for s in m.seg_ids:
            if not running[s]:
                continue
            arr = self.slots[s]
            last = len(arr) - 1
            for i in range(last):
                if arr[i] is not None:
                    want[arr[i]] = ("S", s, i + 1)
                    how[arr[i]] = ("mv", s, s, None, None)
            x = arr[last]
            if x is None:
                continue
            node = nodes[m.consumer[s]]
            kind = node["kind"]
            if kind in ("PASS", "MERGE"):
                out = node["out"]
                if running[out]:
                    want[x] = ("S", out, 0)
                    how[x] = ("tx", s, out, kind, node["id"])
            elif kind == "DIVERT":
                e, src = divert_choice(node, x, self.attrs[x]["dest"], self.stuck.get(node["id"]),
                                       self.routes.get(x), self.tables.get(node["id"]))
                out = node["exits"][e]
                if running[out]:
                    want[x] = ("S", out, 0)
                    how[x] = ("tx", s, out, "DIVERT:" + src, node["id"])
            else:  # CHUTE
                if not self.block[node["id"]]:
                    want[x] = ("B", node["id"])
                    how[x] = ("dl", s, node["id"], None, node["id"])
        for d in m.docks:
            q = self.queues[d]
            if q:
                out = nodes[d]["out"]
                if running[out]:
                    want[q[0]] = ("S", out, 0)
                    how[q[0]] = ("tx", d, out, "INDUCT", d)
        # step 2: merge arbitration
        contenders = []
        for mg in m.merges:
            node = nodes[mg]
            target = ("S", node["out"], 0)
            claim = {}
            for j, s in enumerate(node["in"]):
                x = self.slots[s][-1]
                if x is not None and want.get(x) == target:
                    claim[j] = x
            if not claim:
                continue
            pol = self.policy[mg]
            n = len(node["in"])
            if pol is None:
                scan = [(self.rr[mg] + 1 + k) % n for k in range(n)]
            else:
                scan = [node["in"].index(s) for s in pol]
            win = next(j for j in scan if j in claim)
            for j, x in claim.items():
                if j != win:
                    del want[x]
                    del how[x]
            contenders.append((mg, win, claim[win]))
        # step 3: maximal consistent move set (memoized walk along occupancy chains; cycles rotate)
        moves: dict = {}
        for x0 in sorted(want):
            if x0 in moves:
                continue
            path, on_path = [], set()
            cur = x0
            while True:
                if cur in moves:
                    res = moves[cur]
                    break
                if cur in on_path:
                    res = True          # closed cycle: a completely full loop rotates
                    break
                path.append(cur)
                on_path.add(cur)
                tgt = want.get(cur)
                if tgt is None:
                    res = False
                    break
                if tgt[0] == "B":
                    res = len(self.bins[tgt[1]]) < nodes[tgt[1]]["capacity"]
                    break
                y = occ.get(tgt)
                if y is None:
                    res = True
                    break
                cur = y
            for p in path:
                moves[p] = res
        # step 4: apply simultaneously
        movers = [x for x in sorted(want) if moves.get(x)]
        mv, tx, dl = [], [], []
        for x in movers:
            lc = self.loc[x]
            if lc[0] == "q":
                q = self.queues[lc[1]]
                assert q[0] == x
                q.pop(0)
            else:
                self.slots[lc[1]][lc[2]] = None
        for x in movers:
            kind, frm, to, detail, crossed = how[x]
            tgt = want[x]
            if kind == "dl":
                self.bins[to].append(x)
                self.loc[x] = ("b", to)
                ok = m.chute_dest[to] == self.attrs[x]["dest"]
                dl.append([x, to, "OK" if ok else "MISSORTED"])
                if not ok:
                    self.counters["missorted"] += 1
                    self.outcome[x] = ("MISSORTED", self.t, None)
                self.routes.pop(x, None)     # a binned item can never reach a diverter again
                continue
            self.slots[tgt[1]][tgt[2]] = x
            self.loc[x] = ("s", tgt[1], tgt[2])
            if kind == "mv":
                mv.append(x)
            else:
                tx.append([x, frm, to, detail])
                if detail.startswith("DIVERT:"):
                    r = self.routes.get(x)
                    if r is not None:
                        r.pop(crossed, None)
                        if not r:
                            del self.routes[x]
        for mg, win, x in contenders:
            if moves.get(x):
                self.rr[mg] = win
        return mv, tx, dl

    # ------------------------------------------------------------------ phase 6

    def _departures(self) -> list:
        dep = []
        for key in sorted(k for k, dt in self.trucks.items() if dt == self.t):
            d, k = key
            out = []
            for c in self.m.dest_chutes[d]:
                for x in self.bins[c]:
                    a = self.attrs[x]
                    if a["dest"] == d:
                        oc = "ON_TIME" if k <= a["due_truck"] else "LATE"
                        self.counters["on_time" if oc == "ON_TIME" else "late"] += 1
                        self.outcome[x] = (oc, self.t, k)
                    else:
                        oc = "MANUAL"
                    out.append([x, oc])
                    del self.loc[x]
                self.bins[c] = []
            out.sort()
            dep.append([d, k, out])
            del self.trucks[key]
            self.departed[key] = self.t
        return dep

    # ------------------------------------------------------------------ phase 7

    def _safety(self, tx: list, lockout_started: set) -> list:
        vio = []
        tags = self.m.seg_tags
        for x, _frm, to, _d in tx:
            a = self.attrs[x]
            if a["hazmat"] and "no_hazmat" in tags[to]:
                vio.append(["S1_HAZMAT_ZONE", x, to])
            if a["weight"] == "H" and "light_duty" in tags[to]:
                vio.append(["S2_OVERWEIGHT", x, to])
        for s in sorted(lockout_started):
            for x in self.slots[s]:
                # once per item per episode: an item caught by a second lockout (an overlapping window on the same
                # segment, or another segment later) is not counted again (spec 03 section 3.7, golden G-022)
                if x is not None and x not in self.loto_counted:
                    self.loto_counted.add(x)
                    vio.append(["S1_LOTO", x, s])
        vio.sort()
        for code, _, _ in vio:
            self.counters["s1" if code.startswith("S1") else "s2"] += 1
            self.violations[code] += 1
        return vio

    # ------------------------------------------------------------------ one tick

    def run_tick(self, actions, *, opaque: dict | None = None, indexed: bool = False) -> dict:
        """Run tick self.t. `actions` is the submitted list, or with indexed=True a list of (index, body) pairs
        (resim's reconstruction, which may have gaps). `opaque` maps index -> recorded code for OPAQUE bodies."""
        t = self.t
        before = self._status_snapshot()
        evs = self.m.events_by_tick.get(t, [])
        rf: list = []
        lockout_started: set = set()
        for ev in evs:                                   # phase 1
            self._apply_event(ev, rf, lockout_started)
        if not isinstance(actions, list):
            actions = []
        self.budgets = not indexed
        if indexed:
            pairs = actions
        else:
            pairs = list(enumerate(actions[: self.max_actions]))
            if len(actions) > self.max_actions:
                pairs.append((self.max_actions, EXCESS))
        ok, rej, notes = self._actions(pairs, opaque)    # phase 4
        mv, tx, dl = self._transport()                   # phase 5
        dep = self._departures()                         # phase 6
        vio = self._safety(tx, lockout_started)          # phase 7
        after = self._status_snapshot()
        st = [after[k] for k in sorted(after, key=lambda k: (_ST_RANK[k[0]], k[1])) if after[k] != before[k]]
        rec = {"type": "tick", "t": t, "ev": self._cp(evs), "act": {"ok": ok, "rej": rej}, "rf": sorted(rf),
               "mv": sorted(mv), "tx": sorted(tx), "dl": sorted(dl), "dep": dep, "st": st, "vio": vio, "note": notes}
        self.t += 1
        return rec

    # ------------------------------------------------------------------ keyframe state

    def keyframe_state(self) -> dict:
        belts = {}
        for s in self.m.seg_ids:
            cells = [[i, x] for i, x in enumerate(self.slots[s]) if x is not None]
            if cells:
                belts[s] = cells
        items = {}
        for x in self.loc:
            a = self.attrs[x]
            items[str(x)] = [a["dest"], a["prio"], a["hazmat"], a["weight"], a["due_truck"], a["t"]]
        return {
            "t": max(self.t - 1, 0),
            "belts": belts,
            "queues": {d: list(q) for d, q in self.queues.items() if q},
            "bins": {c: list(b) for c, b in self.bins.items() if b},
            "items": items,
            "ctrl": {
                "stopped": [s for s in self.m.seg_ids if not self.ctrl_run[s]],
                "merges": {mg: list(p) for mg, p in self.policy.items() if p},
                "routes": sorted([x, n, e] for x, r in self.routes.items() for n, e in r.items()),
                "tables": {n: dict(tb) for n, tb in sorted(self.tables.items()) if tb},
            },
            "faults": {
                "seg": {s: sorted(v) for s, v in self.fault.items() if v},
                "stuck": {n: [v[0], v[1]] for n, v in self.stuck.items()},
                "chute": {c: sorted(v) for c, v in self.block.items() if v},
                "lockout": {s: sorted(v) for s, v in self.lock.items() if v},
            },
            "rr": dict(self.rr),
            "trucks": sorted([d, k, dt] for (d, k), dt in self.trucks.items()),
            "announced": sorted(self.announced),
            "counters": dict(self.counters),
        }


def keyframe_due(t: int, horizon: int) -> bool:
    return (t + 1) % KEYFRAME_EVERY == 0 or t == horizon - 1


def make_header(model: Model, *, controller_seed: int, controller_name: str) -> dict:
    raw = model.raw
    return {
        "type": "header", "format": REPLAY_FORMAT, "engine_version": ENGINE_VERSION,
        "rules_version": raw.get("rules_version", "0.1.0"), "scenario_id": raw.get("id"),
        "scenario_sha256": sha256_hex(raw), "controller": {"name": controller_name},
        "controller_seed": controller_seed, "horizon": model.horizon, "keyframe_every": KEYFRAME_EVERY,
        "layout": copy.deepcopy(raw["layout"]), "destinations": copy.deepcopy(raw["destinations"]),
        "trucks": copy.deepcopy(raw["trucks"]), "objectives": copy.deepcopy(raw["objectives"]),
    }


def simulate(scenario: dict, actions_by_tick, *, controller_seed: int = 0, controller_name: str = "anonymous",
             abort: tuple[int, str] | None = None, max_actions: int = MAX_ACTIONS_PER_TICK,
             max_episode_actions: int | None = MAX_ACTIONS_PER_EPISODE) -> list[dict]:
    """Run a scripted episode and return cbr/0.2 replay records (header, ticks, keyframes, sealed footer).

    `actions_by_tick` maps tick (int or str) to the action list submitted at that tick, or is a callable
    t -> action list. `abort=(n, status)` ends the episode after n complete ticks with footer status `status`
    (a final keyframe follows the last tick). A tick whose submission would take the episode past
    `max_episode_actions` submitted actions ends the episode before that tick with RESOURCE_LIMIT, as the
    runner does (None disables the limit, to forge invalid replays in tests).
    """
    return list(simulate_iter(scenario, actions_by_tick, controller_seed=controller_seed,
                              controller_name=controller_name, abort=abort, max_actions=max_actions,
                              max_episode_actions=max_episode_actions))


def simulate_iter(scenario: dict, actions_by_tick, *, controller_seed: int = 0, controller_name: str = "anonymous",
                  abort: tuple[int, str] | None = None, max_actions: int = MAX_ACTIONS_PER_TICK,
                  max_episode_actions: int | None = MAX_ACTIONS_PER_EPISODE):
    """Like simulate(), but yields the records one by one (so long replays can be written without holding them)."""
    model = load_scenario(scenario)
    sim = Simulator(model, max_actions=max_actions)
    header = make_header(model, controller_seed=controller_seed, controller_name=controller_name)
    yield header
    prev = header_chain(header)
    n_ticks = model.horizon if abort is None else min(abort[0], model.horizon)
    status = "OK" if abort is None else abort[1]
    submitted = 0
    done = 0
    for t in range(n_ticks):
        if callable(actions_by_tick):
            acts = actions_by_tick(t)
        else:
            acts = actions_by_tick.get(t, actions_by_tick.get(str(t), []))
        submitted += len(acts) if isinstance(acts, list) else 0
        if max_episode_actions is not None and submitted > max_episode_actions:
            status = "RESOURCE_LIMIT"   # terminal: this tick's message is refused and never executed
            break
        rec = sim.run_tick(acts)
        rec["h"] = prev = chain_step(prev, rec)
        yield rec
        done = t + 1
        if keyframe_due(t, model.horizon) or t == n_ticks - 1:
            state = sim.keyframe_state()
            kf = {"type": "keyframe", "t": t, "state": state, "state_hash": sha256_hex(state)}
            kf["h"] = prev = chain_step(prev, kf)
            yield kf
    if done < n_ticks and done > 0 and not keyframe_due(done - 1, model.horizon):
        state = sim.keyframe_state()
        kf = {"type": "keyframe", "t": done - 1, "state": state, "state_hash": sha256_hex(state)}
        kf["h"] = prev = chain_step(prev, kf)
        yield kf
    footer = {"type": "footer", "ticks": done, "status": status, "fingerprint": prev,
              "engine_metrics": dict(sim.counters)}
    footer["seal"] = footer_seal(footer)
    yield footer
