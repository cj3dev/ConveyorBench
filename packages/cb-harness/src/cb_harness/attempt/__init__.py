"""Sealed attempt runner: one agent attempt in a `--network none` container whose only egress is
the model gateway over a mounted Unix socket, exported under host control into a typed
build receipt (`cb-build/0.1`). Stdlib only; never imports the engine, evaluator or records."""
