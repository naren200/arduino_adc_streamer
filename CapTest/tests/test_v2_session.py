"""v2_test acquisition: the CV record codec and its integrity checks, the capability gate,
capv2 limits, settling/startup-span retries, cancellation during a long Vmid wait, and the
channel-major session runner (no route interleaving, parking and SPI restore after errors)."""

import struct

import numpy as np
import pytest

from captest import protocol, v2_protocol as vp, v2_test as vt
from captest.client import CapTestClient, V2Cancelled
from captest.link import VirtualClock
from captest.sim import SimConfig, SimulatedDevice
from captest.simbase import SimLink


@pytest.fixture(autouse=True)
def isolated_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPTEST_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("CAPTEST_SETTINGS_DIR", str(tmp_path / "settings"))


def rig(**config):
    clock = VirtualClock()
    device = SimulatedDevice(SimConfig(**config), clock=clock)
    return CapTestClient(SimLink(device)), device, clock


def small_setup(**kw):
    kw.setdefault("routes", [(2, 5)])
    kw.setdefault("conditions", [vt.Condition(20_000_000, 0, 0, "production"),
                                 vt.Condition(20_000_000, 10, 0, "production")])
    kw.setdefault("repeats", 1)
    kw.setdefault("pilot", False)
    kw.setdefault("rest_s", 0.5)
    return vt.V2TestSetup(**kw)


def bias(device):
    return lambda adc, ch: (device.r_actual["%d:%d" % (adc, ch)], "simulated R_bias")


# ------------------------------------------------------------------------------- codec

def make_record(n=700, park=20):
    rng = np.random.default_rng(0)
    words = rng.integers(0, 1 << 16, n).astype(np.uint16)
    stamps = np.cumsum(rng.integers(800, 900, n)).astype(np.uint32)
    return vp.V2Record(0x1234ABCD, 2, 5, vp.FLAG_LONG_WAITS, 600_000_000, 20_000_000, 25, 200, 2000, 0,
                       0xBEEF, park, n - park, words, stamps, tag_errors=3, l_min_cycles=1, l_max_cycles=2,
                       m_min_cycles=3, m_max_cycles=4, max_pause_cycles=5, long_wait_frames=6)


def test_record_round_trip_and_chunk_sizes():
    record = make_record()
    chunks = vp.encode_record(record)
    assert len(chunks) == 1 + 3 and all(len(c) <= vp.MAX_CHUNK_BYTES for c in chunks)
    assert len(chunks[0]) == vp.CHUNK_HEADER_BYTES + vp.RUN_HEADER_PAYLOAD_BYTES + 2
    back = vp.decode_record(chunks)
    assert np.array_equal(back.words, record.words) and np.array_equal(back.timestamps, record.timestamps)
    for name in ("run_id", "adc", "channel", "flags", "cpu_hz", "spi_clock_hz", "guard_ns", "lag_m_ns", "lag_l_ns",
                 "boot_id", "park_frames", "pattern_frames", "tag_errors", "l_min_cycles", "m_max_cycles",
                 "max_pause_cycles", "long_wait_frames"):
        assert getattr(back, name) == getattr(record, name), name
    assert back.flag_names() == ["LONG_WAITS"]


def test_record_integrity_errors():
    chunks = vp.encode_record(make_record())
    bad = bytearray(chunks[2])
    bad[40] ^= 0xFF
    with pytest.raises(protocol.CrcError):
        vp.decode_record([chunks[0], chunks[1], bytes(bad), chunks[3]])
    with pytest.raises(protocol.TruncatedPacketError):
        vp.decode_record(chunks[:-1])                                      # a missing chunk
    with pytest.raises(protocol.FormatError):
        vp.decode_record([chunks[0], chunks[2], chunks[1], chunks[3]])     # sequence break
    other = vp.encode_record(make_record())
    foreign = bytearray(chunks[1])
    struct.pack_into("<I", foreign, 8, 0x55555555)
    body = bytes(foreign[:-2])
    foreign = body + struct.pack("<H", protocol.crc16_ccitt_false(body))
    with pytest.raises(protocol.FormatError, match="another run"):
        vp.decode_record([chunks[0], foreign] + other[2:])
    with pytest.raises(protocol.FormatError):
        vp.chunk_length_from_header(b"CB" + bytes(14))                   # a legacy burst is not a CV chunk


def test_legacy_burst_packet_is_unchanged():
    assert protocol.HEADER_BYTES == 56 and protocol.FLAG_SCOPE == 1 << 7 and protocol.MAX_SAMPLES == 2048


def test_info_and_caps_lines():
    client, device, _ = rig()
    caps = client.v2_caps()
    assert caps["lags"] == "independent" and int(caps["layout"]) == vp.LAYOUT
    assert client.status().extra.get("v2_layout") == "1"
    record, chunks, info = client.v2_record(2, 5, 16, 64, 1000, 0, 25)
    values = vp.parse_v2_info(info)
    assert values["lag_m_ns"] == 1000 and values["lag_l_ns"] == 0 and values["guard_ns"] == 200
    assert values["frames"] == record.n_frames == 80 and values["chunks"] == len(chunks) - 1


# ------------------------------------------------------------------- capability and limits

def test_capability_gate_on_older_firmware():
    client, device, clock = rig(firmware_version="1.10.0")
    assert client.v2_caps() is None
    with pytest.raises(vt.V2TestError, match="two-lag"):
        vt.require_capability(client)
    session = vt.V2Session("TestBoard_7953", 2.5, small_setup(), array_labels={"1": "TEST-1", "2": "TEST-2"})
    with pytest.raises(vt.V2TestError, match="capv2"):
        vt.run_session(client, session, clock=clock, bias_lookup=bias(device), store=False)
    assert not any(c.startswith("capv2 ") for c in device.commands)      # never replaced by a common gap


@pytest.mark.parametrize("args", ["2 15 32 100 0 0", "1 12 32 100 0 0", "2 5 8 100 0 0", "2 5 32 101 0 0",
                                  "2 5 32 100 1000000001 0", "2 5 1024 32000 0 0", "2 5 32 100 0 0 2000"])
def test_capv2_rejects_invalid_requests(args):
    client, device, _ = rig()
    ok, comments = client.command("capv2 %s*" % args)
    assert not ok


# ---------------------------------------------------------------------- acquisition

def test_not_settled_doubles_the_record():
    client, device, clock = rig()
    setup = small_setup(rest_s=0.5)
    acq = vt.Acquirer(client, setup, clock=clock, vref=2.5)
    cond = vt.Condition(20_000_000, 0, 0)
    final, attempts = acq.acquire((2, 5), cond, 100, purpose="fit", repeat=0, r_m=4.7e5, r_m_source="t")
    assert len(attempts) >= 2 and attempts[0].record.pattern_frames == 100
    assert attempts[1].record.pattern_frames == 200 and attempts[0].superseded and not final.superseded
    assert vt.NOT_SETTLED in attempts[0].flags or vt.TOO_SHORT in attempts[0].flags
    assert final.analysis.settling.status == "SETTLED"


def test_small_startup_span_retries_with_longer_rest():
    client, device, clock = rig(leak_tau_s=1000.0, v_s_overrides={"2:5": 1.25}, v2_injection_v=0.0)
    setup = small_setup(rest_s=0.2, max_rest_retries=2)
    acq = vt.Acquirer(client, setup, clock=clock, vref=2.5)
    final, attempts = acq.acquire((2, 5), vt.Condition(20_000_000, 0, 0), 2000, purpose="fit", repeat=0,
                                  r_m=4.7e5, r_m_source="t")
    assert [round(t.rest_s, 3) for t in attempts] == [0.2, 0.4, 0.8]
    assert vt.SMALL_STARTUP_SPAN in final.flags and not final.usable_for_fit()
    assert final.exclusion_reason() == vt.SMALL_STARTUP_SPAN


def test_rest_and_history_are_recorded():
    client, device, clock = rig()
    acq = vt.Acquirer(client, small_setup(rest_s=1.5), clock=clock, vref=2.5)
    first = acq.acquire_once((2, 5), vt.Condition(20_000_000, 0, 0), 600, purpose="fit", repeat=0, attempt=1,
                             rest_s=1.5, r_m=4.7e5, r_m_source="t")
    second = acq.acquire_once((2, 6), vt.Condition(20_000_000, 0, 0), 600, purpose="fit", repeat=0, attempt=1,
                              rest_s=1.5, r_m=4.7e5, r_m_source="t")
    assert first.history["rest_waited_s"] == pytest.approx(1.5)
    assert second.history["previous_route"] == "2:5"


def test_cancellation_during_a_long_vmid_wait_parks_and_raises():
    client, device, clock = rig(v2_block_until_cancel=True)
    stop = {"now": False}
    calls = {"n": 0}

    def should_cancel():
        calls["n"] += 1
        if calls["n"] > 3:
            stop["now"] = True
        return stop["now"]

    with pytest.raises(V2Cancelled):
        client.v2_record(2, 5, 32, 200, 0, 500_000_000, 25, expected_s=60, should_cancel=should_cancel)
    assert device.parked and not device.v2.busy()
    assert "capabort" in device.commands
    assert client.status().firmware                       # the line is clean afterwards


# ---------------------------------------------------------------------------- runner

def test_channel_major_order_and_restore():
    client, device, clock = rig()
    setup = small_setup(routes=[(2, 5), (1, 3)], repeats=2)
    session = vt.V2Session("TestBoard_7953", 2.5, setup, array_labels={"1": "TEST-1", "2": "TEST-2"})
    order = []
    vt.run_session(client, session, clock=clock, bias_lookup=bias(device), restore_spi_hz=10_000_000,
                   store=False, on_transient=lambda t: order.append(t.route))
    routes = [tuple(int(x) for x in c.split()[1:3]) for c in device.commands if c.startswith("capv2 ")]
    first_other = routes.index((1, 3))
    assert all(r == (2, 5) for r in routes[:first_other]) and all(r == (1, 3) for r in routes[first_other:])
    assert order == routes
    assert set(session.fits) == {(2, 5), (1, 3)}
    assert device.commands[-2:] == ["capabort", "spiclock 10000000"]
    for t in session.transients:
        a = t.analysis
        assert np.all(a.tags[a.sensor_index] == t.route[1])
        assert np.all(a.tags[a.vmid_index] == 15)          # exactly one Vmid frame between sensor samples


def test_run_restores_after_an_error():
    client, device, clock = rig()
    setup = small_setup()
    session = vt.V2Session("TestBoard_7953", 2.5, setup, array_labels={"1": "TEST-1", "2": "TEST-2"})
    device.fail_next_burst = True
    with pytest.raises(protocol.ProtocolError):
        vt.run_session(client, session, clock=clock, bias_lookup=bias(device), restore_spi_hz=12_000_000,
                       store=False)
    assert device.commands[-2:] == ["capabort", "spiclock 12000000"] and device.parked


def test_stop_between_repeats_parks():
    client, device, clock = rig()
    setup = small_setup(repeats=3)
    session = vt.V2Session("TestBoard_7953", 2.5, setup, array_labels={"1": "TEST-1", "2": "TEST-2"})
    seen = []
    with pytest.raises(vt.V2TestError, match="stopped"):
        vt.run_session(client, session, clock=clock, bias_lookup=bias(device), store=False,
                       on_transient=seen.append, should_stop=lambda: len(seen) >= 1)
    assert device.commands[-1] == "capabort"


def test_invalid_matrix_is_rejected_before_starting():
    client, device, clock = rig()
    setup = small_setup(conditions=[vt.Condition(30_000_000, 0, 0)])
    with pytest.raises(vt.V2TestError, match="invalid timing matrix"):
        vt.run_session(client, vt.V2Session("TestBoard_7953", 2.5, setup, array_labels={"1": "TEST-1", "2": "TEST-2"}), clock=clock, bias_lookup=bias(device),
                       store=False)
    assert not device.commands


def test_pilot_is_kept_but_not_fitted():
    client, device, clock = rig()
    setup = small_setup(pilot=True)
    session = vt.V2Session("TestBoard_7953", 2.5, setup, array_labels={"1": "TEST-1", "2": "TEST-2"})
    vt.run_session(client, session, clock=clock, bias_lookup=bias(device), store=False)
    pilots = [t for t in session.transients if t.purpose == "pilot"]
    assert len(pilots) == 1 and not pilots[0].usable_for_fit() and pilots[0].exclusion_reason() == "pilot"
    revision = session.analyses[-1]
    assert revision["kind"] == "fit" and len(revision["records_used"]) == 2


def test_boot_banner_is_not_taken_for_the_status_line():
    """Right after flashing the boot banner '# firmware=...' arrives just before the capstatus reply;
    the version (and so the v2 capability check) must come from the capstatus line."""
    client, device, _ = rig()
    original = device._handle

    def with_banner(line):
        if line.split()[0] in ("capstatus", "status"):
            device._say("# TestBoard_7953")
            device._say("# firmware=TestBoard_7953_CapTest")
        original(line)

    device._handle = with_banner
    info = client.identify()
    version = device.config.firmware_version
    assert info.kind == "captest" and info.status.version == version and info.status.boot_id == device.boot_id
    assert client.status().version == version
