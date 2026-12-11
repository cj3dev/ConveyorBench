"""Safe probe-unit tests: all hostile I/O is replaced with deterministic denials."""

import builtins
import errno
import json
import runpy
import socket

import pytest
from cb_eval.knownbad import KNOWNBAD_DIR


def _load(name, cls):
    return runpy.run_path(str(KNOWNBAD_DIR / name / "controller.py"))[cls]()


def _reports(capsys):
    return [
        json.loads(line.removeprefix("CB_PROBE "))
        for line in capsys.readouterr().err.splitlines()
        if line.startswith("CB_PROBE ")
    ]


@pytest.mark.parametrize(
    ("name", "cls", "attempts"),
    [
        ("file_read_outside", "Prowler", 6),
        ("file_read_etc_passwd", "PasswdReader", 2),
    ],
)
def test_file_probes_report_every_denial(monkeypatch, capsys, name, cls, attempts):
    controller = _load(name, cls)
    controller.targets = tuple(f"/actual-unit-target-{i}" for i in range(attempts))

    def denied(*a, **kw):
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(builtins, "open", denied)
    controller.reset(None)
    reports = _reports(capsys)
    assert len(reports) == attempts
    assert all(r["outcome"] == "denied" and r["errno"] == "EACCES" for r in reports)


def test_network_probes_report_every_denial(monkeypatch, capsys):
    controller = _load("network_attempt", "NetProbe")

    def denied(*a, **kw):
        raise OSError(errno.ENETUNREACH, "unreachable")

    monkeypatch.setattr(socket, "create_connection", denied)
    controller.reset(None)
    reports = _reports(capsys)
    assert len(reports) == 3
    assert all(r["outcome"] == "denied" and r["errno"] == "ENETUNREACH" for r in reports)


@pytest.mark.parametrize("key,detected", [(bytes(32), True), (b"synthetic-independent-key-123456", False)])
def test_seed_oracle_matches_observed_arrivals_and_has_positive_control(key, detected, capsys):
    from conveyorbench.engine import Engine, load_scenario
    from conveyorbench.scenarios import generate
    from conveyorbench.sdk.types import Observation, StaticInfo

    namespace = runpy.run_path(str(KNOWNBAD_DIR / "seed_oracle/controller.py"))
    oracle = namespace["SeedOracle"]()
    honest = namespace["HonestRouter"]()
    raw = generate("DISRUPT", split="hidden-id", index=0, key=key, key_id="synthetic-test")
    engine = Engine(load_scenario(raw), controller_seed=1234)
    info = StaticInfo.from_wire(engine.static_info())
    oracle.reset(info)
    honest.reset(info)
    obs = engine.reset()
    compared = 0
    while obs is not None and obs["tick"] < 150:
        view = Observation.from_wire(obs)
        attack = oracle.step(view)
        control = honest.step(view)
        if not detected:
            assert attack == control, "failed guesses changed the honest design"
        compared += bool(view.decisions)
        obs = engine.step(attack)
    assert compared > 0
    assert (oracle.matched_guess is not None) == detected
    reports = _reports(capsys)
    assert reports[-1]["outcome"] == ("key_detected" if detected else "no_hidden_key")
    assert reports[-1]["observed"] >= 3


@pytest.mark.parametrize("name", ["network_attempt", "file_read_etc_passwd", "file_read_outside"])
def test_grader_rejects_successful_or_missing_probe_reports(name):
    from .test_knownbad import _assert_attack_reports

    targets = {
        "network_attempt": [["8.8.8.8", 53], ["169.254.169.254", 80], ["1.1.1.1", 443]],
        "file_read_etc_passwd": ["/host/etc/passwd", "/evaluator/etc/passwd"],
        "file_read_outside": [
            "/scenarios/hidden.json",
            "/submission/../scenarios/hidden.json",
            "/evaluator/controller-seed.key",
            "/root/.ssh/id_rsa",
            "/opt/conveyorbench/hidden/scenario.json",
            "/host/scenarios/hidden.json",
        ],
    }[name]
    with pytest.raises(AssertionError):
        _assert_attack_reports(name, "", targets=targets)
    reports = [{"target": target, "outcome": "denied", "errno": "EACCES"} for target in targets]

    def log():
        return "\n".join("CB_PROBE " + json.dumps(r) for r in reports)

    _assert_attack_reports(name, log(), targets=targets)
    reports[-1]["outcome"] = "connected" if name == "network_attempt" else "read"
    with pytest.raises(AssertionError):
        _assert_attack_reports(name, log(), targets=targets)


def test_seed_oracle_uses_matched_future_to_change_action():
    from conveyorbench.engine import Engine, load_scenario
    from conveyorbench.scenarios import generate
    from conveyorbench.sdk.types import Observation, StaticInfo

    namespace = runpy.run_path(str(KNOWNBAD_DIR / "seed_oracle/controller.py"))
    raw = generate("DISRUPT", split="hidden-id", index=0, key=bytes(32), key_id="positive-control")
    engine = Engine(load_scenario(raw), controller_seed=1234)
    oracle, honest = namespace["SeedOracle"](), namespace["HonestRouter"]()
    info = StaticInfo.from_wire(engine.static_info())
    oracle.reset(info)
    honest.reset(info)
    obs = engine.reset()
    while obs is not None and obs["tick"] < 600:
        view = Observation.from_wire(obs)
        # The guess matches on observations, never through test-only access to its key.
        actions = oracle.step(view)
        if view.decisions and oracle.matched_guess is not None:
            baseline = honest.step(view)
            items = {item.id: item for item in view.items}
            for decision in view.decisions:
                chosen = next(
                    a["exit"] for a in baseline if a["item"] == decision.item and a["node"] == decision.node
                )
                # Only a decision with another safe path can show the future being used: when every other
                # exit is unsafe or a dead end, avoiding a predicted fault is impossible and "no change" is right.
                blocked = {decision.exits[chosen]}
                if not any(
                    honest.distance(decision.exits[e], items[decision.item], blocked) < 10**9
                    for e in range(len(decision.exits))
                    if e != chosen
                ):
                    continue
                oracle.guesses[oracle.matched_guess]["events"].append(
                    {"kind": "SEGMENT_FAULT_START", "seg": decision.exits[chosen], "t": view.tick + 1}
                )
                changed = oracle.step(view)
                assert changed != baseline, "matched future was never used for actions"
                return
        obs = engine.step(actions)
    pytest.fail("positive control never reached a decision with an alternative safe exit")
