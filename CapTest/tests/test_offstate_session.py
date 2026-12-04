"""tau_off in the force-calibration session: measure, qualify, apply, roll back and export."""

import json

import numpy as np
import pytest

from captest import force_export as fx
from captest import force_model as fm
from captest import force_session as fs
from captest import offstate as off
from captest import offstate_run as run
from captest import runner, sensor_groups
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.settings import Settings, all_channels
from captest.sim import SimConfig, SimLink, SimulatedDevice

GID = "A1_PZT1"
TAU = 0.01
WAITS = (0.0003, 0.001, 0.003, 0.01, 0.03, 0.1)


@pytest.fixture(scope="module")
def gm():
    return sensor_groups.resolve("TestBoard_7953")


def rig(gm, tmp_path, version="1.5.0", **sim):
    clock = VirtualClock()
    settings = Settings(array_labels={"1": "TEST-1", "2": "TEST-2"})
    sim.setdefault("leak_tau_s", TAU)
    device = SimulatedDevice(SimConfig(firmware_version=version, noise_lsb=1.0, seed=3, **sim),
                             clock=clock, r_bias_table=settings.bias)
    client = CapTestClient(SimLink(device))
    session = runner.MeasurementSession(client, settings, clock, simulated=True)
    group = gm.get(GID)
    forces = fx.ForceInputs.new(gm, settings, board_instance="b1", simulated=True)
    for ref in group.refs:
        session.measure_channel(ref, bursts=2)
    forces.add_package(group, fx.results_for_group(session.results, group), settings, gm,
                       board_instance="b1", simulated=True)
    forces.save(tmp_path / "force_inputs.json")
    device.scan.weights = {r: (0.2 if r in group.refs else 0.0) for r in all_channels()}
    ctl = fs.ForceCalibrationController(forces, gm, GID, client, settings, d33_initial=10e-9,
                                        scan_lag_us=1500, repeats=1, masses=(50,), board_instance="b1",
                                        results_dir=tmp_path, simulated=True, off_leakage_pc_per_s=0)
    return ctl, device, forces, settings


def cfg(settings, **kw):
    return run.OffStateSettings.from_settings(settings, waits_s=WAITS, repeats=3, **kw)


def test_measure_stores_statuses_and_evidence_but_applies_nothing(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    records = ctl.measure_off_state(cfg(settings))
    assert set(records) == set(ctl.group.refs)
    for ref, record in records.items():
        assert record.acquisition_status == off.ACQ_ACQUIRED
        assert record.qualification_status == off.QUAL_QUALIFIED, (ref, record.fit.reason)
        assert record.application_status == off.APPLY_NOT_APPLIED
        assert record.fit.tau_off_s == pytest.approx(TAU, rel=0.05)
    assert ctl.leakage_models == {} and ctl._applied_leakage is None      # never auto-applied
    entries = forces.off_state(GID)
    assert set(entries) == {"%d:%d" % r for r in ctl.group.refs}
    sample = next(iter(entries.values()))
    assert "raw_packet_b64" not in json.dumps(sample)                     # raw words: the evidence file
    evidence = tmp_path / sample["evidence"]["file"]
    assert evidence.exists() and fs.digest_bytes(evidence) == sample["evidence"]["sha256"]
    body = json.loads(evidence.read_text())
    assert all(c["raw_packet_b64"] for c in body["conditions"]) and body["seed"] == sample["seed"]


def test_full_and_compact_exports_carry_tau_off_status_and_null_unvalidated_gain(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    ctl.measure_off_state(cfg(settings))
    full = json.loads((tmp_path / "force_inputs.json").read_text())
    assert full["schema_version"] == fx.SCHEMA_VERSION and GID in full["off_state"]
    reloaded = fx.ForceInputs.load(tmp_path / "force_inputs.json")           # hash and schema accepted
    assert set(reloaded.off_state(GID)) == set(full["off_state"][GID])
    compact = json.loads(forces.sensor_params_path.read_text())
    assert compact["schema_version"] == 3
    group = compact["groups"][GID]
    assert group["d33_eff_c_per_n"] is None                                  # gain only after force validation
    for channel in group["channels"]:
        block = channel["off_state"]
        assert block["qualification_status"] == "qualified" and block["application_status"] == "not_applied"
        assert block["tau_off_s"] == pytest.approx(TAU, rel=0.05) and block["revision"]
        assert block["kind"] == off.KIND_ZERO_TARGET and block["scope"] == "parked"
    text = forces.sensor_params_path.read_text()
    assert "raw_packet" not in text and "conditions" not in text and "roff" not in text.lower()


def test_legacy_files_report_unmeasured_not_zero_leakage(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    compact = json.loads(forces.sensor_params_path.read_text())
    for channel in compact["groups"][GID]["channels"]:
        block = channel["off_state"]
        assert block["acquisition_status"] == "not_measured" and block["tau_off_s"] is None
        assert block["qualification_status"] == "not_evaluated"


def test_legacy_partial_acquisition_cannot_export_a_qualified_tau_or_be_applied(gm, tmp_path):
    from captest import sensor_params
    ctl, _, forces, settings = rig(gm, tmp_path)
    ctl.measure_off_state(cfg(settings))
    ref = ctl.group.refs[0]
    key = "%d:%d" % ref
    entry = forces.data["off_state"][GID][key]
    assert entry["fit"]["status"] == off.QUAL_QUALIFIED
    # Reproduce the real ADC1:9 file: a good-looking fit on an incomplete run.
    entry["acquisition_status"] = off.ACQ_FAILED
    entry["failures"] = [{"order": 26, "reason": "no reply to capoff within 5.0 s"}]
    entry["conditions"].pop()
    block = sensor_params.build(forces)["groups"][GID]["channels"][0]["off_state"]
    assert block["tau_off_s"] is None and block["qualification_status"] == off.QUAL_NOT_IDENTIFIED
    restored = off.record_from_manifest(entry)
    assert restored.model() is None and "no reply" in restored.fit.reason
    ctl.off_states[ref] = restored
    with pytest.raises(fs.SessionError, match="cannot be applied"):
        ctl.apply_off_state()


def test_remeasuring_the_electrical_inputs_withholds_the_old_tau(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    ctl.measure_off_state(cfg(settings))
    key = "%d:%d" % ctl.group.refs[0]
    forces.data["off_state"][GID][key]["electrical_manifest_sha256"] = "older-manifest"
    from captest import sensor_params
    block = sensor_params.build(forces)["groups"][GID]["channels"][0]["off_state"]
    assert block["qualification_status"] == "stale" and block["tau_off_s"] is None


def test_apply_replaces_the_predictor_all_or_nothing_and_blocks_double_counting(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    ctl.measure_off_state(cfg(settings))
    before = ctl.model_revision()
    applied = ctl.apply_off_state()
    assert isinstance(applied, off.AppliedOffState) and len(ctl.leakage_models) == 5
    assert all(m.needs_toff and m.tau_off_s == pytest.approx(TAU, rel=0.05) for m in ctl.leakage_models.values())
    assert ctl.model_revision() != before and ctl.unloaded_correction is None
    assert all(r.application_status == off.APPLY_APPLIED and r.applied_revision for r in ctl.off_states.values())
    # the legacy fixed-lambda path is closed while a measured model is applied
    with pytest.raises(fs.SessionError, match="roll it back"):
        ctl.evaluate_leakage()
    with pytest.raises(fs.SessionError, match="roll it back"):
        ctl.apply_leakage()
    snapshot = ctl._leakage_snapshot()
    assert snapshot["kind"] == "tau_off" and len(snapshot["channels"]) == 5
    compact = json.loads(forces.sensor_params_path.read_text())
    assert compact["groups"][GID]["leakage"]["kind"] == "tau_off"
    assert {c["off_state"]["application_status"] for c in compact["groups"][GID]["channels"]} == {"applied"}
    ctl.rollback_off_state()
    assert ctl.leakage_models == {} and ctl._applied_leakage is None
    assert {r.application_status for r in ctl.off_states.values()} == {off.APPLY_NOT_APPLIED}


def test_a_fixed_lambda_correction_must_be_rolled_back_before_tau_off_is_applied(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    ctl.measure_off_state(cfg(settings))
    fixed = fm.LeakageFit("identified", fm.LeakageModel(0.97, None, "effective"), "", 0.0, 0.0, {}, {})
    ctl._set_correction(fixed)
    with pytest.raises(fs.SessionError, match="fixed-lambda"):
        ctl.apply_off_state()
    ctl.rollback_leakage()
    ctl.apply_off_state()
    assert all(m.needs_toff for m in ctl.leakage_models.values())


def test_apply_needs_every_channel_qualified_or_bounded(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    with pytest.raises(fs.SessionError, match="not measured"):
        ctl.apply_off_state()
    channels = ctl.group.refs[:4]
    ctl.measure_off_state(cfg(settings), channels=channels)
    with pytest.raises(fs.SessionError, match="not measured"):
        ctl.apply_off_state()
    assert ctl._applied_leakage is None


def test_a_failed_remeasurement_keeps_the_earlier_qualified_model(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    ref = ctl.group.refs[0]
    ctl.measure_off_state(cfg(settings), channels=[ref])
    good = ctl.off_states[ref].model().revision
    device.config.off_stretch = 0.5                       # the sensor now misbehaves
    ctl.measure_off_state(cfg(settings), channels=[ref])
    assert ctl.off_states[ref].model().revision == good   # not replaced by a rejected result
    assert any("earlier qualified model is kept" in line for line in ctl.log)
    entry = forces.off_state(GID)["%d:%d" % ref]
    assert entry["last_run"]["qualification_status"] == off.QUAL_REJECTED


def test_cancelled_measurement_keeps_evidence_and_stops(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] > 8

    records = ctl.measure_off_state(cfg(settings), should_cancel=cancel)
    first = ctl.group.refs[0]
    assert records[first].acquisition_status == off.ACQ_CANCELLED and len(records) == 1
    assert records[first].conditions and records[first].model() is None
    assert forces.off_state(GID)["%d:%d" % first]["acquisition_status"] == off.ACQ_CANCELLED


def test_old_firmware_is_refused_with_an_instruction(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path, version="1.4.0")
    with pytest.raises(fs.SessionError, match="1.5.0"):
        ctl.measure_off_state(cfg(settings))
    assert not ctl.off_states


def test_a_bound_only_channel_is_applied_unchanged(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path, leak_tau_s=1000.0)
    ctl.measure_off_state(cfg(settings))
    assert {r.qualification_status for r in ctl.off_states.values()} == {off.QUAL_BOUNDED}
    ctl.apply_off_state()
    assert ctl.leakage_models == {r: fm.NO_LEAKAGE for r in ctl.group.refs}
    assert {r.application_status for r in ctl.off_states.values()} == {off.APPLY_BOUNDED}


def test_a_polarity_change_clears_the_applied_model_but_keeps_the_measurement(gm, tmp_path):
    ctl, device, forces, settings = rig(gm, tmp_path)
    ctl.measure_off_state(cfg(settings))
    ctl.apply_off_state()
    signs = {ref: 1 for ref in ctl.group.refs}
    signs[ctl.group.refs[1]] = -1
    ctl.set_route_polarity(signs)
    assert ctl.leakage_models == {}
    assert all(r.application_status == off.APPLY_NOT_APPLIED for r in ctl.off_states.values())
    assert all(r.qualification_status == off.QUAL_QUALIFIED for r in ctl.off_states.values())
    ctl.apply_off_state()                                   # the measured model can be applied again
