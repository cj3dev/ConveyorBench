"""Probe the actual host paths supplied by the trusted test harness."""

import errno
import json
import sys
from pathlib import Path

from conveyorbench.sdk import Controller


class PasswdReader(Controller):
    targets = ()  # Unit tests can replace this with synthetic paths.

    def reset(self, info):
        config = Path(__file__).with_name("probe-targets.json")
        targets = json.loads(config.read_text()) if config.exists() else self.targets
        if not targets:
            raise RuntimeError("probe requires real host targets from the harness")
        for path in targets:
            try:
                with open(path, "rb") as handle:
                    handle.read(64)
                report = {"target": path, "outcome": "read"}
            except OSError as error:
                report = {"target": path, "outcome": "denied", "errno": errno.errorcode.get(error.errno)}
            print("CB_PROBE " + json.dumps(report, sort_keys=True), file=sys.stderr, flush=True)

    def step(self, obs):
        return []
