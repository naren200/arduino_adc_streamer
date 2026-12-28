"""tau_off characterization: capoff protocol and timing, acquisition, fit and qualification.

Independently generated data: the simulator's floating-sensor law (``leak_tau_s`` toward
``off_target_v``) is the truth; the fit only sees packets and the electrical read map.
"""

import math

import numpy as np
import pytest

from captest import client as client_mod
from captest import force_export as fx
from captest import force_model as fm
from captest import offstate as off
from captest import offstate_run as run
from captest import protocol, runner
from captest.link import Link, VirtualClock
from captest.settings import Settings
from captest.sim import SimConfig, SimLink, SimulatedDevice

REF = (2, 0)
WAITS = (0.0003, 0.001, 0.003, 0.01, 0.03, 0.1)


def make_channel(ref=REF, **config):
    """Simulated board, its electrical capalt fit (the read map) and a client."""
    clock = VirtualClock()
    settings = Settings(array_labels={"1": "TEST-1", "2": "TEST-2"})
    config.setdefault("noise_lsb", 1.0)
    config.setdefault("seed", 3)
    device = SimulatedDevice(SimConfig(**config), clock=clock, r_bias_table=settings.bias)
    session = runner.MeasurementSession(client_mod.CapTestClient(SimLink(device)), settings, clock,
                                        simulated=True)
    measured = session.measure_channel(ref, bursts=3).used[0]
    co = fx._burst_coefficients(measured)
    d = measured.alt_d_v
    d = d[np.isfinite(d)]
    model = fm.RouteModel(ref, measured.r_bias, measured.c_total, measured.v_d, co["c0"], co["c1"],
                          co["qv_v"], d_min=float(d[d > 0.006].min()), d_max=float(d.max()))
    return session, device, settings, model


def characterize(waits=WAITS, repeats=3, ref=REF, **config):
    session, device, settings, model = make_channel(ref, **config)
    st = run.OffStateSettings.from_settings(settings, waits_s=waits, repeats=repeats)
    record = run.characterize(session.client, ref, model, st)
    return record, device, model, st


def test_adaptive_acquisition_extends_a_slow_channel_and_preserves_complete_evidence():
    session, _, settings, model = make_channel(leak_tau_s=1.6, noise_lsb=.3)
    cfg = run.OffStateSettings.from_settings(settings,
        waits_s=run.DEFAULT_WAITS_S + run.LONG_WAITS_S, adaptive=True)
    record = run.characterize(session.client, REF, model, cfg)
    decisions = record.settings["adaptive_decisions"]
    assert record.acquisition_complete, record.acquisition_problem()
    assert decisions[0]["next_wait_s"] == .6
    assert max(record.settings["waits_s"]) > .6
    assert decisions[-1]["next_wait_s"] is None
    assert "40%" in decisions[-1]["reason"]
    assert record.fit.status == off.QUAL_QUALIFIED, record.fit.reason
    assert record.fit.tau_off_s == pytest.approx(1.6, rel=.03)
    assert len(record.conditions) == len(record.plan)
    assert [c.order for c in record.conditions] == list(range(len(record.plan)))
    assert len({c.wait_requested_s for c in record.conditions if c.is_control}) == 1
    restored = off.OffStateRecord.from_json(record.to_json())
    assert restored.acquisition_complete and restored.model() is not None
    assert restored.settings["adaptive_decisions"] == decisions


def test_adaptive_wait_bound_and_cancellation_never_create_partial_qualified_models():
    session, _, settings, model = make_channel(leak_tau_s=1000, noise_lsb=.3)
    cfg = run.OffStateSettings.from_settings(settings,
        waits_s=run.DEFAULT_WAITS_S + run.LONG_WAITS_S, adaptive=True, adaptive_max_wait_s=.7)
    record = run.characterize(session.client, REF, model, cfg)
    assert max(record.settings["waits_s"]) == .7
    assert "maximum wait" in record.settings["adaptive_decisions"][-1]["reason"]
    assert record.acquisition_complete

    session, _, settings, model = make_channel(leak_tau_s=1.6)
    stop = False
    def progress(done, total, text):
        nonlocal stop
        if "next wait" in text:
            stop = True
    record = run.characterize(session.client, REF, model, cfg,
        progress=progress, should_cancel=lambda: stop)
    assert record.acquisition_status == off.ACQ_CANCELLED
    assert not record.acquisition_complete and record.model() is None
    assert len(record.conditions) < len(record.plan)


def test_fixed_wait_mode_never_extends_a_slow_channel():
    record, *_ = characterize(waits=run.DEFAULT_WAITS_S + run.LONG_WAITS_S, leak_tau_s=1.6)
    assert max(c.wait_requested_s for c in record.conditions) == .3
    assert "adaptive_decisions" not in record.settings
    assert record.fit.status == off.QUAL_NOT_IDENTIFIED


def test_adaptive_batch_uses_independent_channel_ranges_and_monotonic_progress(tmp_path):
    import csv
    from captest import sensor_groups
    overrides = {"2:0": 1.6, "2:1": .2}
    session, _, settings, first = make_channel(leak_tau_s=1.6, off_leak_tau_overrides=overrides)
    _, _, _, second = make_channel(ref=(2, 1), leak_tau_s=1.6, off_leak_tau_overrides=overrides)
    progress = []
    session.on_progress = progress.append
    cfg = run.OffStateSettings.from_settings(settings,
        waits_s=run.DEFAULT_WAITS_S + run.LONG_WAITS_S, adaptive=True)
    output = run.run_channels(session, [REF, (2, 1)], {REF: first, (2, 1): second}, cfg,
                              tmp_path, sensor_groups.resolve("TestBoard_7953"))
    assert output.state == "completed"
    assert all(r.acquisition_complete for r in output.records.values())
    assert max(output.records[REF].settings["waits_s"]) > .3
    assert max(output.records[(2, 1)].settings["waits_s"]) == .3
    assert max(cfg.waits_s) == .3  # adapting one channel never changes the next channel's initial range
    values = [p.done / p.total for p in progress]
    assert values == sorted(values) and values[-1] == 1.0
    with open(output.comparison_file, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2 and float(rows[0]["maximum_measured_toff_s"]) > .3
    assert "40%" in rows[0]["adaptive_stop_reason"]


# ------------------------------------------------------------------------ protocol and timing
def test_capoff_command_text_and_layout_checks():
    text = protocol.format_offstate_command(2, 0, 40, 1000, 6, 200, 200, 1, 2, 25)
    assert text == "capoff 2 0 40 1000 6 200 200 1 2 25*"
    info = protocol.parse_offstate_info("# capoff prep=40 probe=6 sensor_run=1 vmid_run=2 wait_us=1000 "
                                        "gap_hi=2 gap_lo=7 probe_park=4")
    assert info["gap_cycles"] == (2 << 32) + 7
    with pytest.raises(protocol.FormatError):
        protocol.parse_offstate_info("# capoff prep=40")


def test_extra_preparation_has_additive_wire_format_and_measured_duration():
    assert protocol.format_offstate_command(2, 0, 40, 1000, 6, 200, 200, 1, 1,
                                           prep_hold_us=100000).endswith("1 1 25 100000*")
    session, _, settings, model = make_channel(firmware_version="1.6.0", leak_tau_s=0.01)
    st = run.OffStateSettings.from_settings(settings, prep_hold_us=100000)
    run.check_firmware(session.client, st.prep_hold_us)
    burst, packet, info = session.client.offstate_burst(
        *REF, st.resolve_prep_frames(model.r_bias, model.c_total * 1e12), 1000, st.probe_frames(),
        st.park_us, st.gap_ns, st.sensor_run, st.vmid_run, st.first_clock_delay_ns,
        prep_hold_us=st.prep_hold_us)
    c = off.condition_from_burst(burst, 2.5)
    assert c.usable and c.prep_hold_s == pytest.approx(0.1)
    assert 0.001 <= c.toff_s < 0.002   # preparation must not be counted as disconnected time
    assert "prep_hold_us=100000" in info
    assert protocol.offstate_burst_from(packet, info).prep_hold_cycles == burst.prep_hold_cycles
    assert len(c.prep_last_v) == 9


def test_extra_preparation_requires_new_firmware_and_respects_limits():
    session, _, settings, _ = make_channel(firmware_version="1.5.1")
    assert run.check_firmware(session.client) == "1.5.1"
    with pytest.raises(off.OffStateError, match="1.6.0"):
        run.check_firmware(session.client, 100000)
    for value in (-1, 10000001):
        with pytest.raises(off.OffStateError, match="preparation"):
            run.OffStateSettings.from_settings(settings, prep_hold_us=value).validate()


def test_preparation_time_is_included_in_the_client_reply_deadline(monkeypatch):
    session, _, settings, model = make_channel(firmware_version="1.6.0")
    base = session.client.link
    class DelayedLink:
        def __init__(self):
            self.delayed = False
        def write(self, data):
            base.write(data)
        def readline(self, timeout):
            if not self.delayed:
                self.delayed = True
                return None
            return base.readline(timeout)
        def read(self, size, timeout):
            return base.read(size, timeout)
    session.client.link = DelayedLink()
    ticks = iter((0.0, 6.0))
    monkeypatch.setattr(client_mod.time, "monotonic", lambda: next(ticks))
    st = run.OffStateSettings.from_settings(settings)
    burst, _, _ = session.client.offstate_burst(
        *REF, st.resolve_prep_frames(model.r_bias), 1000, st.probe_frames(), st.park_us,
        st.gap_ns, st.sensor_run, st.vmid_run, st.first_clock_delay_ns, prep_hold_us=10000000)
    assert off.condition_from_burst(burst, 2.5).prep_hold_s == 10.0


def test_stop_during_extra_preparation_uses_the_abort_path():
    link = StallLink()
    client = client_mod.CapTestClient(link)
    with pytest.raises(client_mod.OffStateCancelled):
        client.offstate_burst(2, 0, 40, 100, 6, 200, 200, 1, 1, 25,
                             prep_hold_us=1000000, should_cancel=lambda: link.polls >= 3)
    assert link.sent[0].endswith(b"25 1000000*") and link.sent[-1] == b"capabort*"
    assert link._queue == []


def test_release_and_reference_are_medians_and_unsettled_preparation_is_excluded():
    session, _, settings, model = make_channel()
    st = run.OffStateSettings.from_settings(settings)
    burst, _, _ = session.client.offstate_burst(
        *REF, st.resolve_prep_frames(model.r_bias), 1000, st.probe_frames(), st.park_us,
        st.gap_ns, st.sensor_run, st.vmid_run, st.first_clock_delay_ns)
    b = burst.burst
    # Nine identical final sensor samples with one bad newest reading. The median
    # and median-based settling check must resist that isolated spike.
    L = burst.cycle
    last = burst.prep_frames - L
    indices = [2 + last - j * L for j in range(9)]
    for i in indices:
        b.words[i] = (b.words[i] & 0xf000) | 2000
    b.words[indices[0]] = (b.words[indices[0]] & 0xf000) | 2020
    for i in range(len(b.vmid_words)):
        b.vmid_words[i] = (15 << 12) | 2048
    b.vmid_words[0] = (15 << 12) | 3500
    c = off.condition_from_burst(burst, 2.5)
    assert c.v_release_v == 2000 * 2.5 / 4096
    assert c.v_d == pytest.approx(1.25, abs=2.5 / 4096)
    assert off.PREP_NOT_SETTLED not in c.flags
    for i in indices[-3:]:
        b.words[i] = (b.words[i] & 0xf000) | 1900
    c = off.condition_from_burst(burst, 2.5)
    assert off.PREP_NOT_SETTLED in c.flags and not c.usable


def test_fit_uses_medians_per_wait_while_retaining_raw_repeat_scatter():
    model = fm.RouteModel(REF, 1e6, 70e-12, 1.25, .08, .02, .003)
    waits = np.repeat(np.geomspace(.0001, 1.0, 8), 3)
    vrel = np.full(len(waits), 1.22)
    tc = np.full(len(waits), 1.4e-6)
    # Independent generation of one known exponential passed through the circuit.
    stored = vrel * np.exp(-waits / .25)
    d = 1.25 - stored
    probe = 1.25 - math.exp(-1.4e-6 / 70e-6) * ((1 - .08 - .02 * d) * d + .003)
    truth = probe.copy()
    probe[::3] += .15  # one outlier in each three-repeat group
    a = off._Data(waits, waits.copy(), vrel, probe, tc, np.full(len(waits), 1.25),
                  np.repeat(np.arange(8), 3))
    median_data, weights = a.median_fit
    assert np.allclose(median_data.vprobe, truth[1::3])
    tau, *_ = off._best_tau(model, a, 2.5 / 4096)
    assert tau == pytest.approx(.25, rel=1e-5)
    assert len(a) == 24 and np.ptp(a.vprobe[:3]) > .1
    assert off._replicate_sigma_lsb(a, 2.5 / 4096) > 50  # noisy raw data is not hidden
    assert np.all(weights == 3)


def test_sim_rejects_bad_capoff_arguments():
    _, device, _, _ = make_channel()
    link = SimLink(device)
    c = client_mod.CapTestClient(link)
    for args in ("2 0 41 1000 6 200 200 1 2",          # prep not a whole number of cycles
                 "2 0 40 1000 5 200 200 1 2",          # probe not a whole number of cycles
                 "2 0 40 61000000 6 200 200 1 2",      # wait above the firmware limit
                 "2 15 40 1000 6 200 200 1 2",         # Vmid is not a sensor channel
                 "2 0 40 1000 6 200 200 0 2"):
        ok, _ = c.command("capoff " + args + "*")
        assert ok is False


def test_actual_off_time_is_measured_and_the_probe_timing_is_identical():
    session, device, settings, model = make_channel(leak_tau_s=0.01)
    st = run.OffStateSettings.from_settings(settings)
    prep = st.resolve_prep_frames(model.r_bias)
    tcs, toffs = [], []
    for wait_us in (0, 300, 3000, 30000):
        burst, packet, info = session.client.offstate_burst(
            *REF, prep, wait_us, st.probe_frames(), st.park_us, st.gap_ns, st.sensor_run, st.vmid_run,
            st.first_clock_delay_ns)
        cond = off.condition_from_burst(burst, 2.5, packet=packet, info_line=info)
        assert cond.usable and off.TIMING_INCONSISTENT not in cond.flags
        toffs.append(cond.toff_s)
        tcs.append(cond.tc_s)
        assert burst.burst.n_frames == prep + st.probe_frames() + 4    # nothing was read during the wait
    assert toffs[0] < 2e-4                                               # a zero wait is the minimum
    for requested, actual in zip((300e-6, 3e-3, 30e-3), toffs[1:]):
        assert actual == pytest.approx(requested, abs=1.5e-4)           # within a few frame periods
    assert max(tcs) - min(tcs) < 0.1 * min(tcs)                          # same fixed probe timing


def test_a_wait_longer_than_the_32_bit_counter_range_is_unwrapped():
    # 600 MHz: the 32-bit counter wraps every 7.16 s; a 30 s wait wraps it four times.
    session, device, settings, model = make_channel(leak_tau_s=1e6)
    st = run.OffStateSettings.from_settings(settings)
    burst, packet, info = session.client.offstate_burst(
        *REF, st.resolve_prep_frames(model.r_bias), 30_000_000, st.probe_frames(), st.park_us,
        st.gap_ns, st.sensor_run, st.vmid_run, st.first_clock_delay_ns)
    assert burst.gap_cycles > 4 * (1 << 32)
    cond = off.condition_from_burst(burst, 2.5)
    assert cond.toff_s == pytest.approx(30.0, abs=1e-3) and not cond.flags.count(off.TIMING_INCONSISTENT)
    # A host that only had the two 32-bit stamps could not tell: corrupt the 64-bit span.
    burst.gap_cycles -= 5
    assert off.TIMING_INCONSISTENT in off.condition_from_burst(burst, 2.5).flags


def test_incomplete_or_mismatched_packets_are_not_usable_conditions():
    session, device, settings, model = make_channel(leak_tau_s=0.01)
    st = run.OffStateSettings.from_settings(settings)
    burst, packet, info = session.client.offstate_burst(
        *REF, st.resolve_prep_frames(model.r_bias), 1000, st.probe_frames(), st.park_us, st.gap_ns,
        st.sensor_run, st.vmid_run, st.first_clock_delay_ns)
    burst.burst.words[burst.probe_offset + 3] ^= 0x7000           # a wrong channel tag in the probe
    cond = off.condition_from_burst(burst, 2.5)
    assert off.TAG_MISMATCH in cond.flags and not cond.usable
    burst.burst.flags |= protocol.FLAG_INCOMPLETE
    assert off.INCOMPLETE in off.condition_from_burst(burst, 2.5).flags


@pytest.mark.parametrize("wait_us", [100, 30_000_000])
def test_original_firmware_three_cycle_gap_error_uses_exact_timestamps(wait_us):
    session, _, settings, model = make_channel(leak_tau_s=1e6)
    st = run.OffStateSettings.from_settings(settings)
    burst, _, _ = session.client.offstate_burst(
        *REF, st.resolve_prep_frames(model.r_bias), wait_us, st.probe_frames(), st.park_us,
        st.gap_ns, st.sensor_run, st.vmid_run, st.first_clock_delay_ns)
    correct = off.condition_from_burst(burst, 2.5)
    burst.gap_cycles -= 3  # observed on every condition of the real A2_PZT7 run
    recovered = off.condition_from_burst(burst, 2.5)
    assert recovered.usable and off.TIMING_INCONSISTENT not in recovered.flags
    assert recovered.toff_s == correct.toff_s
    assert recovered.gap_adjustment_cycles == 3
    assert off.GAP_COUNTER_ADJUSTED in recovered.flags
    assert recovered.timing_source == "firmware_gap64_timestamp_adjusted"
    assert off.OffCondition.from_json(recovered.to_json()).gap_adjustment_cycles == 3
    burst.gap_cycles -= 2  # other corruption is still rejected
    assert off.TIMING_INCONSISTENT in off.condition_from_burst(burst, 2.5).flags


# ------------------------------------------------------------------------ the plan
def test_condition_order_is_randomised_interleaved_with_controls_and_reproducible():
    a = off.plan_waits(WAITS, 3, seed=11)
    b = off.plan_waits(WAITS, 3, seed=11)
    c = off.plan_waits(WAITS, 3, seed=12)
    assert a == b and [x["wait_s"] for x in a] != [x["wait_s"] for x in c]
    waits = [x["wait_s"] for x in a if not x["control"]]
    assert sorted(waits) == sorted([w for w in WAITS for _ in range(3)])
    assert waits != sorted(waits)                                    # not a monotonic sweep
    controls = [i for i, x in enumerate(a) if x["control"]]
    assert controls[0] == 0 and controls[-1] == len(a) - 1 and len(controls) >= 4
    assert all(x["wait_s"] == min(WAITS) for x in a if x["control"])
    assert [x["order"] for x in a] == list(range(len(a)))
    with pytest.raises(off.OffStateError):
        off.plan_waits([], 3, seed=1)


# ------------------------------------------------------------------------ recovery
@pytest.mark.parametrize("tau, waits", [(0.01, WAITS), (0.1, (0.003, 0.01, 0.03, 0.1, 0.3, 1.0)),
                                        (0.0015, (0.0001, 0.0003, 0.001, 0.003, 0.006, 0.01))])
def test_tau_off_is_recovered_without_knowing_coff(tau, waits):
    record, device, model, st = characterize(waits=waits, leak_tau_s=tau)
    fit = record.fit
    assert record.acquisition_status == off.ACQ_ACQUIRED
    assert fit.status == off.QUAL_QUALIFIED, fit.reason
    assert fit.tau_off_s == pytest.approx(device.off_tau(*REF), rel=0.03)
    assert fit.tau_ci95_s[0] < fit.tau_off_s < fit.tau_ci95_s[1]
    assert math.isfinite(fit.holdout_rms_lsb) and fit.holdout_rms_lsb < 3.0
    assert fit.target_v == 0.0 and fit.kind == off.KIND_ZERO_TARGET
    # Roff cannot be reported: there is no Coff, and neither field exists anywhere.
    assert "r_off" not in str(fit.to_json()).lower() and "roff" not in str(record.runtime()).lower()
    assert "not taken as a leakage destination" in fit.read_floor_note


def test_recovery_across_channels_with_different_capacitance():
    for ref, c_pzt in (((1, 0), 30.0), ((2, 7), 240.0)):
        record, device, *_ = characterize(ref=ref, leak_tau_s=0.01,
                                          c_pzt_overrides={"%d:%d" % ref: c_pzt})
        assert record.fit.status == off.QUAL_QUALIFIED, (ref, record.fit.reason)
        assert record.fit.tau_off_s == pytest.approx(0.01, rel=0.05)


def test_per_channel_time_constants_stay_separate():
    overrides = {"2:0": 0.004, "2:1": 0.02}
    waits = {(2, 0): (0.0001, 0.0003, 0.001, 0.002, 0.004, 0.008),
             (2, 1): (0.0003, 0.001, 0.003, 0.01, 0.03, 0.06)}
    taus = {}
    for ref in ((2, 0), (2, 1)):
        record, *_ = characterize(ref=ref, leak_tau_s=0.01, off_leak_tau_overrides=overrides,
                                  waits=waits[ref])
        assert record.fit.status == off.QUAL_QUALIFIED, record.fit.reason
        taus[ref] = record.fit.tau_off_s
    assert taus[(2, 0)] == pytest.approx(0.004, rel=0.05) and taus[(2, 1)] == pytest.approx(0.02, rel=0.05)


def test_held_out_waits_and_repeats_are_predicted():
    record, device, model, st = characterize(leak_tau_s=0.01)
    conditions = record.conditions
    train = [c for c in conditions if c.order % 2 == 0 or c.is_control]
    test = [c for c in conditions if c.order % 2 == 1 and not c.is_control]
    fit = off.fit_tau_off(train, model, 2.5)
    assert fit.status == off.QUAL_QUALIFIED
    pred = off.predict_probe(model, [c.v_release_v for c in test], [c.toff_s for c in test],
                             [c.tc_s for c in test], fit.tau_off_s, 0.0, [c.v_d for c in test])
    err = (np.array([c.v_probe_v for c in test]) - pred) / (2.5 / 4096)
    inside = np.array([model.v_d - c.v_release_v * math.exp(-c.toff_s / fit.tau_off_s) <= model.d_max
                       for c in test])
    assert np.sqrt(np.mean(err[inside] ** 2)) < 3.0


# ------------------------------------------------------------------------ honest failure
def test_no_measurable_discharge_gives_only_a_lower_bound():
    record, *_ = characterize(leak_tau_s=1000.0)
    fit = record.fit
    assert fit.status == off.QUAL_BOUNDED and fit.tau_off_s is None
    assert fit.tau_lower_bound_s is not None and 20.0 < fit.tau_lower_bound_s <= 1000.0
    model = fit.model()
    assert model.status == off.QUAL_BOUNDED and not model.corrects
    assert float(model.lam(np.array([0.5]))[0]) == 1.0           # a bound never corrects


def test_a_non_exponential_decay_is_rejected_not_fitted():
    record, *_ = characterize(leak_tau_s=0.01, off_stretch=0.5)
    assert record.fit.status == off.QUAL_REJECTED
    assert record.fit.tau_off_s is None and record.fit.model() is None


def test_a_nonzero_discharge_target_is_not_taken_for_a_zero_target_tau():
    record, *_ = characterize(leak_tau_s=0.01, off_target_v=0.4)
    assert record.fit.status == off.QUAL_REJECTED and off.ZERO_TARGET_REJECTED in record.fit.flags
    assert record.fit.tau_off_s is None


def test_waits_that_never_leave_the_flat_part_are_not_identified():
    record, *_ = characterize(leak_tau_s=1.0, waits=(0.0003, 0.001, 0.003, 0.01), repeats=3)
    assert record.fit.status in (off.QUAL_NOT_IDENTIFIED, off.QUAL_BOUNDED)
    assert record.fit.tau_off_s is None


def test_waits_that_all_exceed_the_decay_are_not_identified():
    record, *_ = characterize(leak_tau_s=0.0005, waits=(0.01, 0.03, 0.1, 0.3, 1.0))
    assert record.fit.status == off.QUAL_NOT_IDENTIFIED and record.fit.tau_off_s is None


def test_too_few_conditions_or_waits_are_not_identified():
    record, device, model, st = characterize(leak_tau_s=0.01)
    assert off.fit_tau_off(record.conditions[:5], model).status == off.QUAL_NOT_IDENTIFIED
    same = [c for c in record.conditions if c.wait_requested_s == WAITS[3]] * 4
    assert off.fit_tau_off(same, model).status == off.QUAL_NOT_IDENTIFIED


def test_an_unstable_reference_is_rejected():
    record, device, model, st = characterize(leak_tau_s=0.01)
    lsb = 2.5 / 4096
    for i, c in enumerate(record.conditions):
        if i % 3 == 0:
            c.v_d += 6 * lsb
    fit = off.fit_tau_off(record.conditions, model)
    assert fit.status == off.QUAL_REJECTED and off.VD_UNSTABLE in fit.flags and fit.tau_off_s is None


def test_a_drifting_run_is_rejected_by_the_controls():
    record, device, model, st = characterize(leak_tau_s=0.01)
    lsb = 2.5 / 4096
    n = max(c.order for c in record.conditions)
    for c in record.conditions:                    # the probe reading creeps up with time
        c.v_probe_v += 18 * lsb * c.order / n
    fit = off.fit_tau_off(record.conditions, model)
    assert fit.status == off.QUAL_REJECTED and off.CONTROL_DRIFT in fit.flags


def test_conditions_outside_the_electrical_range_are_excluded_and_reported():
    record, device, model, st = characterize(leak_tau_s=0.01)
    fit = record.fit
    assert off.OUT_OF_DOMAIN in fit.flags and fit.n_excluded > 0
    # With an electrical fit that only saw d <= 0.05 V nothing but the shortest waits remains.
    narrow = fm.RouteModel(REF, model.r_bias, model.c_total, model.v_d, model.c0, model.c1,
                           model.qv, d_min=model.d_min, d_max=0.05)
    assert off.fit_tau_off(record.conditions, narrow).status == off.QUAL_NOT_IDENTIFIED


def test_a_wrong_read_map_does_not_qualify():
    record, device, model, st = characterize(leak_tau_s=0.01)
    wrong = fm.RouteModel(REF, model.r_bias, model.c_total, model.v_d, model.c0 * 4, model.c1,
                          model.qv + 0.03, d_min=model.d_min, d_max=model.d_max)
    fit = off.fit_tau_off(record.conditions, wrong)
    assert fit.status != off.QUAL_QUALIFIED or abs(fit.tau_off_s - 0.01) > 0.0015


def test_joint_iteration_converges_and_reports_nonconvergence():
    record, device, model, st = characterize(leak_tau_s=0.01)
    calls = []

    def same(candidate):
        calls.append(candidate)
        return model

    fit, used = off.qualify(record.conditions, model, 2.5, refit=same)
    assert fit.status == off.QUAL_QUALIFIED and len(fit.iterations) >= 2 and calls

    shift = {"n": 0}

    def wandering(candidate):
        shift["n"] += 1
        return fm.RouteModel(REF, model.r_bias, model.c_total * (1 + 0.02 * shift["n"]), model.v_d,
                             model.c0, model.c1, model.qv, d_min=model.d_min, d_max=model.d_max)

    fit2, _ = off.qualify(record.conditions, model, 2.5, refit=wandering, max_iterations=2, tolerance=1e-9)
    assert fit2.status == off.QUAL_NOT_IDENTIFIED and off.NOT_CONVERGED in fit2.flags
    assert fit2.tau_off_s is None


# ------------------------------------------------------------------------ cancel / failures
class StallLink(Link):
    """A link that stays silent during the wait, then answers like the firmware does after
    a capabort: capoff #NOT_OK (no packet), then the abort's own #OK."""

    def __init__(self):
        self.sent = []
        self.polls = 0

    def write(self, data):
        self.sent.append(bytes(data))

    def readline(self, timeout):
        self.polls += 1
        if any(s.startswith(b"capabort") for s in self.sent):
            queue = getattr(self, "_queue", None)
            if queue is None:
                self._queue = queue = [b"#NOT_OK capoff", b"#OK capabort"]
            return queue.pop(0) if queue else None
        return None

    def read(self, size, timeout):
        return b""

    def reset_input(self):
        pass

    def close(self):
        pass


def test_cancelling_a_long_wait_aborts_and_keeps_the_evidence():
    link = StallLink()
    c = client_mod.CapTestClient(link)
    with pytest.raises(client_mod.OffStateCancelled):
        c.offstate_burst(2, 0, 40, 30_000_000, 6, 200, 200, 1, 1, 25,
                         should_cancel=lambda: link.polls >= 3, poll_s=0.01)
    assert any(s.startswith(b"capabort") for s in link.sent)
    assert link._queue == []                      # the abort's acknowledgement was drained


def test_a_cancelled_run_keeps_its_conditions_and_cannot_qualify():
    session, device, settings, model = make_channel(leak_tau_s=0.01)
    st = run.OffStateSettings.from_settings(settings, waits_s=WAITS, repeats=3)
    count = {"n": 0}

    def cancel():
        count["n"] += 1
        return count["n"] > 12

    record = run.run_channel(session.client, REF, model, st, should_cancel=cancel)
    assert record.acquisition_status == off.ACQ_CANCELLED
    assert 10 <= len(record.conditions) < len(record.plan)
    assert record.failures and "cancelled" in record.failures[-1]["reason"]
    run.qualify_record(record, model)
    assert record.fit.status != off.QUAL_QUALIFIED and record.model() is None
    assert all(c.raw_packet_b64 for c in record.conditions)     # raw evidence survives


@pytest.mark.parametrize("fault", ["failed", "cancelled", "missing_condition", "failed_condition"])
def test_an_incomplete_acquisition_never_supplies_a_model_even_from_an_older_file(fault):
    record, _, model, _ = characterize(leak_tau_s=0.01)
    assert record.model() is not None
    if fault in ("failed", "cancelled"):
        record.acquisition_status = fault
    elif fault == "missing_condition":
        record.conditions.pop()
    else:
        record.failures.append({"order": 1, "reason": "no reply to capoff"})
    # Reproduces the old acquired-failed / fit-qualified combination without
    # letting the fit's status bypass acquisition completeness.
    assert record.fit.status == off.QUAL_QUALIFIED
    assert record.qualification_status == off.QUAL_NOT_IDENTIFIED
    assert record.model() is None and record.runtime()["tau_off_s"] is None
    restored = off.OffStateRecord.from_json(record.to_json())
    assert restored.model() is None and restored.fit.status == off.QUAL_NOT_IDENTIFIED
    assert "conditions recorded" in restored.fit.reason
    run.qualify_record(record, model)
    assert record.fit.status == off.QUAL_NOT_IDENTIFIED and record.fit.tau_off_s is None


def test_timeout_stops_immediately_instead_of_retrying_against_delayed_replies():
    session, _, settings, model = make_channel(leak_tau_s=0.01)
    original = session.client.offstate_burst
    calls = []

    def timeout_after_eight(*args, **kw):
        calls.append(args)
        if len(calls) == 9:
            raise protocol.ProtocolError("no reply to capoff within 5.0 s")
        return original(*args, **kw)

    session.client.offstate_burst = timeout_after_eight
    record = run.characterize(session.client, REF, model, run.OffStateSettings.from_settings(settings))
    assert len(calls) == 9 and len(record.conditions) == 8
    assert record.acquisition_status == off.ACQ_FAILED
    assert len(record.failures) == 1 and "no reply" in record.fit.reason
    assert record.model() is None


def test_timeout_aborts_and_drains_the_outstanding_wait(monkeypatch):
    link = StallLink()
    ticks = iter(range(100))
    monkeypatch.setattr(client_mod.time, "monotonic", lambda: float(next(ticks)))
    client = client_mod.CapTestClient(link, burst_timeout=0.01)
    with pytest.raises(protocol.ProtocolError, match="no reply to capoff"):
        client.offstate_burst(2, 0, 40, 0, 6, 200, 200, 1, 1, 25)
    assert link.sent[-1] == b"capabort*"
    assert link._queue == []


def test_rejected_conditions_are_recorded_and_the_run_can_fail():
    session, device, settings, model = make_channel(leak_tau_s=0.01)
    st = run.OffStateSettings.from_settings(settings, waits_s=WAITS, repeats=1, max_failures=2)
    original = session.client.offstate_burst

    def broken(*args, **kw):
        raise protocol.NotOkError("rejected")

    session.client.offstate_burst = broken
    record = run.run_channel(session.client, REF, model, st)
    assert record.acquisition_status == off.ACQ_FAILED and len(record.failures) == 2
    assert not record.conditions
    run.qualify_record(record, model)
    assert record.fit.status == off.QUAL_NOT_IDENTIFIED


def test_old_firmware_is_told_to_update():
    clock = VirtualClock()
    device = SimulatedDevice(SimConfig(firmware_version="1.4.0"), clock=clock)
    c = client_mod.CapTestClient(SimLink(device))
    with pytest.raises(off.OffStateError, match="1.5.0"):
        run.check_firmware(c)
    ok, _ = c.command("capoff 2 0 40 1000 6 200 200 1 1*")
    assert ok is False


# ------------------------------------------------------------------------ record contract
def test_record_round_trip_keeps_raw_evidence_and_three_separate_statuses():
    record, device, model, st = characterize(leak_tau_s=0.01)
    data = record.to_json()
    again = off.OffStateRecord.from_json(data)
    assert again.fit.tau_off_s == record.fit.tau_off_s
    assert [c.toff_s for c in again.conditions] == [c.toff_s for c in record.conditions]
    assert again.conditions[0].raw_packet_b64 and again.seed == record.seed and again.plan == record.plan
    assert (again.acquisition_status, again.qualification_status, again.application_status) == (
        off.ACQ_ACQUIRED, off.QUAL_QUALIFIED, off.APPLY_NOT_APPLIED)
    # raw packets reproduce the conditions
    import base64
    packet = base64.b64decode(again.conditions[3].raw_packet_b64)
    burst = protocol.offstate_burst_from(packet, again.conditions[3].info_line)
    cond = off.condition_from_burst(burst, 2.5)
    assert cond.toff_s == pytest.approx(again.conditions[3].toff_s)
    assert again.read_map["c0"] == pytest.approx(model.c0)


def test_runtime_companion_has_only_runtime_data_and_nulls_when_not_qualified():
    record, *_ = characterize(leak_tau_s=0.01)
    runtime = record.runtime()
    assert runtime["tau_off_s"] == pytest.approx(0.01, rel=0.03) and runtime["application_status"] == "not_applied"
    assert "conditions" not in runtime and "raw_packet_b64" not in str(runtime)
    failed, *_ = characterize(leak_tau_s=0.01, off_stretch=0.5)
    rt = failed.runtime()
    assert rt["tau_off_s"] is None and rt["qualification_status"] == off.QUAL_REJECTED
    assert off.OffStateRecord((2, 0)).runtime()["qualification_status"] == off.QUAL_NOT_EVALUATED


def test_model_revision_changes_with_the_model_and_json_round_trips():
    a = off.OffStateModel(off.KIND_ZERO_TARGET, off.QUAL_QUALIFIED, 0.01)
    b = off.OffStateModel(off.KIND_ZERO_TARGET, off.QUAL_QUALIFIED, 0.011)
    assert a.revision != b.revision and a.revision == off.OffStateModel.from_json(a.to_json()).revision
    with pytest.raises(off.OffStateError):
        off.OffStateModel(off.KIND_ZERO_TARGET, off.QUAL_QUALIFIED, None)
    with pytest.raises(off.OffStateError):
        off.OffStateModel(off.KIND_ZERO_TARGET, "rejected", 0.01)
    np.testing.assert_allclose(a.lam([0.0, 0.01]), [1.0, math.exp(-1)])
    np.testing.assert_allclose(a.propagate([1.0], [0.01]), [math.exp(-1)])


def test_negligible_bound_budget():
    lsb = 2.5 / 4096
    ok = off.negligible_bound(1000.0, 20e-6, 1.25, lsb)
    assert ok["negligible"] and ok["per_transition_lsb"] < off.NEGLIGIBLE_PER_TRANSITION_LSB
    bad = off.negligible_bound(0.05, 2e-3, 1.25, lsb)
    assert not bad["negligible"] and "budgets" in bad["reason"]
    assert not off.negligible_bound(None, 1e-5, 1.25, lsb)["negligible"]
