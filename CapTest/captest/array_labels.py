"""TestBoard_7953 array identity; independent of widgets and acquisition."""
from pzt_force_engine.boards.testboard_7953.identity import (  # noqa: F401
    BOARD_TYPES, MAX_LABEL_LENGTH, ObsoleteFileError, check_entry, check_format, connector_for_adc,
    entry_identity, labels, require_connected, route_identity,
    reject_obsolete_tree,
)


def file_identity(settings):
    return {"array_labels": labels(settings.array_labels)} if settings.board_id in BOARD_TYPES else {}


def branch_key(connector, label):
    return "%d:%s" % (int(connector), label)


def stamp(document, array_labels, connector=None):
    """Attach identity to a newly created result and its route/package entries."""
    array_labels = labels(array_labels)

    def visit(value, inherited=None):
        if isinstance(value, list):
            for item in value:
                visit(item, inherited)
        elif isinstance(value, dict):
            own = inherited
            ref = value.get("ref", value.get("route"))
            if isinstance(ref, (tuple, list)) and len(ref) == 2:
                own = connector_for_adc(ref[0])
            elif isinstance(value.get("adc"), int):
                own = connector_for_adc(value["adc"])
            elif value.get("array") in (1, 2):
                own = value["array"]
            if own is not None:
                value.update(entry_identity(array_labels, own))
            for key, item in list(value.items()):
                if key in ("models", "read_map", "electrical_manifest", "branches", "settings", "setup"):
                    continue
                child = None
                if isinstance(key, str) and key.startswith("A") and "_PZT" in key:
                    child = int(key[1])
                elif isinstance(key, str) and ":" in key and all(p.isdigit() for p in key.split(":")):
                    child = connector_for_adc(int(key.split(":")[0]))
                visit(item, child)

    visit(document, connector)
    document["array_labels"] = array_labels
    return document


def protect_obsolete(path, expected):
    """Do not overwrite evidence from an earlier format, even on an explicit save."""
    import json
    from pathlib import Path
    path = Path(path)
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        fmt = data.get("format", "")
        if fmt.rpartition("-")[0] == expected.rpartition("-")[0]:
            check_format(data, expected, path.name)
            reject_obsolete_tree(data, path.name)
