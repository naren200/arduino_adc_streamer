"""Telemetry filtering must preserve the full physical scan and its actual timing."""
from dataclasses import replace

import numpy as np
import pytest

from captest import capture as cap, protocol
from captest.client import CapTestClient
from captest.link import VirtualClock
from captest.settings import Settings, all_channels
from captest.sim import SimConfig, SimLink, SimulatedDevice

GROUP = tuple((4, ch) for ch in range(5, 10))  # A2_PZT3 in the full-board scan


def rig(version="1.7.0"):
    settings = Settings(array_labels={"1": "TEST-1", "2": "TEST-2"})
    device = SimulatedDevice(SimConfig(firmware_version=version, seed=7, noise_lsb=.3),
                             clock=VirtualClock(), r_bias_table=settings.bias)
    return CapTestClient(SimLink(device)), device


def acquire(tmp_path, filtered, version="1.7.0", fault=None):
    client, device = rig(version)
    if fault:
        setattr(device.scan.faults, fault[0], fault[1])
    cfg = cap.ScanConfig.for_routes(all_channels(), lag_us=500)
    path = tmp_path / ("filtered.cap" if filtered else "full.cap")
    session = cap.CaptureSession(client, cfg, GROUP, record_path=path, prefer_filtered=filtered)
    session.start(max_sweeps=180)
    for _ in range(100):
        session.poll()
        if not session.running:
            break
    result = session.stop()
    assert device.parked and not device.scan.streaming
    return result, device, path


def test_filtered_capture_replays_identical_samples_with_the_full_scan_timing(tmp_path):
    full, _, full_path = acquire(tmp_path, False)
    filtered, device, filtered_path = acquire(tmp_path, True)
    assert full.valid and filtered.valid, filtered.reasons()
    assert filtered.sweeps == full.sweeps == 180
    assert len(filtered.config.routes) == len(device.scan.cfg["routes"]) == 50
    assert filtered.config.wire_routes == GROUP
    assert filtered.config.signature() == full.config.signature()  # physical schedule, not telemetry
    assert filtered_path.stat().st_size < full_path.stat().st_size * .2
    for ref in GROUP:
        # Clock origin shifts to the first streamed route. Physical differences,
        # off time, connected time, tags and voltages must remain identical.
        for field in ("volts", "tc", "toff", "valid", "vmid_volts"):
            np.testing.assert_allclose(filtered.samples[ref][field], full.samples[ref][field], atol=1e-14)
        np.testing.assert_allclose(np.diff(filtered.samples[ref]["t"]), np.diff(full.samples[ref]["t"]), atol=1e-14)
        assert filtered.revisit_us[ref] == pytest.approx(full.revisit_us[ref])
    replay = cap.replay_file(filtered_path)
    assert replay.valid and replay.config == filtered.config and set(replay.samples) == set(GROUP)
    for ref in GROUP:
        for field in replay.samples[ref]:
            np.testing.assert_array_equal(replay.samples[ref][field], filtered.samples[ref][field])


def test_legacy_firmware_retains_full_stream_when_filter_is_preferred(tmp_path):
    result, device, path = acquire(tmp_path, True, version="1.6.0")
    assert result.valid and len(result.config.wire_routes) == 50
    assert not result.config.record_routes and not device.scan.cfg["emit"]
    assert "record_routes" not in result.config.to_json()
    assert cap.replay_file(path, GROUP).valid


@pytest.mark.parametrize("fault,kind", [("drop_chunk_seq", cap.GAP), ("corrupt_chunk_seq", cap.CRC),
                                         ("tag_error_at_sweep", cap.TAG)])
def test_filter_does_not_hide_transport_errors_or_an_unstreamed_route_tag_error(tmp_path, fault, kind):
    result, _, _ = acquire(tmp_path, True, fault=(fault, 1))
    assert not result.valid and any(p.kind == kind for p in result.problems), result.reasons()


def test_filter_configuration_is_an_ordered_subset_and_requires_capability(tmp_path):
    cfg = cap.ScanConfig.for_routes(all_channels(), lag_us=500)
    filtered = replace(cfg, record_routes=GROUP)
    commands = filtered.command_lines()
    assert [line for line in commands if " emit " in line] == ["capcfg emit %d*" % cfg.routes.index(r) for r in GROUP]
    assert commands[-1] == "capcfg commit*" and filtered.signature() == cfg.signature()
    with pytest.raises(cap.CaptureError):
        replace(cfg, record_routes=GROUP[::-1])
    with pytest.raises(cap.CaptureError):
        replace(cfg, record_routes=GROUP + GROUP[:1])
    client, _ = rig("1.6.0")
    session = cap.CaptureSession(client, filtered, GROUP)
    with pytest.raises(cap.CaptureUnavailable, match="1.7.0"):
        session.start()
    session.stop()


def test_firmware_command_simulator_rejects_duplicate_and_out_of_bounds_emit_indices():
    client, _ = rig()
    assert client.command("capcfg begin 200 25 500 1*")[0]
    assert client.command("capcfg route 4 5*")[0]
    assert not client.command("capcfg emit 1*")[0]
    assert client.command("capcfg emit 0*")[0]
    assert not client.command("capcfg emit 0*")[0]


def test_filter_commit_count_must_be_confirmed_before_starting_or_recording(tmp_path):
    client, device = rig()
    configure = client.capture_configure
    def missing_confirmation(config):
        result = configure(config)
        result.pop("record_routes")
        return result
    client.capture_configure = missing_confirmation
    path = tmp_path / "unconfirmed.cap"
    session = cap.CaptureSession(client, cap.ScanConfig.for_routes(all_channels(), lag_us=500),
                                 GROUP, prefer_filtered=True, record_path=path)
    with pytest.raises(cap.CaptureError, match="confirm"):
        session.start()
    assert not device.scan.streaming and not path.exists()
    session.stop()
