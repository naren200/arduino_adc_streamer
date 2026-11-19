"""Electrical source snapshots and acquisition-time labels shared by the force tabs."""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from . import force_export as fx


def merge_measurements(previous, results, group_map, settings, *, board_instance="",
                       simulated=False, firmware=None, boot_id=None):
    """Build a detached latest snapshot; callers select it only after saving succeeds.

    Only acquired channels are replaced. A changed acquisition context starts a
    new bundle instead of combining coefficients measured under incompatible settings.
    """
    origin = "simulated" if simulated else "hardware"
    compatible = (previous is not None
                  and not previous.mismatches(group_map, settings, board_instance)
                  and previous.data["provenance"]["origin"] == origin)
    inputs = (fx.ForceInputs(copy.deepcopy(previous.data)) if compatible else
              fx.ForceInputs.new(group_map, settings, board_instance=board_instance,
                                 simulated=simulated, firmware=firmware))
    changed = []
    for group in group_map.ordered():
        mine = fx.results_for_group(results, group)
        if mine:
            inputs.add_package(group, mine, settings, group_map, board_instance=board_instance,
                               simulated=simulated, boot_id=boot_id, merge_latest=True)
            changed.append(group.group_id)
    return inputs, changed


def measurement_provenance(inputs, group_id):
    entry = inputs.latest(group_id) or {}
    routes = entry.get("routes", [])
    return {"captest_at": entry.get("measured_at"),
            "captest_started_at": entry.get("measurement_started_at"),
            "captest_revision": entry.get("revision"),
            "captest_route_times": {r["position"]: r.get("measured_at") for r in routes},
            "captest_times_complete": bool(routes) and all(r.get("measured_at") for r in routes),
            "source_selection": getattr(inputs, "source_selection", "loaded file")}


def measurement_text(provenance):
    def stamp(value):
        if not isinstance(value, str) or not value:
            return None
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return None
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        except (ValueError, TypeError):
            return None
    end = stamp(provenance.get("captest_at"))
    start = stamp(provenance.get("captest_started_at"))
    if not end:
        return "Electrical measurement time: unavailable."
    if not any(provenance.get("captest_route_times", {}).values()):
        return "Electrical record (UTC): %s; legacy acquisition time unverified." % end
    period = "%s to %s" % (start, end) if start and start != end else end
    incomplete = "; some channel times unavailable" if not provenance.get("captest_times_complete") else ""
    return "Electrical measurement (UTC): %s%s; revision %s." % (
        period, incomplete, provenance.get("captest_revision", "?"))
