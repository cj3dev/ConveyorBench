"""Helper for test_batch.py: load the scratch consumer source against the public repo and check synthetic inputs.

Usage: consumer_abi_check.py gates PUBLIC CONSUMER
       consumer_abi_check.py check PUBLIC CONSUMER WORKDIR PROTOCOL_SHA BINDING_SHA CANDIDATE
Prints one JSON line. Synthetic data only; the consumer is exec'd in memory (never installed or edited).
"""
import json
import sys
import types
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_batch as rb


def load_consumer(public, source):
    rb.load_runtime(public)
    q = types.ModuleType("cb_eval._qualify_under_test")
    q.__file__, q.__package__ = str(source), "cb_eval"
    sys.modules[q.__name__] = q
    exec(compile(Path(source).read_bytes(), str(source), "exec"), q.__dict__)  # noqa: S102
    return q


def main(argv):
    mode, public, source = argv[:3]
    q = load_consumer(public, source)
    if mode == "gates":
        print(json.dumps(q.GATES))
        return 0
    work, protocol_sha, binding_sha, candidate = argv[3:7]
    try:
        protocol = q.load_protocol(Path(work) / "protocol.json", protocol_sha)
        binding = q.load_binding(Path(work) / "binding.json", binding_sha, protocol_sha256=protocol_sha)
        found = q.verify_candidate(Path(candidate), binding, protocol)
        print(json.dumps({"ok": True, "days": len(found.roster)}))
    except q.QualificationError as error:
        print(json.dumps({"ok": False, "code": error.code, "detail": str(error)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
