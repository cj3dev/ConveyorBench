"""The footer seal of replay format cbr/0.2, checked with the validator's own code only (audit finding IN-02).

seal = SHA-256(bytes.fromhex(footer.fingerprint) || canonical JSON of the footer without its seal). Without it the
footer sat outside the hash chain: status and engine_metrics could be edited with no hash recomputed.
"""

import copy
import hashlib
import json

import pytest
from cb_validator.canon import OLDER_REPLAY_FORMATS, REPLAY_FORMAT, footer_seal
from cb_validator.resim import resimulate
from cb_validator.sim import simulate
from cbv_helpers import assert_valid, rechain, score_checked, worked_example


def replay(**kwargs):
    return simulate(worked_example(), {}, **kwargs)


def by_hand(footer):
    body = {k: v for k, v in footer.items() if k != "seal"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(bytes.fromhex(body["fingerprint"]) + text.encode("utf-8")).hexdigest()


def errors(records):
    return resimulate(worked_example(), records).errors


def test_format_constants():
    assert REPLAY_FORMAT == "cbr/0.2" and OLDER_REPLAY_FORMATS == ("fbr/0.1",)


@pytest.mark.parametrize("abort", [None, (0, "CONTROLLER_CRASH"), (3, "CONTROLLER_TIMEOUT")])
def test_simulate_seals_the_footer_and_the_replay_is_schema_valid(abort):
    recs = replay(abort=abort)
    footer = recs[-1]
    assert recs[0]["format"] == "cbr/0.2"
    assert footer["seal"] == by_hand(footer) == footer_seal(footer)
    assert footer["seal"] != footer["fingerprint"]
    for rec in recs:
        assert_valid("ReplayRecord", rec)
    assert errors(recs) == []


def test_the_schema_requires_the_seal_and_the_new_format_id():
    recs = replay()
    without = {k: v for k, v in recs[-1].items() if k != "seal"}
    with pytest.raises(AssertionError):
        assert_valid("ReplayFooter", without)
    with pytest.raises(AssertionError):
        assert_valid("ReplayHeader", {**recs[0], "format": "fbr/0.1"})


@pytest.mark.parametrize("field,value", [
    ("status", "CONTROLLER_CRASH"),
    ("status", "EVAL_INFRA_ERROR"),
    ("engine_metrics", {"arrived": 0}),
    ("engine_metrics", {}),
])
def test_an_edited_footer_fails_without_any_other_change(field, value):
    recs = replay()
    tampered = copy.deepcopy(recs)
    tampered[-1][field] = value
    assert tampered[:-1] == recs[:-1]
    found = errors(tampered)
    assert any(e.startswith("footer: seal does not verify") for e in found), found
    res = score_checked(worked_example(), tampered, controller="c")
    assert res["success"] is False and res["flags"] == ["evaluator_disagreement"]


def test_a_missing_or_malformed_seal_is_an_error():
    recs = replay()
    missing = copy.deepcopy(recs)
    del missing[-1]["seal"]
    found = errors(missing)
    assert any("footer: seal is missing" in e for e in found), found
    assert any(e.startswith("footer: fields wrong (missing ['seal']") for e in found), found
    for bad in ("", "abc", "0" * 63, "g" * 64, 12, None, ["x"], recs[-1]["seal"].upper()):
        malformed = copy.deepcopy(recs)
        malformed[-1]["seal"] = bad
        assert any(e.startswith("footer: seal") for e in errors(malformed)), bad


def test_a_seal_copied_from_another_footer_does_not_verify():
    ok, crashed = replay(), replay(abort=(3, "CONTROLLER_CRASH"))
    mixed = copy.deepcopy(crashed)
    mixed[-1]["seal"] = ok[-1]["seal"]
    assert any(e.startswith("footer: seal does not verify") for e in errors(mixed))


def test_rechain_reseals_so_a_resealed_replay_is_judged_on_its_content_only():
    """The seal is unkeyed: recomputed with the public formula it verifies again. What is left is the content
    check, which is the validator's actual job."""
    recs = replay()
    changed = copy.deepcopy(recs)
    changed[-1]["engine_metrics"]["arrived"] += 5
    resealed = rechain(changed)
    assert resealed[-1]["seal"] == by_hand(resealed[-1])
    found = errors(resealed)
    assert not any("seal" in e for e in found)
    assert any("engine_metrics.arrived" in e for e in found), found


def test_an_fbr_0_1_replay_is_reported_as_the_older_format_first():
    recs = copy.deepcopy(replay())
    recs[0]["format"] = "fbr/0.1"
    old = rechain(recs)          # a consistent file of the old format ...
    del old[-1]["seal"]          # ... which had no seal
    found = errors(old)
    assert found[0].startswith("header: this replay is in the older format fbr/0.1; this validator reads cbr/0.2 only")
    assert not any("format" in e and "is not cbr/0.2" in e for e in found)
    res = score_checked(worked_example(), old, controller="c")
    assert res["success"] is False and "older format fbr/0.1" in res["validator_errors"][0]


def test_another_format_id_is_an_error_but_not_called_older():
    for bad in ("cbr/0.3", "cbr/0.2 ", "", None, 2):
        recs = copy.deepcopy(replay())
        recs[0]["format"] = bad
        found = errors(rechain(recs))
        assert any(e.startswith("header: format") and "is not cbr/0.2" in e for e in found), (bad, found)
        assert not any("older format" in e for e in found)
