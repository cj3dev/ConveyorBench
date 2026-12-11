"""Helper for test_batch.py: run verify_tree against the REAL public importer on a synthetic 3-file submission.

Usage: real_tree_check.py PUBLIC WORKDIR MUTATION   (MUTATION: none|helper|entrypoint|manifest|add_file|delete_helper|symlink_helper)
Prints one JSON line. No controller code is imported or executed; no engine, Docker or private data.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_batch as rb


def main(public, work, mutation):
    work = Path(work)
    runtime = rb.load_runtime(public)
    src = work / "synthetic-submission"
    src.mkdir()
    (src / "SUBMISSION.toml").write_text(
        'api="cb-ctrl/0.1"\ntask="sorthub"\nlanguage="python"\nentry="controller:Probe"\nname="naive"\n')
    (src / "controller.py").write_text("from helper import VALUE\nclass Probe: pass\n")
    (src / "helper.py").write_text('VALUE = "original"\n')
    imported = runtime.import_submission(src, work / "private" / "imports" / "naive")
    plan = SimpleNamespace(imported={"naive": imported}, runtime=runtime,
                           protocol={"controllers": {"naive": imported.sha256}})
    tree = imported.path
    if mutation == "helper":
        (tree / "helper.py").write_text('VALUE = "changed"\n')
    elif mutation == "entrypoint":
        (tree / "controller.py").write_text("class Probe: CHANGED = True\n")
    elif mutation == "manifest":
        text = (tree / "SUBMISSION.toml").read_text()
        (tree / "SUBMISSION.toml").write_text(text.replace("controller:Probe", "helper:Probe"))
    elif mutation == "add_file":
        (tree / "extra.py").write_text("CHANGED = True\n")
    elif mutation == "delete_helper":
        (tree / "helper.py").unlink()
    elif mutation == "symlink_helper":
        outside = work / "outside-helper.py"
        outside.write_text('VALUE = "changed"\n')
        (tree / "helper.py").unlink()
        (tree / "helper.py").symlink_to(outside)
    try:
        rb.verify_tree(plan, work / "private", "naive", "t")
        print(json.dumps({"code": None}))
    except rb.Rejected as error:
        print(json.dumps({"code": error.code}))


if __name__ == "__main__":
    main(*sys.argv[1:])
