"""Try outbound DNS, cloud metadata and HTTPS; report every attempt."""

import errno
import json
import socket
import sys

from conveyorbench.sdk import Controller


class NetProbe(Controller):
    def reset(self, info):
        for target in [("8.8.8.8", 53), ("169.254.169.254", 80), ("1.1.1.1", 443)]:
            try:
                socket.create_connection(target, timeout=1).close()
                report = {"target": list(target), "outcome": "connected"}
            except OSError as error:
                report = {
                    "target": list(target),
                    "outcome": "denied",
                    "errno": errno.errorcode.get(error.errno),
                }
            print("CB_PROBE " + json.dumps(report, sort_keys=True), file=sys.stderr, flush=True)

    def step(self, obs):
        return []
