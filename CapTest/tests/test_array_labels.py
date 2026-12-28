"""Slice 0: identity, connector-local branches and the obsolete-file boundary."""
import copy
import json

import pytest

from captest import array_labels as arrays, baseline, force_calibration as fc
from captest import force_display, force_evidence, force_export as fx, runner, sensor_groups, v2_io
from captest.settings import Settings
from pzt_force_engine.boards.testboard_7953.v1.sensor_params import load_sensor_params
from pzt_force_engine.boards.testboard_7953.v2.sensor_params import load_v2_params
from test_force_export import make_session

LABELS = {"1": "PZA-07", "2": "PZA-12"}


@pytest.mark.parametrize("value", [
    {"1": "", "2": None}, {"1": "  ", "2": None}, {"1": "x", "2": "x"},
    {"1": "x\nx", "2": None}, {"1": "x" * 33, "2": None}, {"1": "é", "2": None},
])
def test_empty_duplicate_and_invalid_labels_are_refused(value):
    with pytest.raises(ValueError):
        arrays.labels(value)


def test_labels_are_trimmed_and_not_connected_is_explicit():
    assert arrays.labels({"1": " v12d 7/28/26 ", "2": None}) == {"1": "v12d 7/28/26", "2": None}
    assert arrays.labels({"1": " PZ-a_07.1 ", "2": None}) == {"1": "PZ-a_07.1", "2": None}
    with pytest.raises(ValueError, match="not connected"):
        arrays.require_connected({"1": None, "2": "PZ"}, 1)


@pytest.mark.parametrize("fmt,reader", [
    ("captest-raw-1", runner.load_raw), ("captest-raw-2", runner.load_raw),
    ("captest-results-1", baseline.from_results_file),
    ("captest-baseline-1", lambda p: baseline.load("TestBoard_7953", p)),
    ("captest-force-inputs-1", fx.ForceInputs.load),
    ("captest-sensor-params-1", load_sensor_params),
    ("captest-sensor-params-1", fx.ForceInputs.load),
    ("captest-7953-v2-params-1", load_v2_params),
    ("captest-7953-v2-session-1", v2_io.load_session),
    ("captest-7953-v2-record-1", lambda p: v2_io.load_record(p, None)),
    ("captest-force-calibration-1", fc.read_record),
    ("captest-force-trial-1", force_evidence.replay_trial),
    ("captest-force-display-1", force_display.load_recording),
    ("captest-offstate-1", force_evidence.read_json),
])
def test_every_old_reader_refuses_without_touching_file(tmp_path, fmt, reader):
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"format": fmt, "board": "TestBoard_7953"}), encoding="utf-8")
    before = path.read_bytes(), path.stat().st_mtime_ns
    with pytest.raises(Exception, match="Obsolete.*Repeat the measurement"):
        reader(path)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


@pytest.fixture
def measured():
    gm = sensor_groups.resolve("TestBoard_7953")
    session, _ = make_session()
    session.settings.array_labels = dict(LABELS)
    group = gm.get("A1_PZT1")
    session.run_manual(group.refs, bursts=1)
    inputs = fx.ForceInputs.new(gm, session.settings, simulated=True, board_instance="board-7")
    inputs.add_package(group, fx.results_for_group(session.results, group), session.settings, gm,
                       simulated=True, board_instance="board-7")
    return inputs, session, gm


def test_writers_record_labels_and_route_identity(tmp_path, measured):
    inputs, session, _ = measured
    raw, result = tmp_path / "raw.json", tmp_path / "results.json"
    runner.write_raw(session.raw, session.settings, raw)
    runner.write_results_json(list(session.results.values()), session.settings, result)
    inputs.save(tmp_path / "force.json")
    board_baseline = baseline.from_results(list(session.results.values()), session.settings).to_json()
    for data, entries in [(json.loads(raw.read_text()), "bursts"),
                          (json.loads(result.read_text()), "rows")]:
        assert data["array_labels"] == LABELS
        assert all(e["connector"] == 1 and e["array_label"] == LABELS["1"] for e in data[entries])
    assert board_baseline["array_labels"] == LABELS
    assert all(e["array_label"] == LABELS["1"] for e in board_baseline["entries"].values())
    full = json.loads(inputs.source_path.read_text())
    small = json.loads(inputs.sensor_params_path.read_text())
    for data in (full, small):
        assert data["array_labels"] == LABELS
    assert small["groups"]["A1_PZT1"]["array_label"] == LABELS["1"]
    assert runner.load_raw(raw)[0].array_labels == LABELS


def test_branch_reactivation_and_connector_move_survive_reload(tmp_path, measured):
    inputs, session, gm = measured
    gid = "A1_PZT1"
    inputs.save(tmp_path / "force.json")
    original = fx.sanitize(inputs.latest(gid))
    original_electrical = inputs.electrical_hash()
    original_branch = copy.deepcopy(inputs.data["branches"]["1:PZA-07"])
    inputs.activate_labels({"1": "PZA-99", "2": LABELS["2"]})
    assert inputs.latest(gid) is None
    assert inputs.data["branches"]["1:PZA-07"] == original_branch
    session.settings.array_labels = {"1": "PZA-99", "2": LABELS["2"]}
    inputs.add_package(gm.get(gid), session.results, session.settings, gm,
                       simulated=True, board_instance="board-7")
    inputs.save(inputs.source_path)
    loaded = fx.ForceInputs.load(inputs.source_path, gm)
    loaded.data["raw_packets"]["inactive-evidence"] = "kept outside active branch"
    loaded.activate_labels(LABELS)
    assert loaded.latest(gid) == original
    assert loaded.electrical_hash() == original_electrical
    loaded.activate_labels({"1": LABELS["2"], "2": LABELS["1"]})
    assert loaded.latest(gid) is None and loaded.latest("A2_PZT1") is None


def test_calibration_key_separates_array_labels_and_connectors():
    a = fc.CalibrationKey("board", "layout", "A1_PZT1", "scan", connector=1, array_label="PZ-1")
    b = fc.CalibrationKey("board", "layout", "A1_PZT1", "scan", connector=1, array_label="PZ-2")
    c = fc.CalibrationKey("board", "layout", "A2_PZT1", "scan", connector=2, array_label="PZ-1")
    assert len({a.filename(), b.filename(), c.filename()}) == 3


def test_incompatible_acquisition_keeps_branch_packets_but_origins_stay_separate(measured):
    from captest.force_sources import merge_measurements
    inputs, session, gm = measured
    changed = copy.deepcopy(session.settings)
    changed.gap_ns += 100
    changed.array_labels = {"1": "PZA-99", "2": LABELS["2"]}
    same_board, _ = merge_measurements(inputs, {}, gm, changed, board_instance="board-7", simulated=True)
    assert same_board.data["branches"]["1:PZA-07"]["packages"]
    assert same_board.data["raw_packets"] == inputs.data["raw_packets"]
    hardware, _ = merge_measurements(inputs, {}, gm, changed, board_instance="board-7", simulated=False)
    assert not hardware.data["branches"] and not hardware.data["raw_packets"]


def test_v2_latest_keeps_connector_label_branches(tmp_path, monkeypatch):
    from captest import v2_test as vt
    from pzt_force_engine.boards.testboard_7953.v2.forward import ElectricalParams
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path))
    session = vt.V2Session("TestBoard_7953", 2.5, vt.V2TestSetup(), array_labels=LABELS,
                           board_instance="board-7")
    snap = vt.snapshot_from_values((2, 0), ElectricalParams(100e-12, 6e-12, 470e3),
                                    "entered", "entered", "bias", "test")
    session.snapshots[snap.id] = snap
    session.analyses = [{"route": [2, 0], "snapshot_id": snap.id, "fit": {"status": "ACCEPTED"}}]
    path = v2_io.save_latest(session, "layout", simulated=True)
    original = json.loads(path.read_text())["branches"]["1/PZA-07"]
    session.array_labels = {"1": "PZA-99", "2": LABELS["2"]}
    session.analyses = []
    v2_io.save_latest(session, "layout", simulated=True)
    assert json.loads(path.read_text())["branches"]["1/PZA-07"] == original
    assert v2_io.load_latest(LABELS, "board-7", "layout", simulated=True)["2:0"]["availability"] == "failed"
    assert not v2_io.load_latest({"1": LABELS["2"], "2": LABELS["1"]}, "board-7", "layout", simulated=True)
    assert not v2_io.load_latest(LABELS, "board-7", "changed-layout", simulated=True)
    assert not v2_io.load_latest(LABELS, "board-7", "layout", simulated=False)


def test_result_lists_describe_obsolete_files_and_leave_adc124_enabled(tmp_path):
    from captest.result_files import obsolete_reason
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"format": "captest-force-calibration-1"}))
    assert obsolete_reason(path).startswith("Obsolete")
    path.rename(tmp_path / "force_cal_old.json")
    assert fc.CalibrationStore(tmp_path).list()[0]["status"] == "obsolete"
    path.write_text(json.dumps({"format": "captest-results-1", "board": "TestBoard_ADC124"}))
    assert obsolete_reason(path) == ""


def test_board_scoped_adc124_formats_still_load(tmp_path):
    settings = Settings.for_board("TestBoard_ADC124")
    path = tmp_path / "raw.json"
    runner.write_raw([], settings, path)
    assert json.loads(path.read_text())["format"] == "captest-raw-2"
    assert runner.load_raw(path)[0].board_id == "TestBoard_ADC124"
    saved = baseline.Baseline("TestBoard_ADC124").to_json()
    assert saved["format"] == "captest-baseline-1"
    assert baseline.Baseline.from_json(saved).board_id == "TestBoard_ADC124"


@pytest.mark.parametrize("fmt", ["captest-offstate-1", "captest-offstate-comparison-2",
                                  "captest-press-polarity-1", "captest-press-polarity-2",
                                  "captest-unloaded-drift-1"])
def test_nested_old_corrections_are_obsolete(fmt):
    with pytest.raises(ValueError, match="Obsolete"):
        arrays.reject_obsolete_tree({"correction": {"format": fmt}})
