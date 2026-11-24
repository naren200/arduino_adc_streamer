"""v2_test timing: guard arithmetic, SPI-divider rounding, the timing matrix, and measured T_l/T_m
from simulated capv2 records (independent lags, pipeline-aware lag placement, edge offsets,
counter wrap, startup tag alignment)."""

import numpy as np
import pytest

from captest import protocol, v2_protocol as vp, v2_test as vt
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.sim import SimConfig, SimulatedDevice
from captest.simbase import SimLink


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))


def rig(**config):
    config.setdefault("frame_jitter_ns", 0.0)
    device = SimulatedDevice(SimConfig(**config), clock=VirtualClock())
    return CapTestClient(SimLink(device)), device


def record_for(client, cond: vt.Condition, frames=400, park=32, fcd=25):
    assert client.set_spi_clock(cond.command_spi_hz)
    record, chunks, info = client.v2_record(2, 5, park, frames, cond.lag_m_ns, cond.lag_l_ns, fcd)
    return record


def analysed(client, cond, setup=None, **kw):
    setup = setup or vt.V2TestSetup()
    record = record_for(client, cond, **kw)
    return record, vt.analyze_record(record, 2.5, setup, cond)


# ------------------------------------------------------------------ guard and SPI rounding

@pytest.mark.parametrize("hz,fcd,guard", [(20_000_000, 25, 200), (10_000_000, 25, 50), (5_000_000, 25, 0),
                                          (20_000_000, 200, 375), (16_000_000, 25, 156)])
def test_mandatory_guard_matches_firmware_arithmetic(hz, fcd, guard):
    assert vp.mandatory_guard_ns(hz, fcd) == guard
    clocks = 16_000_000_000 // hz
    period = clocks + guard
    assert period >= 1000 and period >= fcd + 13 * (1_000_000_000 // hz) + 325


def test_spi_divider_rounding_and_actual_clock_in_conditions():
    cond = vt.Condition(7_000_000, 0.0, 0.0)
    assert protocol.spi_divider(7_000_000) == 35
    assert cond.actual_spi_hz == pytest.approx(240e6 / 35)
    assert cond.command_spi_hz == 6_857_143
    # 7 MHz and 6.9 MHz select the same divider: one deduplicated cell.
    cells = vt.build_matrix([vt.Condition(7_000_000, 2, 0), vt.Condition(6_900_000, 2, 0)])
    assert len(cells) == 1


def test_legacy_gap_translation():
    assert vp.legacy_gap_to_lag_ns(200, 20_000_000) == 0
    assert vp.legacy_gap_to_lag_ns(2_200, 20_000_000) == 2_000
    assert vp.legacy_gap_to_lag_ns(100, 20_000_000) == 0


# --------------------------------------------------------------------------------- matrix

def test_presets_keep_lags_independent_and_dedupe():
    prod = vt.preset_conditions("production", [20_000_000], [0, 2, 10, 50])
    assert [(c.lag_m_us, c.lag_l_us) for c in prod] == [(0, 0), (2, 0), (10, 0), (50, 0)]
    disc = vt.preset_conditions("disconnected", [20_000_000], [0, 2, 10, 50], fixed_lag_m_us=2.0)
    assert [(c.lag_m_us, c.lag_l_us) for c in disc] == [(2, 0), (2, 2), (2, 10), (2, 50)]
    sym = vt.preset_conditions("symmetric", [20_000_000], [0, 2])
    assert [(c.lag_m_us, c.lag_l_us) for c in sym] == [(0, 0), (2, 2)]
    merged = vt.build_matrix(prod + disc + sym)
    keys = [c.key for c in merged]
    assert len(keys) == len(set(keys))
    assert len(merged) == 4 + 3                # (2,0) is shared; symmetric (0,0) and (2,2) already exist
    shared = next(c for c in merged if c.lag_m_us == 2 and c.lag_l_us == 0)
    assert shared.scenario == "production+disconnected"
    assert next(c for c in merged if c.lag_m_us == 2 and c.lag_l_us == 2).scenario == "disconnected+symmetric"
    assert len(vt.preset_conditions("production")) == 12          # 3 rates x 4 lags, not a Cartesian product


def test_validation_rejects_unsupported_cells():
    setup = vt.V2TestSetup()
    assert vt.validate_condition(vt.Condition(25_000_000, 0, 0), setup)
    assert vt.validate_condition(vt.Condition(20_000_000, -1, 0), setup)
    assert vt.validate_condition(vt.Condition(20_000_000, 0, 2e6), setup)
    assert not vt.validate_condition(vt.Condition(20_000_000, 0, 0), setup)      # zero lag valid via the guard
    preview = vt.timing_preview(vt.Condition(20_000_000, 10, 0), setup)
    assert preview.guard_ns == 200 and preview.t_m_s > 0
    assert preview.t_l_s == pytest.approx(preview.t_cs_l_s + preview.delta_mux_s)


# ------------------------------------------------------------ measured timing (simulator)

def test_startup_tag_alignment_and_pipeline_frames():
    client, _ = rig()
    record = record_for(client, vt.Condition(20_000_000, 0, 0))
    tags = record.tags
    assert np.all(tags[:32] == 15)                       # pre-switch group
    assert tags[32] == 15 and tags[33] == 15             # the two pipeline frames are Vmid results
    assert tags[34] == 5 and tags[35] == 15 and tags[36] == 5
    assert np.array_equal(tags, record.expected_tags()) and record.tag_errors == 0


def test_increasing_only_lag_m_changes_only_t_m_and_only_lag_l_changes_only_t_l():
    client, _ = rig()
    _, base = analysed(client, vt.Condition(20_000_000, 0, 0))
    _, m = analysed(client, vt.Condition(20_000_000, 10, 0))
    _, e = analysed(client, vt.Condition(20_000_000, 0, 10))
    med = lambda x: float(np.median(x))
    assert med(m.t_m) - med(base.t_m) == pytest.approx(10e-6, abs=20e-9)
    assert med(m.t_l) == pytest.approx(med(base.t_l), abs=20e-9)
    assert med(e.t_l) - med(base.t_l) == pytest.approx(10e-6, abs=20e-9)
    assert med(e.t_m) == pytest.approx(med(base.t_m), abs=20e-9)
    # Production style: a long connection keeps the short Vmid interval.
    _, prod = analysed(client, vt.Condition(20_000_000, 50, 0))
    assert med(prod.t_cs_l) < 2e-6 and med(prod.t_cs_m) > 50e-6


@pytest.mark.parametrize("lag_m,lag_l", [(0, 0), (5, 5), (2, 20), (20, 2)])
def test_edge_offsets_for_zero_symmetric_asymmetric(lag_m, lag_l):
    client, _ = rig()
    cond = vt.Condition(10_000_000, lag_m, lag_l)
    _, a = analysed(client, cond)
    # No capv2timing reply and no info line here: the divider formula (PCSSCK = (d - 2) / 2) with the
    # assumed software launch; at 10 MHz d = 24, so the PCS-to-SCK delay is 12 / 240 MHz = 50 ns.
    delta = 20e-9 + 12 / 240e6 + 1.5 / cond.actual_spi_hz
    assert a.switch.method == "lpspi_divider_formula+assumed_software_launch"
    assert a.delta_mux_s == pytest.approx(delta)
    np.testing.assert_allclose(a.t_l, a.t_cs_l + delta)
    np.testing.assert_allclose(a.t_m, a.t_cs_m - delta)
    np.testing.assert_allclose(a.t_l + a.t_m, a.t_cs_l + a.t_cs_m)
    assert float(np.median(a.t_cs_m) - np.median(a.t_cs_l)) == pytest.approx((lag_m - lag_l) * 1e-6, abs=20e-9)


def test_non_50_percent_duty_cycle_moves_only_the_switch_edge():
    client, _ = rig()
    cond = vt.Condition(5_000_000, 0, 0)
    record = record_for(client, cond)
    half = vt.analyze_record(record, 2.5, vt.V2TestSetup(sclk_high_fraction=0.5), cond)
    skew = vt.analyze_record(record, 2.5, vt.V2TestSetup(sclk_high_fraction=0.4), cond)
    assert half.delta_mux_s - skew.delta_mux_s == pytest.approx(0.1 / cond.actual_spi_hz)
    np.testing.assert_allclose(half.t_cs_l, skew.t_cs_l)


def test_pipeline_aware_lag_placement_in_header_statistics():
    client, _ = rig()
    record = record_for(client, vt.Condition(20_000_000, 30, 3))
    to_us = 1e6 / record.cpu_hz
    assert record.m_min_cycles * to_us > 30 and record.l_max_cycles * to_us < 30
    assert record.l_min_cycles * to_us > 3


def test_counter_wrap_is_unwrapped():
    client, device = rig(v2_timestamp_start=(1 << 32) - 5000)
    record = record_for(client, vt.Condition(20_000_000, 0, 0))
    assert record.timestamps[0] > record.timestamps[-1]          # the 32-bit counter wrapped
    times = record.times_s()
    assert np.all(np.diff(times) > 0)
    a = vt.analyze_record(record, 2.5, vt.V2TestSetup())
    assert np.all(a.timing_ok)


def test_long_waits_and_block_pauses_are_reported():
    client, _ = rig()
    record = record_for(client, vt.Condition(20_000_000, 0, 150), frames=200)
    assert record.flags & vp.FLAG_LONG_WAITS and record.long_wait_frames == 100
    client, _ = rig()
    record = record_for(client, vt.Condition(20_000_000, 0, 0), frames=8000)
    assert record.flags & vp.FLAG_BLOCK_PAUSES and record.max_pause_cycles > 0
    a = vt.analyze_record(record, 2.5, vt.V2TestSetup())
    assert vt.GAP not in a.flags and np.all(a.timing_ok)         # a block pause is measured time, not a gap


def test_missing_frame_breaks_linkage_after_it():
    client, _ = rig()
    record = record_for(client, vt.Condition(20_000_000, 2, 0))
    cut = 32 + 100
    record.words = np.delete(record.words, cut)
    record.timestamps = np.delete(record.timestamps, cut)
    a = vt.analyze_record(record, 2.5, vt.V2TestSetup())
    assert vt.TAG_ERRORS in a.flags and vt.INCOMPLETE in a.flags
    first_bad = np.searchsorted(a.sensor_index, cut)
    assert not np.any(a.link_ok[first_bad:])


def test_unrecorded_settle_gap_breaks_the_chain():
    client, _ = rig()
    record = record_for(client, vt.Condition(20_000_000, 2, 0), frames=2000)
    keep = np.r_[0:32 + 300, 32 + 1300:len(record.words)]       # drop 1000 frames: startup spliced to the tail
    record.words = record.words[keep]
    record.timestamps = record.timestamps[keep]
    a = vt.analyze_record(record, 2.5, vt.V2TestSetup())
    assert vt.GAP in a.flags
    gap = [i for i, reason in enumerate(a.link_reason) if reason == "gap"]
    assert len(gap) == 1 and not a.timing_ok[gap[0]] and not a.fit_mask[gap[0]]
