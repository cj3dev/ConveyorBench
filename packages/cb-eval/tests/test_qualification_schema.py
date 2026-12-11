"""Keep the private operator interfaces aligned with the canonical schema."""

import copy
import hashlib
import json
from pathlib import Path

import jsonschema
import pytest
from cb_eval import qualify as q

SCHEMA = Path(__file__).resolve().parents[3] / "schemas/conveyorbench-0.1.schema.json"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def documents():
    from conveyorbench.engine.engine import DEFAULT_LIMITS

    protocol = {
        "format": "fb-qualify-protocol/0.1",
        "scope": "candidate-calibration",
        "generator": {
            "version": "factorybench.scenarios/0.4",
            "engine_source_sha256": digest("engine"),
            "source_tree": "0" * 40,
        },
        "rules_version": "test",
        "evaluation_sources": {k: digest(k) for k in ("engine", "validator", "evaluator")},
        "image_tag": "public-test",
        "image_digest": "sha256:" + digest("image"),
        "limits": dict(DEFAULT_LIMITS),
        "evaluation_policy": {
            "submission_wall_ms": 72000000,
            "determinism_sample": 24,
            "workers": 2,
            "hidden": True,
        },
        "controllers": {role: digest(role) for role in q.ROLES},
        "rejection_audit_driver_sha256": digest("audit"),
        "gates": copy.deepcopy(q.GATES),
    }
    binding = {
        "format": "fb-qualify-binding/0.1",
        "protocol_sha256": digest("protocol"),
        "candidate": {
            k: digest(k)
            for k in (
                "scenario_set_sha256",
                "manifest_file_sha256",
                "key_commitments_file_sha256",
                "generator_file_sha256",
                "rejections_file_sha256",
            )
        },
        "roster": [
            {
                "id": f"{split}-{family}-{i}",
                "sha256": digest(f"{split}-{family}-{i}"),
                "split": split,
                "family": family,
                "hazmat": True,
            }
            for split, n in q.SPLITS.items()
            for family in q.FAMILIES
            for i in range(n)
        ],
        "evaluations": {role: role for role in q.ROLES},
    }
    runs = {
        "format": "fb-qualify-runs/0.1",
        "binding_sha256": digest("binding"),
        "runs": {
            role: {
                "folder": role,
                "manifest_sha256": digest(role + "manifest"),
                "results_sha256": digest(role + "results"),
            }
            for role in q.ROLES
        },
    }
    return protocol, binding, runs


def validator(name):
    bundle = json.loads(SCHEMA.read_text())
    return jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": bundle["$defs"]})


def test_canonical_input_contracts_match_consumer(tmp_path):
    protocol, binding, runs = documents()

    def save(name, value):
        path = tmp_path / name
        data = json.dumps(value).encode()
        path.write_bytes(data)
        return path, hashlib.sha256(data).hexdigest()

    p, ph = save("protocol.json", protocol)
    binding["protocol_sha256"] = ph
    b, bh = save("binding.json", binding)
    runs["binding_sha256"] = bh
    r, _ = save("runs.json", runs)
    for name, value in zip(
        ("QualificationProtocol", "QualificationBinding", "QualificationRuns"),
        (protocol, binding, runs),
        strict=True,
    ):
        validator(name).validate(value)
    assert q.load_protocol(p, ph) == protocol
    assert q.load_binding(b, bh, protocol_sha256=ph) == binding
    assert q.load_runs(r, binding=binding, binding_sha256=bh)[0] == runs


@pytest.mark.parametrize(
    "kind",
    ["old_image_key", "old_set_hash_key", "partial_runs", "missing_role", "short_roster", "boolean_gate"],
)
def test_canonical_contracts_reject_incompatible_inputs(kind):
    p, b, r = documents()
    name, value = "QualificationProtocol", p
    if kind == "old_image_key":
        p["image"] = p.pop("image_tag")
    elif kind == "old_set_hash_key":
        name, value = "QualificationBinding", b
        b["candidate"]["scenario_hashes_file_sha256"] = b["candidate"]["scenario_set_sha256"]
    elif kind == "partial_runs":
        name, value = "QualificationRuns", r
        r["format"] = "fb-qualify-runs-partial/0.1"
    elif kind == "missing_role":
        name, value = "QualificationRuns", r
        del r["runs"]["ref_b"]
    elif kind == "short_roster":
        name, value = "QualificationBinding", b
        b["roster"].pop()
    else:
        p["gates"]["generator_rejection_max"][0] = True
    assert not validator(name).is_valid(value)
