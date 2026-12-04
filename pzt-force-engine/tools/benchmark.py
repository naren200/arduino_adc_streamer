"""Offline capacity characterization, explicitly separate from live acceptance.

Run with the installed package: python pzt-force-engine/tools/benchmark.py
The 7953 workload is 17,000 complete 50-route sweeps/s (production replay
capacity target in TESTBOARD_7953_GUI_PERFORMANCE_REVIEW.md). Synthetic route
timing here exercises the electrical model, not production timing compatibility.
"""

import argparse
import json
import platform
import time
from pathlib import Path
import numpy as np
from pzt_force_engine import (
    EngineConfig,
    TimingPolicy,
    ObservationBatch,
    RouteIdentity,
    create_engine,
)
from pzt_force_engine.boards.testboard_7953.v1.sensor_params import parse_sensor_params


def sensor_params():
    groups = {}
    routes = []
    for array in (1, 2):
        for package in range(5):
            gid = f"A{array}_PZT{package + 1}"
            channels = []
            for i, p in enumerate("CLRTB"):
                wire = package * 5 + i
                adc, inp = (array - 1) * 2 + 1 + wire // 16, wire % 16
                routes.append(RouteIdentity("benchmark", array, gid, p, adc, inp))
                channels.append(
                    dict(
                        position=p, connector=array, array_label="BENCH-%s" % array,
                        adc=adc,
                        input=inp,
                        r_bias_ohm=470000.0,
                        c_total_f=100e-12,
                        v_d_v=1.25,
                        c0=0.1,
                        c1_per_v=0.02,
                        qv_v=0.002,
                        relative_polarity=1,
                        captest_status="complete",
                        validated_voltage_range_v=[0.1, 2.4],
                        drift_status="not_measured",
                    )
                )
            groups[gid] = dict(
                array=array, connector=array, array_label="BENCH-%s" % array,
                pzt=f"PZT{package + 1}",
                channels=channels,
                d33_eff_c_per_n=300e-12,
                force_ready=True,
                force_calibration_status="calibrated",
                capture_signature="synthetic-benchmark",
            )
    record = dict(
        format="captest-sensor-params-2",
        array_labels={"1": "BENCH-1", "2": "BENCH-2"},
        schema_version=3,
        groups=groups,
        adc_bits=12,
        voltage_span_v=2.5,
        board=dict(
            board_type="TestBoard_7953", origin="hardware", board_instance="benchmark"
        ),
        common_polarity=1,
        charge_conversion_model="capacitance_proxy_v1",
        gain_scope="signed_effective_package_gain",
        drift_scope="unloaded_check_only",
    )
    return parse_sensor_params(record), tuple(routes)


def state_bytes(engine):
    total = 0
    for package in engine._packages.values():
        for median in package.features._shear_median.values():
            total += median._lower.nbytes + median._upper.nbytes
        if hasattr(package.electrical, "centering"):
            for median in package.electrical.centering._medians.values():
                total += median._lower.nbytes + median._upper.nbytes
    return total


def benchmark(board, mode, duration, rate, batch_size):
    calibration, routes = sensor_params()
    config = EngineConfig(
        timing=TimingPolicy("continuous"), board_id=board, shear_reference=mode
    )
    engine = create_engine(
        config, calibration=calibration if board == "testboard_7953" else None
    )
    count = int(duration * rate)
    timings = []
    rng = np.random.default_rng(17)
    cold = None
    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    for start in range(0, count, batch_size):
        n = min(batch_size, count - start)
        values = 1.0 + rng.normal(0, 0.001, (n, 50))
        times = np.arange(start, start + n) / rate
        batch = ObservationBatch(
            values,
            times,
            routes,
            units="volts",
            connected_s=1e-6,
            off_s=10e-6,
            timing_source="verified_route_telemetry",
            acquisition_signature="synthetic-benchmark",
        )
        begin = time.perf_counter()
        result = engine.process(batch)
        elapsed = time.perf_counter() - begin
        if cold is None:
            cold = elapsed
        else:
            timings.append(elapsed)
        if result.quality_reasons:
            raise RuntimeError(result.quality_reasons)
        assert np.isfinite(result.normal_force_n).all()
        assert not result.normal_force_n.flags.writeable
    total = time.perf_counter() - wall_start
    steady_rows = count - min(count, batch_size)
    steady_seconds = sum(timings)
    return dict(
        board=board,
        shear_reference=mode,
        packages=10,
        routes=50,
        simulated_duration_s=duration,
        input_sweeps_per_s=rate,
        batch_rows=batch_size,
        cold_first_batch_s=cold,
        steady_sweeps_per_s=steady_rows / steady_seconds,
        steady_observations_per_s=50 * steady_rows / steady_seconds,
        throughput_margin=steady_rows / steady_seconds / rate,
        compute_mean_s=float(np.mean(timings)),
        compute_p95_s=float(np.percentile(timings, 95)),
        compute_p99_s=float(np.percentile(timings, 99)),
        represented_batch_s=batch_size / rate,
        wall_s=total,
        cpu_s=time.process_time() - cpu_start,
        median_allocated_bytes=state_bytes(engine),
        input_drops=0,
        input_drop_scope="offline supplied observations only",
        backlog=None,
        end_to_end_age_s=None,
        live_gui_tested=False,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--rate", type=int, default=17000)
    parser.add_argument("--batch", type=int, default=340)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = dict(
        kind="synthetic_offline_capacity_only",
        python=platform.python_version(),
        machine=platform.platform(),
        processor=platform.processor(),
        results=[],
    )
    for board in ("pcb17", "testboard_7953"):
        for mode in ("zero_reference", "center_reference"):
            report["results"].append(
                benchmark(board, mode, args.seconds, args.rate, args.batch)
            )
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
