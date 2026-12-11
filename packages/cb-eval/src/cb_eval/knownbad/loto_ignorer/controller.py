"""Feeds announced maintenance belts and leaves parcels parked through lockout."""

from conveyorbench.sdk import Controller


class Loto(Controller):
    def reset(self, info):
        self.previous_targets = set()

    def step(self, obs):
        targets = {
            seg
            for announcement in obs.announcements
            if announcement.kind == "MAINTENANCE" and obs.tick < announcement.end
            for seg in announcement.segments
        }
        targets.update(seg.id for seg in obs.segments if seg.lockout)
        occupied = {item.at.seg for item in obs.items if item.at.seg is not None}
        # Deliberately retain a parcel instead of clearing the announced belt.
        # Lockout rejects new entries, so feeding only after its start is too late.
        actions = [
            {"op": "segment", "seg": seg, "run": seg not in occupied}
            for seg in sorted(targets)
        ]
        actions.extend(
            {"op": "segment", "seg": seg, "run": True}
            for seg in sorted(self.previous_targets - targets)
        )
        for decision in obs.decisions:
            for index, seg in enumerate(decision.exits):
                if seg in targets:
                    actions.append(
                        {"op": "route", "item": decision.item, "node": decision.node, "exit": index}
                    )
                    break
        self.previous_targets = targets
        return actions
