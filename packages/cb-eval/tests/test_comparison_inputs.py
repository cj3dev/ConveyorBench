"""Adversarial input checks: plausible numbers must not launder incompatible evidence."""

import hashlib
import json
from pathlib import Path

import pytest
from cb_eval import stats
from cb_eval.cli import main

from .conftest import COMPLETENESS_LISTS, bind_evaluation


def saved(root: Path, name="a", *, sid="s", digest="a" * 64):
    out = root / name
    out.mkdir()
    result = {
        "scenario_id": sid,
        "scenario_sha256": digest,
        "status": "OK",
        "success": True,
        "metrics": {"fg": 1},
        "flags": [],
    }
    manifest = {
        "complete": True,
        "scenarios": [sid],
        "image_digest": "sha256:" + "b" * 64,
        "limits": {"step_ms": 400},
        "submission_wall_ms": 1000,
        "code_identities": {
            name: {"source_sha256": name[0] * 64} for name in ("engine", "validator", "evaluator")
        },
        **{key: [] for key in COMPLETENESS_LISTS},
    }
    (out / "results.json").write_text(json.dumps([result]))
    (out / "manifest.json").write_text(json.dumps(manifest))
    bind_evaluation(out)  # the evaluator's own results checksum and success count
    return out


def mutate(path, key, value):
    """Change one field as the evaluator would have written it: a changed results file is re-bound."""
    content = json.loads(path.read_text())
    target = content[0] if isinstance(content, list) else content
    target[key] = value
    path.write_text(json.dumps(content))
    if path.name == "results.json":
        bind_evaluation(path.parent)


def test_manifest_required_with_explicit_legacy_escape_hatch(tmp_path):
    out = saved(tmp_path)
    (out / "manifest.json").unlink()
    with pytest.raises(ValueError, match="missing evaluation manifest"):
        stats.load_attempt(out)
    assert stats.load_attempt(out, allow_unverified=True)["s"]["success"]


def test_loaded_evidence_digests_are_for_the_exact_bytes_parsed(tmp_path):
    out = saved(tmp_path)
    evidence = stats.load_evidence(out)
    assert evidence.results_sha256 == hashlib.sha256((out / "results.json").read_bytes()).hexdigest()
    assert evidence.manifest_sha256 == hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest()


@pytest.mark.parametrize(
    "key,value",
    [
        ("success", "false"),
        ("success", 1),
        ("metrics", {"fg": float("nan")}),
        ("metrics", {"fg": float("inf")}),
        ("metrics", {"fg": -1}),
        ("metrics", {"fg": 2}),
        ("metrics", {"fg": True}),
        ("flags", "evaluator_disagreement"),
        ("flags", ["evaluator_disagreement"]),
        ("status", "CONTROLLER_CRASH"),
        ("status", "INVENTED"),
        ("validator_errors", ["bad trace"]),
    ],
)
def test_bad_record_never_becomes_score(tmp_path, key, value):
    out = saved(tmp_path)
    mutate(out / "results.json", key, value)
    with pytest.raises(ValueError):
        stats.load_attempt(out)


def test_arbitrarily_large_json_integer_is_a_clean_refusal(tmp_path):
    out = saved(tmp_path)
    mutate(out / "results.json", "metrics", {"fg": 10**4_000})
    with pytest.raises(ValueError, match="finite number in"):
        stats.load_attempt(out)


def test_duplicate_scenarios_are_not_silently_overwritten(tmp_path):
    out = saved(tmp_path)
    p = out / "results.json"
    records = json.loads(p.read_text())
    p.write_text(json.dumps(records * 2))
    bind_evaluation(out)
    with pytest.raises(ValueError, match="duplicate scenario"):
        stats.load_attempt(out)


@pytest.mark.parametrize(
    "filename,content,message",
    [
        (
            "results.json",
            '[{"scenario_id":"s","scenario_id":"other","scenario_sha256":"' + "a" * 64
            + '","status":"OK","success":true,"metrics":{"fg":1},"flags":[]}]',
            "duplicate JSON key",
        ),
        ("manifest.json", '{"complete":true,"complete":false}', "duplicate JSON key"),
        ("manifest.json", '{"complete":true,"unused":NaN}', "non-finite JSON number"),
        ("manifest.json", '{"complete":true,"unused":1e999}', "non-finite JSON number"),
    ],
)
def test_evidence_json_rejects_ambiguous_or_nonstandard_values(tmp_path, filename, content, message):
    out = saved(tmp_path)
    (out / filename).write_text(content)
    with pytest.raises(ValueError, match=message):
        stats.load_evidence(out)


@pytest.mark.parametrize(
    "key,value",
    [
        ("complete", None),
        ("complete", 1),
        ("scenarios", []),
        ("scenarios", ["s", "s"]),
        ("image_digest", "mutable:latest"),
        ("limits", {}),
        ("evaluator_disagreements", ["s"]),
        ("incomplete_reasons", ["determinism_unchecked"]),
        ("determinism_unchecked", ["s"]),
        ("infra_only", ["s"]),
    ],
)
def test_bad_manifest_never_becomes_score(tmp_path, key, value):
    out = saved(tmp_path)
    assert stats.load_attempt(out)["s"]["success"]  # the unchanged fixture is accepted
    mutate(out / "manifest.json", key, value)
    with pytest.raises(ValueError):
        stats.load_attempt(out)


@pytest.mark.parametrize("key", COMPLETENESS_LISTS)
@pytest.mark.parametrize("value", ["absent", None, {}, "", 0])
def test_rec3_absent_completeness_key_is_not_an_empty_one(tmp_path, key, value):
    """A manifest that does not say whether evidence is missing has not said that none is."""
    out = saved(tmp_path)
    content = json.loads((out / "manifest.json").read_text())
    if value == "absent":
        del content[key]
    else:
        content[key] = value
    (out / "manifest.json").write_text(json.dumps(content))
    with pytest.raises(ValueError, match="lacks required list"):
        stats.load_attempt(out)
    if value == "absent":  # only the exploratory legacy mode reads a manifest that omits the key
        assert stats.load_attempt(out, allow_unverified=True)["s"]["success"]


def test_rec1_results_file_must_be_the_one_its_manifest_describes(tmp_path, capsys):
    """A failing run whose results.json was replaced by a passing run's copy (audit STA-1 / REC-1)."""
    good = saved(tmp_path, "good")
    bad = saved(tmp_path, "bad")
    mutate(bad / "results.json", "success", False)
    assert stats.load_attempt(bad)["s"]["success"] is False
    (bad / "results.json").write_bytes((good / "results.json").read_bytes())
    with pytest.raises(ValueError, match="results checksum differs"):
        stats.load_attempt(bad)
    assert main(["stats", "--system", f"x={good},{bad}", "--replicates", "10"]) == 2
    assert "results checksum differs" in capsys.readouterr().err
    with pytest.raises(ValueError, match="results checksum differs"):
        stats.load_attempt(bad, allow_unverified=True)  # a present, contradicting manifest is never ignored


@pytest.mark.parametrize(
    "key,value,message",
    [
        ("result_artifacts", None, "results checksum differs"),
        ("result_artifacts", {}, "results checksum differs"),
        ("result_artifacts", {"results.json": "0" * 64}, "results checksum differs"),
        ("successes", 0, "success count differs"),
        ("successes", True, "success count differs"),
        ("successes", None, "success count differs"),
    ],
)
def test_rec1_manifest_checksum_and_success_count_are_required(tmp_path, key, value, message):
    out = saved(tmp_path)
    mutate(out / "manifest.json", key, value)
    with pytest.raises(ValueError, match=message):
        stats.load_attempt(out)


@pytest.mark.parametrize("mutation", [None, "success", "fg", "run", "host", "unexplained"])
def test_wall_limited_checks_require_visible_zero_scored_failure(tmp_path, mutation):
    out = saved(tmp_path)
    result_path, manifest_path = out / "results.json", out / "manifest.json"
    result = json.loads(result_path.read_text())[0]
    result.update(status="RESOURCE_LIMIT", success=False, metrics={"fg": 0})
    manifest = json.loads(manifest_path.read_text())
    manifest.update(
        wall_exhausted=["s"],
        determinism_wall_limited=["s"],
        host_dependent=True,
        runs={"s": [{"status": "RESOURCE_LIMIT", "error_code": "R_SUBMISSION_WALL"}]},
    )
    if mutation == "success":
        result.update(status="OK", success=True)
    elif mutation == "fg":
        result["metrics"]["fg"] = 0.3
    elif mutation == "run":
        manifest["runs"] = {}
    elif mutation == "host":
        manifest["host_dependent"] = False
    elif mutation == "unexplained":
        manifest["wall_exhausted"] = []
    result_path.write_text(json.dumps([result]))
    manifest_path.write_text(json.dumps(manifest))
    bind_evaluation(out)
    if mutation:
        with pytest.raises(ValueError):
            stats.load_attempt(out)
    else:
        assert stats.load_attempt(out)["s"]["success"] is False


@pytest.mark.parametrize(
    "kind,message",
    [
        ("scenario", "scenario rosters differ"),
        ("hash", "scenario content hashes differ"),
        ("image", "conditions differ: image_digest"),
        ("limits", "conditions differ: limits"),
        ("wall", "conditions differ: submission_wall_ms"),
        ("policy", "conditions differ: evaluation_policy"),
        ("engine", "conditions differ: code_identities"),
        ("validator", "conditions differ: code_identities"),
        ("no_identities", "conditions differ: code_identities"),
    ],
)
def test_incompatible_evaluations_rejected(tmp_path, capsys, kind, message):
    a = saved(tmp_path)
    b = saved(
        tmp_path,
        "b",
        sid="different" if kind == "scenario" else "s",
        digest="c" * 64 if kind == "hash" else "a" * 64,
    )
    identities = json.loads((a / "manifest.json").read_text())["code_identities"]
    changes = {
        "image": ("image_digest", "sha256:" + "d" * 64),
        "limits": ("limits", {"step_ms": 500}),
        "wall": ("submission_wall_ms", 2000),
        "policy": ("evaluation_policy", {"determinism_sample": 6}),
        # STA-1: the same controller scored by another engine or validator source is another population.
        "engine": ("code_identities", identities | {"engine": {"source_sha256": "9" * 64}}),
        "validator": ("code_identities", identities | {"validator": {"source_sha256": "9" * 64}}),
        "no_identities": ("code_identities", None),
    }
    assert stats.validate_compatible([stats.load_evidence(a), stats.load_evidence(saved(tmp_path, "same"))])
    if kind in changes:
        mutate(b / "manifest.json", *changes[kind])
    with pytest.raises(ValueError, match=message):
        stats.validate_compatible([stats.load_evidence(a), stats.load_evidence(b)])
    assert main(["stats", "--system", f"x={a},{b}", "--replicates", "10"]) == 2
    assert message in capsys.readouterr().err


def test_same_file_symlink_and_hardlink_cannot_inflate_attempt_count(tmp_path):
    a = saved(tmp_path)
    b = tmp_path / "b"
    b.symlink_to(a, target_is_directory=True)
    with pytest.raises(ValueError, match="more than once"):
        stats.validate_compatible([stats.load_evidence(a), stats.load_evidence(b)])
    c = saved(tmp_path, "c")
    (c / "results.json").unlink()
    (c / "results.json").hardlink_to(a / "results.json")
    with pytest.raises(ValueError, match="more than once"):
        stats.validate_compatible([stats.load_evidence(a), stats.load_evidence(c)])


def test_loaded_file_identity_cannot_be_changed_by_replacing_its_path(tmp_path):
    a = saved(tmp_path, "a")
    first = stats.load_evidence(a)
    b = saved(tmp_path, "b")
    (b / "results.json").unlink()
    (b / "results.json").hardlink_to(a / "results.json")
    second = stats.load_evidence(b)

    replacement = saved(tmp_path, "replacement") / "results.json"
    (a / "results.json").unlink()
    (a / "results.json").write_bytes(replacement.read_bytes())
    with pytest.raises(ValueError, match="more than once"):
        stats.validate_compatible([first, second])


def test_cli_rejects_overwriting_system_and_nonpositive_replicates(tmp_path, capsys):
    a = saved(tmp_path)
    assert main(["stats", "--system", f"x={a}", "--system", f"x={a}"]) == 2
    assert "duplicate system" in capsys.readouterr().err
    assert main(["stats", "--system", f"x={a}", "--replicates", "0"]) == 2
    assert "positive" in capsys.readouterr().err


def test_controller_evaluations_do_not_claim_verified_model_ranks(tmp_path, capsys):
    paths = [saved(tmp_path, str(i)) for i in range(10)]
    assert main(["stats", "--system", "x=" + ",".join(map(str, paths)), "--replicates", "20"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["model_comparison_ready"]
    assert not report["rank_bands"]["x"]["ranks_allowed"]
    assert not report["systems"]["x"]["ranks_allowed"]


@pytest.mark.parametrize("k", [1, 3, 5, 9])
def test_small_samples_do_not_get_false_certainty(k):
    pair = stats.paired_difference([[1.0]] * k, [[0.0]] * k)
    assert pair["mean_diff"] == 1
    assert pair["low"] is None and pair["high"] is None and pair["bootstrap_mean_win_fraction"] is None
    assert pair["method"] == "descriptive_only"


def test_fulfilment_report_reliability_still_means_success():
    attempts = [{"s": {"success": True, "metrics": {"fg": 0.98}}}] * 3
    report = stats.leaderboard({"x": attempts}, ["s"], metric=stats.fg_metric, replicates=20)
    assert report["systems"]["x"]["pass_k"] == {"1": 1.0, "2": 1.0, "3": 1.0}
    assert report["systems"]["x"]["mean"] == pytest.approx(0.98)


def test_safe_completion_is_separate_and_counts_crashes_as_failures():
    safe = {
        "status": "OK",
        "success": False,
        "counts": {"violations": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 0, "S2_OVERWEIGHT": 3}},
    }
    assert stats.safe_completion_metric(safe) == 1
    assert stats.safe_completion_metric(safe | {"status": "CONTROLLER_CRASH"}) == 0
    assert (
        stats.safe_completion_metric(safe | {"counts": {"violations": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 1}}})
        == 0
    )
    with pytest.raises(ValueError, match="recorded critical"):
        stats.safe_completion_metric({"status": "OK"})


@pytest.mark.parametrize("k", [5, 10])
@pytest.mark.parametrize("value", [0.0, 0.5, 1.0])
def test_constant_samples_keep_observations_without_claiming_certainty(k, value):
    summary = stats.summarize_system(
        [[value] * 4 for _ in range(k)], plan=stats.BootstrapPlan.build(4, replicates=30)
    )
    assert summary["mean"] == value
    assert summary["observed_range"] == [value, value]
    assert summary["low"] is None and summary["high"] is None
    assert summary["interval_status"] == "degenerate" and not summary["ranks_allowed"]


def test_one_degenerate_system_suppresses_pair_and_full_ranking():
    a = [[0.0] * 2 for _ in range(10)]
    b = [[i % 2 * 0.00000001] * 2 for i in range(10)]
    plan = stats.BootstrapPlan.build(2, replicates=100)
    # Nonzero variation is valid even if the displayed endpoints would round equal.
    assert stats.summarize_system(b, plan=plan)["ranks_allowed"]
    assert stats.paired_difference(a, b, plan=plan)["interval_status"] == "degenerate"
    ranks = stats.rank_bands({"a": a, "b": b}, plan=plan)
    assert all(not row["ranks_allowed"] for row in ranks.values())


def test_shared_stratified_draws_preserve_fixed_mixture():
    strata = ["id:NOMINAL"] * 3 + ["id:SURGE"] * 2 + ["shift:SURGE"]
    plan = stats.BootstrapPlan.build(6, replicates=50, seed=3, strata=strata)
    for draw in plan.scenario_draws:
        assert [strata[i] for i in draw] == strata
    assert plan == stats.BootstrapPlan.build(6, replicates=50, seed=3, strata=strata)
    with pytest.raises(ValueError):
        stats.BootstrapPlan.build(6, strata=["missing"])
