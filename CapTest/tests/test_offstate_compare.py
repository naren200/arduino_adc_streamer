"""Compensated-space comparison is diagnostic and must not bypass qualification."""
import csv
import math

import numpy as np
import pytest

from captest import force_model as fm, offstate as off, offstate_compare as compare, offstate_run as run
from captest import sensor_groups

REF = (2, 0)
MODEL = fm.RouteModel(REF, 1e6, 80e-12, 1.25, .08, .02, .003, d_min=0, d_max=1.25)
CS = {"value_f": 40e-12, "source": "test sensor capacitance estimate"}


def conditions(kind):
    out = []
    for wait in (.0001, .0003, .001, .003, .01, .03, .1, .3):
        for repeat in range(3):
            sensor = 1.2 * math.exp(-wait / .2) if kind == "exponential" else 1.2 - 2.5 * wait
            d = 1.25 - sensor
            # Independent forward circuit equation; invert_probe must undo it.
            adc = 1.25 - math.exp(-1.4e-6 / 80e-6) * ((1 - .08 - .02 * d) * d + .003)
            out.append(off.OffCondition(len(out), wait, wait, 1.2, adc, 1.4e-6, 1.25, repeat=repeat))
    return out


@pytest.mark.parametrize("kind", ["linear", "exponential"])
def test_both_models_fit_the_same_compensated_medians_and_find_the_better_model(kind):
    cs = conditions(kind)
    output = compare.compare(cs, MODEL, CS)
    assert output["status"] == "fitted" and output["best_model"] == kind
    assert output["n_used"] == 24 and output["n_waits"] == 8
    assert len(output["linear"]["residuals_v"]) == len(output["exponential"]["residuals_v"]) == 8
    assert output[kind]["rms_v"] < 1e-8
    if kind == "linear":
        assert output["linear"]["slope_v_per_s"] == pytest.approx(-2.5)
        assert output["linear"]["charge_loss_c_per_s"] == pytest.approx(100e-12)
        assert output["linear"]["dq_dt_c_per_s"] == pytest.approx(-100e-12)
        assert output["charge_rate_basis"] == "sensor_capacitance_estimate"
    else:
        assert output["exponential"]["tau_off_s"] == pytest.approx(.2, rel=1e-6)
        assert output["exponential"]["amplitude_v"] == pytest.approx(1.2)


def test_median_comparison_retains_raw_outliers_but_not_in_the_group_centre():
    cs = conditions("linear")
    for c in cs[::3]:
        c.v_probe_v += .03
    output = compare.compare(cs, MODEL)
    assert output["best_model"] == "linear" and output["linear"]["slope_v_per_s"] == pytest.approx(-2.5)
    assert len(output["samples"]) == 24


def test_negative_or_out_of_domain_inversions_are_retained_and_excluded_from_both_fits():
    cs = conditions("exponential")
    bad = off.OffCondition(24, 1., 1., 1.2, .05, 1.4e-6, 1.25)
    cs.append(bad)
    output = compare.compare(cs, MODEL)
    assert output["n_excluded"] == 1 and output["n_used"] == 24
    sample = output["samples"][-1]
    assert sample["estimated_sensor_v"] < 0 and not sample["used"]
    assert "coverage" in sample["reason"]
    assert len(output["medians"]) == 8


def test_rejected_exponential_still_has_diagnostic_tau_without_a_usable_runtime_model():
    cs = conditions("linear")
    record = off.OffStateRecord(REF, conditions=cs,
                                plan=[{"order": c.order} for c in cs], acquisition_status=off.ACQ_ACQUIRED)
    run.qualify_record(record, MODEL)
    assert record.qualification_status == off.QUAL_REJECTED
    assert record.fit.comparison["exponential"]["tau_off_s"] > 0
    assert record.fit.comparison["best_model"] == "linear"
    assert record.runtime()["tau_off_s"] is None and record.model() is None
    loaded = off.OffStateRecord.from_json(record.to_json())
    assert loaded.fit.comparison == record.fit.comparison
    assert loaded.model() is None


def test_insufficient_or_invalid_data_does_not_invent_parameters():
    output = compare.compare(conditions("linear")[:6], MODEL)
    assert output["status"] == "not_fitted" and output["exponential"] == {} and output["linear"] == {}
    assert "three" in output["reason"]


def test_comparison_csv_contains_diagnostic_values_and_explicit_capacitance_basis(tmp_path):
    cs = conditions("linear")
    record = off.OffStateRecord(REF, conditions=cs,
                               plan=[{"order": c.order} for c in cs], acquisition_status=off.ACQ_ACQUIRED,
                               settings={"sensor_capacitance": CS})
    run.qualify_record(record, MODEL)
    path = compare.export_csv(tmp_path / "comparison.csv", {REF: record},
                              sensor_groups.resolve("TestBoard_7953"), {REF: {"file": "evidence.json"}})
    with path.open(encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["qualification_status"] == "rejected" and row["best_model"] == "linear"
    assert float(row["exp_tau_off_ms_diagnostic"]) > 0
    assert float(row["linear_charge_loss_c_per_s_estimate"]) == pytest.approx(100e-12)
    assert float(row["sensor_capacitance_f"]) == CS["value_f"]
    assert row["evidence"] == "evidence.json" and row["charge_rate_basis"] == "sensor_capacitance_estimate"


def test_missing_sensor_capacitance_keeps_voltage_slope_but_charge_rate_is_unavailable():
    output = compare.compare(conditions("linear"), MODEL)
    assert output["linear"]["slope_v_per_s"] == pytest.approx(-2.5)
    assert output["linear"]["charge_loss_c_per_s"] is None
    assert output["sensor_capacitance_f"] is None
    assert output["loaded_capacitance_f"] == MODEL.c_total


@pytest.mark.parametrize("change", [None, "method", "flags", "note", "negative"])
def test_sensor_capacitance_requires_a_matching_usable_board_baseline(change):
    route = {"c_total_f": 80e-12, "method": "vmid_cycles", "baseline": {
        "c_board_pf": 15., "method": "vmid_cycles", "flags": "", "note": ""}}
    if change == "method":
        route["baseline"]["method"] = "other"
    elif change in ("flags", "note"):
        route["baseline"][change] = "review needed"
    elif change == "negative":
        route["baseline"]["c_board_pf"] = 100
    cap = compare.sensor_capacitance_from_route(route)
    if change:
        assert cap == {}
    else:
        assert cap["value_f"] == pytest.approx(65e-12)
        assert cap["board_baseline_f"] == pytest.approx(15e-12)


def test_extended_waits_stop_at_300ms_but_firmware_still_supports_legacy_long_commands():
    waits = run.DEFAULT_WAITS_S + run.LONG_WAITS_S
    assert max(waits) == .3 and 1.0 not in waits and 3.0 not in waits


def test_adaptive_decisions_use_compensated_medians_and_stop_for_coverage():
    cs = conditions("exponential")
    cfg = run.OffStateSettings(waits_s=run.DEFAULT_WAITS_S + run.LONG_WAITS_S, adaptive=True)
    record = off.OffStateRecord(REF, conditions=cs, plan=[{"wait_s": c.wait_requested_s} for c in cs])
    decision = run.next_adaptive_wait(record, MODEL, cfg)
    assert decision["next_wait_s"] is None and "40%" in decision["reason"]
    # Independently generated slow sensor; change one of the three final repeats
    # to a fast-decay outlier. A median decision must still extend the wait.
    for c in cs:
        sensor = 1.2 * math.exp(-c.toff_s / 1.6)
        d = 1.25 - sensor
        c.v_probe_v = 1.25 - math.exp(-c.tc_s / 80e-6) * ((1 - .08 - .02 * d) * d + .003)
    cs[-1].v_probe_v = .5
    decision = run.next_adaptive_wait(record, MODEL, cfg)
    assert decision["next_wait_s"] == .6
    assert decision["latest_sensor_v"] == pytest.approx(1.2 * math.exp(-.3 / 1.6))
    # Inversion below the electrical model's domain must not cause further waiting.
    cs[-2].v_probe_v = -.1
    cs[-3].v_probe_v = -.1
    decision = run.next_adaptive_wait(record, MODEL, cfg)
    assert decision["next_wait_s"] is None and "coverage" in decision["reason"]


@pytest.mark.parametrize("maximum, waits", [(float("nan"), (.1,)), (61, (.1,)),
                                             (.1, (.3,)), (10, (0,))])
def test_invalid_adaptive_ranges_fail_before_acquisition(maximum, waits):
    with pytest.raises(off.OffStateError):
        run.OffStateSettings(waits_s=waits, adaptive=True, adaptive_max_wait_s=maximum).validate()


def test_all_fifty_channels_continue_after_rejected_fits_and_export_one_comparison_each(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import copy
    from captest.settings import Settings
    cs = conditions("linear")
    comparison = compare.compare(cs, MODEL)
    group_map = sensor_groups.resolve("TestBoard_7953")
    refs = group_map.all_refs()
    calls = []
    def acquire(client, ref, model, cfg, **kwargs):
        calls.append(ref)
        return off.OffStateRecord(ref, conditions=cs, plan=[{"order": c.order} for c in cs],
            fit=off.OffStateFit(off.QUAL_REJECTED, "diagnostic run", comparison=copy.deepcopy(comparison)),
            acquisition_status=off.ACQ_ACQUIRED)
    monkeypatch.setattr(run, "characterize", acquire)
    from captest.settings import Settings
    session = SimpleNamespace(settings=Settings(array_labels={"1": "TEST-1", "2": "TEST-2"}), client=SimpleNamespace(status=lambda: SimpleNamespace(version="1.6.0")),
        driver=SimpleNamespace(display=lambda ref: "%d:%d" % ref, single=lambda ref: ref),
        should_stop=lambda: False, _mark_connected=lambda ref: None, park=lambda: None,
        on_log=lambda text: None, on_warning=lambda text: None, on_progress=lambda p: None,
        off_state_records={}, off_state_evidence={})
    result = run.run_channels(session, refs, {ref: MODEL for ref in refs},
                               run.OffStateSettings.from_settings(Settings(array_labels={"1": "TEST-1", "2": "TEST-2"})), tmp_path, group_map)
    assert len(calls) == len(result.records) == 50 and result.state == "completed"
    assert all(record.model() is None for record in result.records.values())
    with open(result.comparison_file, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 50 and all(row["best_model"] == "linear" for row in rows)
