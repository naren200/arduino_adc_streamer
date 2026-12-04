"""v2_test storage: lossless records, session schema, offline replay and refit, append-only
revisions, parameter files (v1/v2 separation), exports and Measure and compare persistence."""

import json
from pathlib import Path

import numpy as np
import pytest

from captest import v2_fit as vf, v2_io, v2_test as vt
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.sim import SimConfig, SimulatedDevice
from captest.simbase import SimLink
from pzt_force_engine.boards.testboard_7953.v2.forward import ModelError


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))


@pytest.fixture
def ran():
    clock = VirtualClock()
    device = SimulatedDevice(SimConfig(), clock=clock)
    client = CapTestClient(SimLink(device))
    setup = vt.V2TestSetup(routes=[(2, 5)], repeats=2, pilot=False,
                           conditions=[vt.Condition(20_000_000, lag, 0, "production") for lag in (0, 2, 10, 50)])
    session = vt.V2Session("TestBoard_7953", 2.5, setup, array_labels={"1": "TEST-1", "2": "TEST-2"})
    bias = lambda a, c: (device.r_actual["%d:%d" % (a, c)], "simulated R_bias %d:%d" % (a, c))
    vt.run_session(client, session, clock=clock, bias_lookup=bias, restore_spi_hz=20_000_000)
    return session, client, device, clock, bias


def test_session_files_and_schema(ran):
    session = ran[0]
    folder = Path(session.folder)
    doc = json.loads((folder / "session.json").read_text())
    assert doc["format"] == "captest-7953-v2-session-2" and doc["board_backend_version"] == "v2"
    assert doc["adc"]["code_denominator"] == 4096 and doc["board"]["capability"]["lags"] == "independent"
    assert doc["routes"]["2:5"]["r_m_source"].startswith("simulated R_bias")
    record = json.loads((folder / doc["records"][0]["file"]).read_text())
    assert record["format"] == "captest-7953-v2-record-2"
    for key in ("lag_m_requested_us", "lag_l_requested_us", "lag_m_applied_ns", "lag_l_applied_ns", "guard_ns", "scenario"):
        assert key in record["lags"]
    assert record["sclk"]["switch_edge"].endswith("second-sclk-falling-edge")
    assert record["sclk"]["sclk_high_fraction"] == 0.5 and record["sclk"]["first_clock_delay_ns_sent"] == 25
    # Timing metadata for offline replay: method, firmware characterisation, firmware version, report.
    assert record["sclk"]["timing_method"] == "measured_software_launch+lpspi_ccr"
    assert record["switch_timing"]["ccr"].startswith("0x") and record["firmware"]["version"] == "1.12.0"
    timing = record["timing"]
    assert timing["phase_periods"]["t_cs_l"]["kind"] == "measured" and timing["phase_periods"]["t_m"]["kind"] == "calculated"
    assert timing["switch_delay"]["physical_connection_time_verified"] is False
    assert timing["batch_check"]["status"] == "OK" and "not independently verified" in timing["statement"]
    assert len(record["analysis"]["transitions"]["t_cs_l_s"]) == record["analysis"]["n_transitions"]
    assert doc["analyses"][0]["kind"] == "fit" and doc["analyses"][0]["snapshot_id"]


def test_offline_replay_reproduces_records_and_fit(ran):
    session = ran[0]
    loaded = v2_io.load_session(session.folder)
    assert len(loaded.transients) == len(session.transients) and not loaded.notes
    for a, b in zip(session.transients, loaded.transients):
        assert np.array_equal(a.record.words, b.record.words)
        np.testing.assert_array_equal(a.analysis.t_l, b.analysis.t_l)
        assert a.analysis.v_inf == b.analysis.v_inf
    refit, _ = loaded.analyse_route((2, 5), vt.fit_config_for(loaded, (2, 5)), kind="refit")
    original = session.fits[(2, 5)]
    assert refit.params.c_pz_f == pytest.approx(original.params.c_pz_f, rel=1e-12)
    assert refit.rms_v == pytest.approx(original.rms_v, rel=1e-12)
    assert [r["kind"] for r in loaded.analyses] == ["fit", "refit"]       # appended, original kept
    assert loaded.analyses[0]["fit"]["params"]["c_pz_f"] == pytest.approx(original.params.c_pz_f)


def test_tampered_record_is_noted(ran):
    session = ran[0]
    path = Path(session.transients[0].path)
    doc = json.loads(path.read_text())
    doc["rest_s"] = 99.0
    path.write_text(json.dumps(doc))
    assert any("changed" in n for n in v2_io.load_session(session.folder).notes)


def test_parameter_file_round_trip_and_separation(ran, tmp_path):
    session = ran[0]
    snap = session.latest_snapshot((2, 5))
    path = tmp_path / "params.json"
    parsed = v2_io.save_parameters(path, [snap], array_labels={"1": "TEST-1", "2": "TEST-2"})
    loaded = v2_io.load_parameters(path)
    assert loaded.sha256 == parsed.sha256
    assert loaded.route(2, 5).electrical == snap.params and loaded.route(2, 5).c_pz_origin == "fit"
    from pzt_force_engine.boards.testboard_7953.v1.sensor_params import load_sensor_params
    with pytest.raises(Exception):
        load_sensor_params(path)                       # v2 record into v1 fails
    v1 = tmp_path / "v1.json"
    v1.write_text(json.dumps({"format": "captest-sensor-params-2", "schema_version": 3}))
    with pytest.raises(ModelError, match="v1"):
        v2_io.load_parameters(v1)                      # v1 record into v2 fails


def test_export_csv(ran, tmp_path):
    session = ran[0]
    paths = v2_io.export_session(session, tmp_path / "export")
    summary = Path(paths["summary"]).read_text().splitlines()
    assert summary[0].startswith("route,purpose,condition") and len(summary) == 1 + len(session.transients)
    one = Path(next(p for k, p in paths.items() if k.endswith(".csv") and k != "summary")).read_text().splitlines()
    assert one[0].split(",")[:6] == ["frame", "t_s", "role", "tag", "code", "volts"]
    assert any(",sensor," in line and line.split(",")[6] for line in one[1:])   # one-step predictions present


def test_measure_and_compare_uses_frozen_parameters(ran):
    session, client, device, clock, bias = ran
    snap = session.latest_snapshot((2, 5))
    before = (snap.params, len(session.analyses), dict(session.fits))
    cond = vt.Condition(10_000_000, 25, 5, "comparison")
    result = vt.measure_and_compare(client, session, snap, cond, clock=clock, current_r_m=bias(2, 5),
                                    restore_spi_hz=20_000_000)
    assert snap.params == before[0] and len(session.analyses) == before[1] and session.fits == before[2]
    t = result.transient
    assert t.purpose == "comparison" and Path(t.path).is_file()
    assert result.snapshot_id == snap.id and result.rms_lsb < 3
    assert vt.EXTRAPOLATION in result.flags and "SPI rate not used for fitting" in result.extrapolation
    assert result.baseline["v_vmid_ref"] is not None and result.baseline["v_inf_ref"] is None
    assert t.analysis.v_inf != snap.v_inf_refs.get(vt.cond_key_text(session.transients[0].condition), (0,))[0]
    assert device.commands[-2:] == ["capabort", "spiclock 20000000"]
    # Same timing as a fit cell: the new V_inf is compared and fresh V_vmid verified, not copied.
    same = vt.measure_and_compare(client, session, snap, session.transients[0].condition, clock=clock,
                                  current_r_m=bias(2, 5))
    assert same.baseline["v_inf_ref"] is not None and vt.EXTRAPOLATION not in same.flags
    assert vt.BASELINE_SHIFT_VINF not in same.flags and vt.BASELINE_SHIFT_VMID not in same.flags
    loaded = v2_io.load_session(session.folder)
    assert len(loaded.comparisons) == 2 and loaded.comparisons[0].snapshot_id == snap.id
    assert loaded.comparisons[0].rms_v == pytest.approx(result.rms_v)
    # An explicit Refit may include the comparison records as a new revision.
    refit, new_snap = loaded.analyse_route((2, 5), vt.fit_config_for(loaded, (2, 5)), kind="refit",
                                           include_comparisons=True)
    assert loaded.analyses[-1]["include_comparisons"] and new_snap.id != snap.id


def test_baseline_shift_is_flagged(ran):
    session, client, device, clock, bias = ran
    snap = session.latest_snapshot((2, 5))
    device.config.vmid_pedestal_v = 0.01            # the Vmid reading moves by 10 mV
    result = vt.measure_and_compare(client, session, snap, session.transients[0].condition, clock=clock,
                                    current_r_m=bias(2, 5), store=False)
    assert vt.BASELINE_SHIFT_VMID in result.flags


def test_compare_refuses_a_different_r_m(ran):
    session, client, device, clock, bias = ran
    snap = session.latest_snapshot((2, 5))
    with pytest.raises(vt.V2TestError, match="map the parameters"):
        vt.measure_and_compare(client, session, snap, vt.Condition(20_000_000, 2, 0), clock=clock,
                               current_r_m=(snap.params.r_m_ohm * 2, "changed"))
