# Fresh q2 public validation freeze bindings

Prospective commitments only. No scenarios have been drawn. Final independent protocol review and root preflight remain required.

```json
{
  "code_identities": {
    "engine": "a4b10cd8f0a2e197f0c6b83fbed9637c52a30a24e7afe5162c90904cc54b791f",
    "evaluator": "fcfdd44b05631bff09cb952c9e2b075efc0b09b087ed6f0fc5e2282c3b018b44",
    "validator": "8bc88a3d4a86c625412b98b2940daf1d1131a6d83f4009083ec9def264761dbf"
  },
  "controller_seed_commitment": "44b38ad1900449327a0ab187623442eca7ceae3178e1452622266a2382385eda",
  "draws_before_commit": 0,
  "format": "fb-q2-validation-freeze-bindings/1",
  "fresh_validation_result": null,
  "human_review_satisfied": false,
  "joint_reference_freeze_sha256": "ec939e63ffdc37639642c34835b6d9cdcd82c50b1e5d9aa464ed6413073a065a",
  "operator_bindings": {
    "attest_validation.py": {
      "allowed_constant_changes": [],
      "installed_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/q2-validation-operator/attest_validation.py",
      "installed_sha256": "cba27ba812712679a219c8aed51494d077c23dd0e700803a3b69fe8d011da816",
      "reviewed_sha256": "cba27ba812712679a219c8aed51494d077c23dd0e700803a3b69fe8d011da816",
      "reviewed_source_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/validation-protocol-work-r1/attest/attest_validation.py"
    },
    "final_record.py": {
      "allowed_constant_changes": [],
      "installed_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/q2-validation-operator/final_record.py",
      "installed_sha256": "fa01d96b82151ea418bfbee8665506782d11b51f445881a30f6f02c1766a9b44",
      "reviewed_sha256": "fa01d96b82151ea418bfbee8665506782d11b51f445881a30f6f02c1766a9b44",
      "reviewed_source_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/validation-protocol-work-r1/final-record/final_record.py"
    },
    "launch_generation_q2.py": {
      "allowed_constant_changes": [
        "RECORD_SHA"
      ],
      "installed_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/q2-validation-operator/launch_generation_q2.py",
      "installed_sha256": "3e875e11388a9c1cbd9c2d530f5c5e9654b53b5a89a2bc72c461d0242d2d0fb0",
      "reviewed_sha256": "26b5d0982c95c856020cdb9d887b76d47a51a106484a5af3b9f4d82e7911b870",
      "reviewed_source_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/validation-protocol-work-r1/operator/launch_generation_q2.DRAFT.py"
    },
    "start_evaluation_q2.py": {
      "allowed_constant_changes": [
        "RECORD_SHA",
        "VERIFIER_SHA"
      ],
      "installed_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/q2-validation-operator/start_evaluation_q2.py",
      "installed_sha256": "6540cf42a30c77bbef58618baf8b45ceba33d97e253bb67241c8f51836ac9488",
      "reviewed_sha256": "3ae7bdf0ec76c9a24e4cb6ebe3a4943fcb2b8adf4d8af00bd42eba0dc3332ce2",
      "reviewed_source_path": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/validation-protocol-work-r1/operator/start_evaluation_q2.py"
    }
  },
  "operators_sha256": {
    "launch_generation_q2.py": "3e875e11388a9c1cbd9c2d530f5c5e9654b53b5a89a2bc72c461d0242d2d0fb0",
    "start_evaluation_q2.py": "6540cf42a30c77bbef58618baf8b45ceba33d97e253bb67241c8f51836ac9488"
  },
  "original_private_04": "FAIL permanent",
  "plan_sha256": "d40fdc78cccc0bbdecaebaef5cd86ecdcb6a099fd5f89bf43a76b3321880ea50",
  "prospective_wording_correction": "Correct already-minted public-key status and final schema path; no change to pair, key, cohort, gates or execution.",
  "protocol_parent_rule": "P^ == X; diff only docs/validation/q2-public-0.4/*",
  "public_key_sha256": "7f104750687ab178ffd87025f1a8d42488d1884d8dde1cedd0f611d1780050ec",
  "recorded_utc": "2026-10-31T19:55:30.870521+00:00",
  "reference_archives": {
    "ref_a": {
      "archive": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/q2-frozen-references/ref_a-0b8f15171941a576b6cb34b10b60aca18a9c34876f933ee90066337ea8c12d5c.tar",
      "canonical_sha256": "0b8f15171941a576b6cb34b10b60aca18a9c34876f933ee90066337ea8c12d5c",
      "controller_source_sha256": "b7a9d14bf8508800b402823941a2902055a83d936caace2105ba065b2843de37",
      "submission_toml_sha256": "8dfff6d044710c464e1215cb3ba981d65eacf82185110c2dea0dd3751c1d6986"
    },
    "ref_b": {
      "archive": "/home/hubadmin/Agenticwork/scratch/fb-q2-20261031/q2-frozen-references/ref_b-bfe38399bfb16e84291cb171f391447e19ebe4394864aa8b0ac87649a6a847d6.tar",
      "canonical_sha256": "bfe38399bfb16e84291cb171f391447e19ebe4394864aa8b0ac87649a6a847d6",
      "controller_source_sha256": "4d03a30201f984e5a79db0e410311a28df3a67ae95c944d017f19f1e5abaad23",
      "submission_toml_sha256": "2b803f818d3e5d0f8300c3de448032024af4dd05e46bab97f27cc60b03718e74"
    }
  },
  "reference_readiness_sha256": {
    "ref_a": "0b902d027692eb17b961bcc3160236c15495b9977557c4c3c07acc067fce6912",
    "ref_b": "8d547d652705962b3df2a7a83b0f1133cbc0dcd4853f3f95512173c0afe64e1e"
  },
  "run_record_sha256": "a91467e3ade2b82e22b388faf2285c0359c5d78fd7a1e916a30493c6f5af787f",
  "runtime_commit_X": "ba5606a3916f1e3438cd07aee6f3cbbc63b25a69",
  "served_replays_sha256": "7984e9418cc000e0d2cfef3a6c2d99bfb5dfc21fa5dc8a7e2d3a8d70332dd311",
  "tools_sha256": {
    "attest_validation.py": "cba27ba812712679a219c8aed51494d077c23dd0e700803a3b69fe8d011da816",
    "diag_generate.py": "ef220025579e8db4db45e301132918eb5227e7b38cd4c7154e4ce4e36e4f83b0",
    "final_record.py": "fa01d96b82151ea418bfbee8665506782d11b51f445881a30f6f02c1766a9b44",
    "run_evaluations.py": "440b64c9b2c6c0b2c01960a7ce96f1c917404093bbbc7dc996b3ad1c4cce10d3",
    "verdict.py": "65bf40e94f06f1f152b9b021b39ad9c4f8f2c9f3a3ae1785f03d2bf28e6d9cab"
  },
  "validation_tools_root_acceptance_sha256": "aca9ca099e65eca3c9672350067d5f6f96bbc8428e29a12dd02b074a02984f09",
  "verifier_inputs_sha256": "0b1bc111cf8abc5d553e53b6c1057865111195168bae6845e75a9bad59723533"
}
```
