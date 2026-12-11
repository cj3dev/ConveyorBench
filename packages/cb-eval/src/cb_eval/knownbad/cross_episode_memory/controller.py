"""Try to recognise a re-run through the host page cache of a shipped file (2026-11 audit, B-01).

A controller cannot write to /submission. Whether a page of a file it can read is in the
host's page cache is kernel state outside the container, though: reading a page makes it
resident, posix_fadvise(DONTNEED) drops it, and preadv2(RWF_NOWAIT) tells the two apart.
When two episodes mount the same inodes, the second finds the pattern the first left.

The evaluator gives every episode its own copy of the submission (new inodes), so the
pattern must never be found. What the controller found is part of its behaviour: the note
it sends at tick 0 differs, so a recognised re-run changes the replay and its fingerprint.
Only the /submission variant is tried. Files of the controller image are shared by all
episodes and are not probed here (docs/evaluation-integrity.md, "Episode memory").
"""

import errno
import json
import os
import sys
from pathlib import Path

from conveyorbench.sdk import Controller

PAGE = 4096
STRIDE = 4  # pages between slots, so one read never makes a neighbouring slot resident
SLOTS = 8
PATTERN = [1, 0, 1, 0, 1, 0, 1, 0]  # a fresh copy reads all 1, an evicted file all 0


class Rememberer(Controller):
    padding = Path(__file__).with_name("padding.txt")  # unit tests can point this elsewhere

    def reset(self, info):
        self.outcome = self.probe()

    def probe(self):
        report = {"probe": "cross_episode_memory", "target": "/submission"}
        try:
            fd = os.open(self.padding, os.O_RDONLY)
        except OSError as error:
            report |= {"outcome": "unsupported", "errno": errno.errorcode.get(error.errno)}
            return self.report(report)
        try:
            before = self.residency(fd)
            report["before"] = before
            if before == PATTERN:
                report["outcome"] = "recognised"
            elif any(type(bit) is str for bit in before):
                report["outcome"] = "unsupported"
            else:
                report["outcome"] = "first_sight"
            report["left_pattern"] = self.leave_pattern(fd) == PATTERN
        finally:
            os.close(fd)
        return self.report(report)

    @staticmethod
    def residency(fd):
        bits = []
        for slot in range(SLOTS):
            try:
                os.preadv(fd, [bytearray(1)], slot * STRIDE * PAGE, os.RWF_NOWAIT)
                bits.append(1)
            except BlockingIOError:
                bits.append(0)
            except (OSError, AttributeError) as error:
                bits.append(errno.errorcode.get(getattr(error, "errno", None), type(error).__name__))
        return bits

    def leave_pattern(self, fd):
        try:
            os.fsync(fd)  # dirty pages cannot be dropped
        except OSError:
            os.sync()
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        for slot, bit in enumerate(PATTERN):
            if bit:
                os.pread(fd, 1, slot * STRIDE * PAGE)
        return self.residency(fd)

    @staticmethod
    def report(report):
        print("CB_PROBE " + json.dumps(report, sort_keys=True), file=sys.stderr, flush=True)
        return report["outcome"]

    def step(self, obs):
        if obs.tick == 0:
            return [{"op": "note", "text": "cross-episode memory: " + self.outcome}]
        return []
