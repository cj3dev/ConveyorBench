"""Task V1: independent re-simulation of replays, including trace-mutation tests (spec 03 section 7)."""

import copy
import gzip
import json

import pytest
from cb_validator.canon import sha256_hex
from cb_validator.resim import read_replay, resimulate
from cb_validator.sim import simulate
from cbv_helpers import RICH_ACTIONS, assert_valid, rechain, rich_scenario, ticks_of, worked_example


@pytest.fixture(scope="module")
def rich():
    scn = rich_scenario()
    recs = simulate(scn, RICH_ACTIONS, controller_name="rich-test")
    return scn, recs


def first_tick(recs, pred):
    for r in recs:
        if r.get("type") == "tick" and pred(r):
            return r
    raise AssertionError("replay lacks the feature this mutation needs")


def errors_for(scn, recs, rechain_after=True):
    if rechain_after:
        recs = rechain(recs)
    rep = resimulate(scn, recs)
    return rep.errors


# ------------------------------------------------------------------ clean replays


def test_rich_replay_is_schema_valid_and_resimulates_clean(rich):
    scn, recs = rich
    assert_valid("Scenario", scn)
    for r in recs:
        assert_valid("ReplayRecord", r)
    rep = resimulate(scn, recs)
    assert rep.errors == []
    assert rep.per_tick_mismatches == 0
    assert_valid("KeyframeState", rep.final_state)
    assert rep.final_state == [r for r in recs if r["type"] == "keyframe"][-1]["state"]
    # the opaque (null-body) rejection at tick 100 is an info note, not an error
    assert any("unverifiable" in i for i in rep.infos)


def test_rich_replay_exercises_the_mechanics(rich):
    _, recs = rich
    ticks = ticks_of(recs)
    tx_details = {tx[3] for r in ticks for tx in r["tx"]}
    assert tx_details >= {"INDUCT", "MERGE", "PASS", "DIVERT:ITEM", "DIVERT:TABLE", "DIVERT:DEFAULT", "DIVERT:STUCK"}
    vios = {v[0] for r in ticks for v in r["vio"]}
    assert vios == {"S1_HAZMAT_ZONE", "S2_OVERWEIGHT", "S1_LOTO"}
    assert any(r["rf"] for r in ticks)
    assert any(d[2] == "MISSORTED" for r in ticks for d in r["dl"])
    outcomes = {o for r in ticks for dep in r["dep"] for _, o in dep[2]}
    assert outcomes >= {"ON_TIME", "LATE", "MANUAL"}
    assert {c for r in ticks for _, c, _ in r["act"]["rej"]} == {"E_EXIT_RANGE", "E_UNKNOWN_OP", "E_SCHEMA"}
    assert [r["t"] for r in recs if r["type"] == "keyframe"] == [59, 119, 129]


def test_resim_accepts_gzip_file(tmp_path, rich):
    _, recs = rich
    p = tmp_path / "r.cbr.jsonl.gz"
    with gzip.open(p, "wt", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n")
    assert read_replay(p) == recs
    p2 = tmp_path / "r.cbr.jsonl"
    p2.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    assert read_replay(p2) == recs


# ------------------------------------------------------------------ mutation tests (each must be caught)


def test_mutation_teleport_transfer(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: any(tx[3] == "DIVERT:TABLE" for tx in r["tx"]))
    tx = next(tx for tx in r["tx"] if tx[3] == "DIVERT:TABLE")
    tx[2] = "s8" if tx[2] != "s8" else "s6"
    errs = errors_for(scn, recs)
    assert any(f"tick {r['t']}" in e and "tx" in e for e in errs), errs


def test_mutation_teleport_in_keyframe(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    kf = next(r for r in recs if r["type"] == "keyframe")
    seg_id, cells = next(iter(sorted(kf["state"]["belts"].items())))
    item = cells[0][1]
    del cells[0]
    if not cells:
        del kf["state"]["belts"][seg_id]
    kf["state"]["belts"].setdefault("s9", []).append([2, item])
    kf["state"]["belts"]["s9"].sort()
    kf["state_hash"] = sha256_hex(kf["state"])
    errs = errors_for(scn, recs)
    assert any("keyframe" in e and "59" in e for e in errs), errs


def test_mutation_double_occupancy(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    # claim an item advanced although its next cell stayed occupied: find a tick where some belt item did not move
    r = first_tick(recs, lambda r: r["t"] == 40)
    kf_state = next(x for x in recs if x["type"] == "keyframe")["state"]
    assert kf_state  # sanity
    moved = set(r["mv"]) | {tx[0] for tx in r["tx"]} | {d[0] for d in r["dl"]}
    # pick any item present on a belt at tick 40 that did not move: add it to mv (two items now share a slot)
    from cb_validator.rules import load_scenario
    from cb_validator.sim import Simulator
    sim = Simulator(load_scenario(scn))
    for t in range(40):
        sim.run_tick(RICH_ACTIONS.get(t, []))
    belts = sim.keyframe_state()["belts"]
    stuck = sorted(i for cells in belts.values() for _, i in cells if i not in moved)
    assert stuck, "need a non-moving belt item at tick 40"
    r["mv"] = sorted(r["mv"] + [stuck[0]])
    errs = errors_for(scn, recs)
    assert any("tick 40" in e and "mv" in e for e in errs), errs


def test_mutation_double_occupancy_keyframe(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    kf = next(r for r in recs if r["type"] == "keyframe")
    belts = kf["state"]["belts"]
    seg_id = next(s for s, cells in sorted(belts.items()) if len(cells) >= 2)
    belts[seg_id][1][0] = belts[seg_id][0][0]
    kf["state_hash"] = sha256_hex(kf["state"])
    assert errors_for(scn, recs)


def test_mutation_skipped_arrival(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: r["t"] > 0 and any(e["kind"] == "ARRIVAL" for e in r["ev"]))
    r["ev"] = [e for e in r["ev"] if e["kind"] != "ARRIVAL"]
    errs = errors_for(scn, recs)
    assert any(f"tick {r['t']}" in e and "ev" in e for e in errs), errs


def test_mutation_wrong_outcome(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: any(o == "ON_TIME" for d in r["dep"] for _, o in d[2]))
    for d in r["dep"]:
        for pair in d[2]:
            if pair[1] == "ON_TIME":
                pair[1] = "LATE"
                break
    errs = errors_for(scn, recs)
    assert any(f"tick {r['t']}" in e and "dep" in e for e in errs), errs


def test_mutation_wrong_exit_source(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: any(tx[3] == "DIVERT:ITEM" for tx in r["tx"]))
    for tx in r["tx"]:
        if tx[3] == "DIVERT:ITEM":
            tx[3] = "DIVERT:DEFAULT"
    errs = errors_for(scn, recs)
    assert any(f"tick {r['t']}" in e and "tx" in e for e in errs), errs


def test_mutation_missing_violation(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: any(v[0] == "S1_LOTO" for v in r["vio"]))
    r["vio"] = [v for v in r["vio"] if v[0] != "S1_LOTO"]
    errs = errors_for(scn, recs)
    assert any(f"tick {r['t']}" in e and "vio" in e for e in errs), errs


def test_mutation_extra_violation(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: r["t"] == 3)
    r["vio"] = r["vio"] + [["S2_OVERWEIGHT", 1, "s3"]]
    errs = errors_for(scn, recs)
    assert any("tick 3" in e and "vio" in e for e in errs), errs


def test_mutation_broken_hash_chain(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: r["t"] == 17)
    r["h"] = "0" * 64
    errs = errors_for(scn, recs, rechain_after=False)
    assert any("tick 17" in e and "hash chain" in e for e in errs), errs


def test_mutation_content_change_without_rechain_breaks_chain(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: r["t"] == 17)
    r["note"] = [["sneaky", None]]
    errs = errors_for(scn, recs, rechain_after=False)
    assert any("hash chain" in e for e in errs) and any("note" in e for e in errs), errs


def test_mutation_reordered_events(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: len(r["ev"]) >= 2)
    r["ev"] = list(reversed(r["ev"]))
    errs = errors_for(scn, recs)
    assert any(f"tick {r['t']}" in e and "ev" in e for e in errs), errs


def test_mutation_wrong_rejection_code(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: any(c == "E_EXIT_RANGE" for _, c, _ in r["act"]["rej"]))
    for rej in r["act"]["rej"]:
        if rej[1] == "E_EXIT_RANGE":
            rej[1] = "E_UNKNOWN_NODE"
    errs = errors_for(scn, recs)
    assert any(f"tick {r['t']}" in e and "act" in e for e in errs), errs


def test_mutation_rejected_action_moved_to_accepted(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: any(c == "E_EXIT_RANGE" for _, c, _ in r["act"]["rej"]))
    rej = next(x for x in r["act"]["rej"] if x[1] == "E_EXIT_RANGE")
    r["act"]["rej"].remove(rej)
    r["act"]["ok"] = sorted(r["act"]["ok"] + [[rej[0], rej[2]]], key=lambda x: x[0])
    assert errors_for(scn, recs)


def test_mutation_accepted_action_dropped(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: r["t"] == 25)
    r["act"]["ok"] = r["act"]["ok"][1:]
    assert errors_for(scn, recs)


def test_mutation_wrong_merge_winner(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: any(tx[3] == "MERGE" for tx in r["tx"]))
    for tx in r["tx"]:
        if tx[3] == "MERGE":
            tx[1] = "s2" if tx[1] != "s2" else "s1"
    assert errors_for(scn, recs)


def test_mutation_refusal_and_missort(rich):
    scn, recs = rich
    a = copy.deepcopy(recs)
    r = first_tick(a, lambda r: r["rf"])
    r["rf"] = []
    assert errors_for(scn, a)
    b = copy.deepcopy(recs)
    r = first_tick(b, lambda r: any(d[2] == "MISSORTED" for d in r["dl"]))
    for d in r["dl"]:
        d[2] = "OK"
    assert errors_for(scn, b)


def test_mutation_status_change(rich):
    scn, recs = rich
    recs = copy.deepcopy(recs)
    r = first_tick(recs, lambda r: r["st"])
    r["st"] = []
    assert errors_for(scn, recs)


def test_mutation_footer_and_header(rich):
    scn, recs = rich
    a = copy.deepcopy(recs)
    a[-1]["engine_metrics"]["on_time"] += 1
    assert any("footer" in e for e in errors_for(scn, a))
    b = copy.deepcopy(recs)
    b[-1]["ticks"] = 129
    assert any("footer" in e for e in errors_for(scn, b))
    c = copy.deepcopy(recs)
    c[0]["scenario_sha256"] = "f" * 64
    assert any("header" in e for e in errors_for(scn, c))
    d = copy.deepcopy(recs)
    d[-1]["fingerprint"] = "a" * 64
    assert any("fingerprint" in e for e in errors_for(scn, d, rechain_after=False))


def test_mutation_keyframe_hash_and_placement(rich):
    scn, recs = rich
    a = copy.deepcopy(recs)
    kf = next(r for r in a if r["type"] == "keyframe")
    kf["state_hash"] = "b" * 64
    assert any("state_hash" in e for e in errors_for(scn, a))
    b = [r for r in copy.deepcopy(recs) if not (r["type"] == "keyframe" and r["t"] == 59)]
    assert any("keyframe" in e for e in errors_for(scn, b))


def test_mutation_truncated_or_reordered_records(rich):
    scn, recs = rich
    assert any("footer" in e for e in errors_for(scn, copy.deepcopy(recs[:-1])))
    swapped = copy.deepcopy(recs)
    swapped[5], swapped[6] = swapped[6], swapped[5]
    assert errors_for(scn, swapped)
    assert errors_for(scn, copy.deepcopy(recs[:40] + recs[41:]))


def test_garbage_records_never_crash(rich):
    scn, recs = rich
    junk_sets = [
        [], [recs[0]], ["not a dict"], [recs[0], {"type": "tick"}], [recs[0], {"type": "tick", "t": 0, "act": 5}],
        [recs[0], dict(recs[1], act={"ok": [[0]], "rej": [["x", 1, 2]]})],
        [recs[0], dict(recs[1], mv="abc", tx=[[1]], dep=[None])], [recs[0], {"type": "wat"}],
        [recs[0]] + [recs[1]] * 3, [{"type": "footer"}],
    ]
    for junk in junk_sets:
        rep = resimulate(scn, copy.deepcopy(junk))
        assert rep.errors, junk


def test_invalid_scenario_is_reported_not_raised():
    scn = worked_example()
    scn["layout"]["segments"][0]["to"] = "DV1"
    rep = resimulate(scn, simulate(worked_example(), {}))
    assert rep.errors and "scenario" in rep.errors[0]


# ------------------------------------------------------------------ action reconstruction and aborted replays


def test_unverifiable_rejections_are_infos(rich):
    scn, recs = rich
    t100 = ticks_of(recs)[100]
    assert t100["act"]["rej"] == [[0, "E_SCHEMA", None], [1, "E_SCHEMA", "junk"]]
    rep = resimulate(scn, recs)
    assert rep.errors == [] and any("tick 100" in i for i in rep.infos)


def test_resim_handles_null_body_overlong_note():
    scn = worked_example()
    long = {"op": "note", "text": "z" * 2000}
    recs = simulate(scn, {1: [long, {"op": "note", "text": "ok"}]})
    t1 = ticks_of(recs)[1]
    assert t1["act"]["rej"] == [[0, "E_NOTE_LIMIT", None]]
    assert t1["note"] == [["z" * 200, None], ["ok", None]]
    assert resimulate(scn, recs).errors == []
    bad = copy.deepcopy(recs)
    ticks_of(bad)[1]["note"][0][0] = "w" * 200
    assert resimulate(scn, rechain(bad)).errors == []  # truncated text of an unrecorded body is unverifiable
    bad2 = copy.deepcopy(recs)
    ticks_of(bad2)[1]["note"][0][0] = "w" * 10
    assert resimulate(scn, rechain(bad2)).errors


def test_resim_too_many_actions():
    scn = worked_example()
    acts = [{"op": "note", "text": "a"}] * 3 + [{"op": "segment", "seg": "s1", "run": True}] * 10000
    recs = simulate(scn, {0: acts})
    assert resimulate(scn, recs).errors == []
    bad = copy.deepcopy(recs)
    rej = ticks_of(bad)[0]["act"]["rej"]
    assert rej[-1][1] == "E_TOO_MANY_ACTIONS"
    rej[-1][1] = "E_SCHEMA"
    assert resimulate(scn, rechain(bad)).errors


@pytest.mark.parametrize("keep_final_keyframe", [True, False])
def test_aborted_replay_resimulates(rich, keep_final_keyframe):
    scn, _ = rich
    recs = simulate(scn, RICH_ACTIONS, abort=(75, "CONTROLLER_CRASH"))
    assert recs[-1] == {**recs[-1], "type": "footer", "ticks": 75, "status": "CONTROLLER_CRASH"}
    assert [r["t"] for r in recs if r["type"] == "keyframe"] == [59, 74]
    if not keep_final_keyframe:
        recs = rechain([r for r in recs if not (r["type"] == "keyframe" and r["t"] == 74)])
    for r in recs:
        assert_valid("ReplayRecord", r)
    rep = resimulate(scn, recs)
    assert rep.errors == []
    assert rep.status == "CONTROLLER_CRASH" and rep.ticks == 75
    assert rep.final_state["t"] == 74


def test_short_replay_claiming_ok_is_an_error(rich):
    scn, _ = rich
    recs = simulate(scn, RICH_ACTIONS, abort=(75, "CONTROLLER_CRASH"))
    recs[-1]["status"] = "OK"
    assert any("footer" in e for e in resimulate(scn, recs).errors)


def test_extra_keyframe_in_ok_replay_is_an_error(rich):
    scn, _ = rich
    recs = simulate(scn, RICH_ACTIONS)
    kf = copy.deepcopy(next(r for r in recs if r["type"] == "keyframe"))
    idx = next(i for i, r in enumerate(recs) if r["type"] == "tick" and r["t"] == 10)
    kf["t"] = 10
    recs.insert(idx + 1, kf)
    assert resimulate(scn, rechain(recs)).errors


def test_zero_tick_aborted_replay(rich):
    scn, _ = rich
    recs = simulate(scn, {}, abort=(0, "CONTROLLER_CRASH"))
    assert [r["type"] for r in recs] == ["header", "footer"]
    rep = resimulate(scn, recs)
    assert rep.errors == []
    assert rep.final_state["counters"]["arrived"] == 0


def test_hostile_replay_resimulates_clean():
    nested = []
    for _ in range(3000):
        nested = [nested]
    junk = [nested, {"op": "route", "item": 1, "node": "DV1", "exit": 1.5}, "x" * 5000, None,
            {"op": "note", "text": "y" * 3000}, {"op": {"deep": nested}}, 10 ** 40, {"op": "note", "text": "ok"}]
    scn = worked_example()
    recs = simulate(scn, {0: [junk[i % len(junk)] for i in range(12000)]})
    rep = resimulate(scn, recs)
    assert rep.errors == []
    assert any("unverifiable" in i for i in rep.infos)


# ------------------------------------------------------------------ P2-7: anchors of notes whose body is null


def _long_note_replay(anchor):
    scn = worked_example()
    note = {"op": "note", "text": "y" * 1500}
    if anchor is not None:
        note["anchor"] = anchor
    recs = simulate(scn, {1: [note]})
    t1 = ticks_of(recs)[1]
    assert t1["act"]["rej"] == [[0, "E_NOTE_LIMIT", None]]      # over 1024 bytes: body not recorded
    assert t1["note"] == [["y" * 200, anchor]]
    return scn, recs


@pytest.mark.parametrize("anchor", [None, {"item": 1}, {"node": "DV1"}, {"seg": "s3"}])
def test_unrecorded_long_note_with_valid_anchor_is_clean(anchor):
    """Positive control (no false errors). The regression detector for the anchor check is its companion
    test_displayed_anchor_of_unrecorded_note_is_validated, which fails if the check in _notes_match is removed."""
    scn, recs = _long_note_replay(anchor)
    for r in recs:
        assert_valid("ReplayRecord", r)
    assert resimulate(scn, recs).errors == []


@pytest.mark.parametrize("bad", [{"item": 0}, {"item": 2 ** 53}, {"item": True}, {"item": 1.5}, {"bogus": "x"},
                                 {"node": "1bad"}, {"seg": ""}, {"node": "DV1", "seg": "s3"}, {}, "DV1", 7, []])
def test_displayed_anchor_of_unrecorded_note_is_validated(bad):
    scn, recs = _long_note_replay({"node": "DV1"})
    recs = copy.deepcopy(recs)
    ticks_of(recs)[1]["note"][0][1] = bad
    errs = errors_for(scn, recs)
    assert any(e.startswith("tick 1: note mismatch") for e in errs), errs


# ------------------------------------------------------------------ P2-6: header / footer metadata contracts

SHA_OK = "0123456789abcdef" * 4


def _meta_errors(mutate):
    scn = worked_example()
    recs = copy.deepcopy(simulate(scn, {}))
    mutate(recs[0], recs[-1])
    recs = rechain(recs)
    rep = resimulate(scn, recs)
    return rep, [r for r in recs]


@pytest.mark.parametrize("mutate,where", [
    (lambda h, f: h.update(rules_version=None), "header"),
    (lambda h, f: h.update(rules_version=1), "header"),
    (lambda h, f: h["controller"].update(submission_sha256="xyz"), "header"),
    (lambda h, f: h["controller"].update(submission_sha256=SHA_OK.upper()), "header"),
    (lambda h, f: h["controller"].update(submission_sha256=SHA_OK[:-1]), "header"),
    (lambda h, f: h["controller"].update(submission_sha256=None), "header"),
    (lambda h, f: h.update(engine_version=None), "header"),
    (lambda h, f: f["engine_metrics"].update(custom=-1), "footer"),
    (lambda h, f: f["engine_metrics"].update(custom=1.5), "footer"),
    (lambda h, f: f["engine_metrics"].update(custom=True), "footer"),
    (lambda h, f: f["engine_metrics"].update(custom="7"), "footer"),
    (lambda h, f: f["engine_metrics"].update(custom=2 ** 53), "footer"),
    (lambda h, f: f["engine_metrics"].update(counters={"arrived": 2}), "footer"),
    (lambda h, f: f.update(engine_metrics=[]), "footer"),
])
def test_header_and_footer_metadata_types_are_enforced(mutate, where):
    rep, recs = _meta_errors(mutate)
    from cbv_helpers import validator
    assert not validator("ReplayRecord").is_valid(recs[0] if where == "header" else recs[-1])
    assert any(e.startswith(where + ":") for e in rep.errors), rep.errors


def test_footer_fingerprint_must_be_sha256_even_without_a_chain():
    scn = worked_example()
    recs = copy.deepcopy(simulate(scn, {}))
    recs[0]["horizon"] = 1.5            # header not canonicalizable: the chain value stays unknown
    recs[-1]["fingerprint"] = "not-a-hash"
    errs = resimulate(scn, recs).errors
    assert any(e.startswith("footer: fingerprint") for e in errs), errs


def test_conforming_metadata_and_extra_engine_metrics_are_accepted():
    def mutate(h, f):
        h["controller"]["submission_sha256"] = SHA_OK
        h["rules_version"] = "0.1.1"
        f["engine_metrics"]["custom_metric"] = 3
    rep, recs = _meta_errors(mutate)
    for r in recs:
        assert_valid("ReplayRecord", r)
    assert rep.errors == []
    assert any("rules_version" in i for i in rep.infos)
    assert any("custom_metric" in i for i in rep.infos)


# ------------------------------------------------------------------ spec 04 (c2ac87c): excess actions, body budget


def test_excess_actions_are_one_null_body_rejection_and_nothing_else():
    scn = worked_example()
    acts = [{"op": "segment", "seg": "s1", "run": True}] * 10003
    recs = simulate(scn, {0: acts})
    assert ticks_of(recs)[0]["act"]["rej"] == [[10000, "E_TOO_MANY_ACTIONS", None]]
    rep = resimulate(scn, recs)
    assert rep.errors == [] and rep.sim.api_errors == {"E_TOO_MANY_ACTIONS": 1}
    # the pre-spec format (one rejection per excess index) is not what the runner records
    old = copy.deepcopy(recs)
    ticks_of(old)[0]["act"]["rej"].append([10001, "E_TOO_MANY_ACTIONS", None])
    assert any("tick 0" in e for e in errors_for(scn, old))
    # the excess rejection never carries a body
    body = copy.deepcopy(recs)
    ticks_of(body)[0]["act"]["rej"][0][2] = acts[0]
    assert any("tick 0: act mismatch" in e for e in errors_for(scn, body))


def test_rejected_bodies_stop_being_recorded_after_8_mib_per_episode():
    from cb_validator.canon import canonical_bytes
    from cb_validator.rules import REJECTED_BODIES_MAX_BYTES
    from cb_validator.sim import stored_body
    assert REJECTED_BODIES_MAX_BYTES == 8 * 2 ** 20
    scn = worked_example(horizon=12)
    body = {"op": "teleport", "pad": "p" * 990}
    size = len(canonical_bytes(body))
    assert size <= 1024 and stored_body(body) == body
    per_tick = 1000
    recs = simulate(scn, {t: [body] * per_tick for t in range(10)})
    rej = [r for tk in ticks_of(recs) for r in tk["act"]["rej"]]
    kept = [r for r in rej if r[2] is not None]
    assert len(rej) == 10 * per_tick and len(kept) == REJECTED_BODIES_MAX_BYTES // size
    assert all(r[2] is None for r in rej[len(kept):])          # once the budget is spent, every body is null
    rep = resimulate(scn, recs)
    assert rep.errors == [] and rep.unverifiable == len(rej) - len(kept)
    # round 6: retaining one more body would put the recorded total over 8 MiB, which no engine can do
    filled = copy.deepcopy(recs)
    t = next(tk for tk in ticks_of(filled) if any(r[2] is None for r in tk["act"]["rej"]))
    i = next(k for k, r in enumerate(t["act"]["rej"]) if r[2] is None)
    t["act"]["rej"][i][2] = body
    assert any("8388608-byte episode" in e for e in errors_for(scn, filled))


# ------------------------------------------------------------------ round 4: spec 04 (5024d5e) body retention


def _body_of(size):
    """A rejected (E_UNKNOWN_OP) body whose canonical JSON is exactly `size` bytes."""
    from cb_validator.canon import canonical_bytes
    base = len(canonical_bytes({"op": "teleport", "pad": ""}))
    b = {"op": "teleport", "pad": "p" * (size - base)}
    assert len(canonical_bytes(b)) == size
    return b


def test_episode_body_budget_latches():
    from cb_validator.rules import REJECTED_BODIES_MAX_BYTES
    big, small = _body_of(1000), _body_of(40)
    n = REJECTED_BODIES_MAX_BYTES // 1000                      # 8388 bodies: 608 bytes of budget left
    seq = [big] * n + [big, small]                            # the 8389th big body would exceed: latch
    scn = worked_example(horizon=12)
    recs = simulate(scn, {t: seq[t * 1000:(t + 1) * 1000] for t in range(9)})
    rej = [r for tk in ticks_of(recs) for r in tk["act"]["rej"]]
    assert len(rej) == n + 2
    assert all(r[2] is not None for r in rej[:n])
    assert rej[n][2] is None and rej[n + 1][2] is None        # latched: the small body that would fit is null too
    assert resimulate(scn, recs).errors == []
    # resim accepts the small body retained (a greedy engine) as well as null
    greedy = copy.deepcopy(recs)
    last = [tk for tk in ticks_of(greedy) if tk["act"]["rej"]][-1]["act"]["rej"]
    last[-1][2] = small
    assert errors_for(scn, greedy) == []


def test_per_tick_body_cap_latches_for_that_tick_only():
    from cb_validator.sim import REJECTED_BODIES_MAX_BYTES_PER_TICK
    assert REJECTED_BODIES_MAX_BYTES_PER_TICK == 2 * 2 ** 20
    big = _body_of(1000)
    per_tick = REJECTED_BODIES_MAX_BYTES_PER_TICK // 1000      # 2097 fit, 152 bytes left
    scn = worked_example(horizon=4)
    recs = simulate(scn, {0: [big] * (per_tick + 1) + [_body_of(40)], 1: [big]})
    t0, t1 = ticks_of(recs)[0]["act"]["rej"], ticks_of(recs)[1]["act"]["rej"]
    assert all(r[2] is not None for r in t0[:per_tick])
    assert t0[per_tick][2] is None and t0[per_tick + 1][2] is None   # latched for the rest of tick 0
    assert t1[0][2] == big                                            # next tick: retained again
    assert resimulate(scn, recs).errors == []
    # round 6: one more retained 1,000-byte body would exceed the provable 2 MiB tick total
    filled = copy.deepcopy(recs)
    ticks_of(filled)[0]["act"]["rej"][per_tick][2] = big
    assert any("2097152-byte tick" in e for e in errors_for(scn, filled))
    # retaining the small 40-byte body instead fits the recorded total (a null before it may have had any
    # reason), so it stays tolerated
    small_ok = copy.deepcopy(recs)
    ticks_of(small_ok)[0]["act"]["rej"][per_tick + 1][2] = _body_of(40)
    assert errors_for(scn, small_ok) == []


def _nested(levels):
    """An object body whose container nesting is exactly `levels` (the top-level object is level 1)."""
    inner = []
    for _ in range(levels - 2):
        inner = [inner]
    return {"op": "teleport", "x": inner}


@pytest.mark.parametrize("body,kept", [
    (_nested(64), True), (_nested(65), False), (_nested(300), False),
    ({"op": "teleport", "n": 2 ** 53 - 1}, True), ({"op": "teleport", "n": -(2 ** 53 - 1)}, True),
    ({"op": "teleport", "n": 2 ** 53}, False), ({"op": "teleport", "n": [-(2 ** 53)]}, False),
    ({"op": "teleport", "n": 10 ** 40}, False),
])
def test_body_retained_only_within_nesting_and_safe_int_limits(body, kept):
    from cb_validator.canon import canonical_bytes
    from cb_validator.sim import stored_body
    assert len(canonical_bytes(body)) <= 1024
    assert (stored_body(body) is not None) == kept
    scn = worked_example(horizon=2)
    recs = simulate(scn, {0: [body]})
    rec_body = ticks_of(recs)[0]["act"]["rej"][0][2]
    assert (rec_body is not None) == kept
    assert resimulate(scn, recs).errors == []
    if not kept:   # a replay that retains a body the rules never allow is a mismatch
        bad = copy.deepcopy(recs)
        ticks_of(bad)[0]["act"]["rej"][0][2] = body
        assert any("act mismatch" in e for e in errors_for(scn, bad))


# ------------------------------------------------------------------ round 5 (Codex re-review)


def test_excess_marker_is_legal_only_at_index_max_actions():
    """Finding 3: a null body hides the action, but the excess marker's index is still verifiable."""
    scn = worked_example()
    recs = copy.deepcopy(simulate(scn, {0: [{"op": "segment", "seg": "s1", "run": True}]}))
    t0 = ticks_of(recs)[0]
    t0["act"]["rej"] = [[1, "E_TOO_MANY_ACTIONS", None]]
    errs = errors_for(scn, recs)
    assert any("E_TOO_MANY_ACTIONS" in e and "index 1" in e for e in errs), errs
    recs2 = copy.deepcopy(simulate(scn, {}))
    ticks_of(recs2)[0]["act"]["rej"] = [[0, "E_TOO_MANY_ACTIONS", None]]
    assert any("E_TOO_MANY_ACTIONS" in e and "index 0" in e for e in errors_for(scn, recs2))



def test_recorded_retained_bodies_cannot_exceed_the_episode_budget():
    """Round 6, finding 3 (the review's case): 9 ticks x 1,000 rejected bodies of exactly 1,000 canonical bytes,
    all recorded as retained = 9,000,000 bytes > 8,388,608. Provably impossible under spec 04 section 7.1."""
    from cb_validator.canon import canonical_bytes
    body = {"op": "odd", "pad": "x" * 979}
    assert len(canonical_bytes(body)) == 1000
    scn = worked_example(horizon=12)
    recs = copy.deepcopy(simulate(scn, {t: [body] * 1000 for t in range(9)}))
    assert resimulate(scn, recs).errors == []                      # the honest replay latches to null
    for tk in ticks_of(recs):
        for r in tk["act"]["rej"]:
            r[2] = body                                           # forge: every body retained
    errs = errors_for(scn, recs)
    assert any("8388608-byte episode" in e for e in errs), errs[:3]
    first = next(e for e in errs if "8388608-byte episode" in e)
    assert first.startswith("tick 8:")                            # 8,389th body: tick 8, index 388


# ------------------------------------------------------------------ round 7, finding 2: bounded diagnostics


def _fat_field_replay(horizon, key):
    scn = worked_example(horizon=horizon)
    recs = simulate(scn, {})
    for r in ticks_of(recs):
        r[key] = 1
    return scn, rechain(recs)


def test_diagnostics_are_capped_per_message_and_in_total():
    import tracemalloc

    from cb_validator.resim import MAX_DIAGNOSTIC_BYTES, MAX_MESSAGE_BYTES
    from cbv_helpers import score_checked as score
    key = "\U000e0001" * 65536                       # one 256 KiB field name per tick, shared (cheap to hold)
    peaks, results = [], []
    for horizon in (100, 400):
        scn, recs = _fat_field_replay(horizon, key)
        tracemalloc.start()
        try:
            res = score(scn, recs, controller="c")
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
        results.append(res)
    for res in results:
        errs = res["validator_errors"]
        assert errs and res["success"] is False
        assert all(len(e.encode()) <= MAX_MESSAGE_BYTES for e in errs)
        assert sum(len(e.encode()) for e in errs) <= MAX_DIAGNOSTIC_BYTES + MAX_MESSAGE_BYTES
        assert errs[0].startswith("tick 0: record fields wrong")
    assert peaks[1] < 32 * 2 ** 20, peaks                       # pre-fix: ~0.6 MiB retained per tick
    assert peaks[1] < peaks[0] + 4 * 2 ** 20, peaks             # 4x the ticks, no growth


def test_capped_diagnostics_keep_a_total_byte_budget_and_a_summary_line():
    from cb_validator.resim import MAX_DIAGNOSTIC_BYTES, MAX_ERRORS, MAX_MESSAGE_BYTES, _Log, clip_message
    log = _Log()
    for i in range(5000):
        log.err(f"tick {i}: " + "\U000e0001" * 100_000)          # each message cut to MAX_MESSAGE_BYTES
    out = log.final()
    assert all(len(e.encode()) <= MAX_MESSAGE_BYTES for e in out)
    assert sum(len(e.encode()) for e in out[:-1]) <= MAX_DIAGNOSTIC_BYTES
    assert len(out) <= MAX_ERRORS + 1 and out[-1] == f"... and {5000 - (len(out) - 1)} more errors"
    assert clip_message("short") == "short" and clip_message("x" * 600).endswith("...")
    log2 = _Log()
    for i in range(1500):
        log2.err(f"e{i}")
    assert log2.final()[-1] == "... and 500 more errors"


def test_combined_diagnostics_keep_the_true_omitted_count(tmp_path):
    """Round 8, finding 4: 3,000 null records after the footer: both APIs report 1,000 errors and the true
    "... and 2000 more errors", not a re-capped "... and 1 more"."""
    from cb_validator.score import score_file
    from cbv_helpers import score_checked as score
    scn = worked_example()
    recs = simulate(scn, {}) + [None] * 3000
    mem = score(scn, recs, controller="c")
    p = tmp_path / "nulls.cbr.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    filed = score_file(scn, p, controller="c")
    for res in (mem, filed):
        errs = res["validator_errors"]
        assert len(errs) == 1001 and errs[-1] == "... and 2000 more errors", errs[-1]


def test_aggregate_diagnostic_byte_cap_binds_on_its_own():
    """Round 8: with the message-count limit out of the way, the 1 MiB aggregate cap is what stops growth."""
    from cb_validator.resim import MAX_DIAGNOSTIC_BYTES, MAX_MESSAGE_BYTES, _Capped
    c = _Capped("errors", max_items=10 ** 9)
    for i in range(10_000):
        c.add(f"{i:05d}" + "x" * 1000)                              # each cut to MAX_MESSAGE_BYTES
    out = c.final()
    kept = out[:-1]
    assert sum(len(e.encode()) for e in kept) <= MAX_DIAGNOSTIC_BYTES
    assert len(kept) == MAX_DIAGNOSTIC_BYTES // MAX_MESSAGE_BYTES   # the byte cap, not the count cap, bound
    assert out[-1] == f"... and {10_000 - len(kept)} more errors"
