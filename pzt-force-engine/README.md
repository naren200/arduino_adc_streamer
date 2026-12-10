# PZT force engine

This local Python package owns the shared PZT numerical calculations used by
adc_gui, Analysis and CapTest. Python 3.10 or newer is required. NumPy and Numba
are explicit dependencies. The retained HPF display profile uses the optional
SciPy dependency.

## Installation

From the repository root, run `uv sync --extra dev`. The uv source mapping
installs this package in editable mode. The pip path is
`python -m pip install -r requirements.txt`. A standalone consumer can install
`python -m pip install -e ./pzt-force-engine` or an engine wheel produced by
`uv build pzt-force-engine --wheel`.

Imports use `pzt_force_engine`. Its numerical modules load independently of Qt,
serial ports and the application working directory.

## Batch API

```python
import numpy as np
from pzt_force_engine import (
    ObservationBatch,
    RouteIdentity,
    TimingPolicy,
    create_engine,
)
from pzt_force_engine.profiles import pcb17_reference_v1

routes = tuple(
    RouteIdentity("board-1", 1, "PZT1", position, 1, index)
    for index, position in enumerate("CLRTB")
)
config = pcb17_reference_v1(TimingPolicy("manual", leak_dt_s=20e-6))
engine = create_engine(config, outputs=("force", "jerk", "centroid"))
engine.prepare()
batch = ObservationBatch(
    values=np.full((100, 5), 2048.0),
    timestamps_s=np.arange(100) / 1024,
    routes=routes,
    units="counts",
    sequence_start=0,
)
result = engine.process(batch)
engine.zero()
```

Values have shape `[observations, physical routes]`. The route list supplies
board instance, array, package, position, ADC and input. Each package step
contains one new contribution per position. Per-route timestamps, connected
time, off time and pre-sample time can be supplied as matching arrays.
The caller must assemble complete package steps and declare missing input with
validity or discontinuity flags. The current batch contract requires complete
five-position steps. General asynchronous event-to-step assembly remains part
of the production TestBoard timing integration.

Input arrays are copied into owned, read-only batch storage. Results and nested
provenance are immutable snapshots. Duplicate sequence ranges are rejected.
`zero()` clears the measurement reference while retaining electrical predecessor
history. `reset(reason)` breaks predecessor linkage. Reconfiguration validates
a replacement configuration and advances the generation.

The result distinguishes electrical `delta_force_n`, accumulated
`raw_channel_force_n`, `raw_package_force_n`, processed `normal_force_n`, and
the independently accumulated shear components. The normal residual and removed
components describe increments. Requested centroids use that normal increment
residual and the configured sensor spacing. Calibrated availability is recorded
in `valid` and `quality_reasons`. Unavailable calibrated arrays contain NaN.
`compute_force=False` produces absent force outputs.

The typed batch API returns every input row. The TouchID-compatible
`PiezoEnginePipeline` adapter applies the pinned common leading-warmup trim
after integrating the complete input sequence.

`create_shared_session` publishes the same immutable result object to each
subscriber. Removing one subscriber preserves the session used by the others.
Input received with zero subscribers establishes an explicit discontinuity on
resumption. A failed calculation clears partially advanced predictor state and
records the interruption before a retry.

## Numerical profiles and units

Physical units are V, F, ohm, s, C and N. Electrical dF is N per observation.
The voltage-domain Jerk proxy has explicit profile units.

| Profile | Calculation |
| --- | --- |
| `pcb17_reference_v1` | Causal despiking, expanding-median centering, electrical increments, shear decomposition, independent Normal/LR/TB event accumulation |
| `raw_calibration_v1` | Electrical increments and direct accumulation with explicit zero and gaps |
| `pcb_reference_feature_v1` | Trailing voltage mean minus the current expanding median, followed by shared decomposition, in V |
| `window_sum_v1` | Expanding-median baseline removal followed by a trailing voltage sum, in V samples |
| `integration.hpf_overlay.SignalIntegrator` | Retained configurable HPF/window display adapter, with its own explicit cutoff, rate and window parameters |

PCB reference defaults include 120 pC/N. Application settings adapters preserve
explicit saved values, including 600 pC/N and the older single-Cpzt setting.
Voltage-noise diagnostics and force-event thresholds use distinct units.

Both `zero_reference` and `center_reference` use shared decomposition.
The center-reference example `L=10, C=5, R=3` produces residual `8,5,1`,
Normal 14 and signed LR shear -2. Mixed-sign readings use the same selected
center rule. `L=-1, C=5, R=10` produces residual `4,5,5` and shear +5.

## Electrical backends

The registry resolves explicit board/backend pairs. PCB1.7 uses `pcb17/v1`
and its 4095 ADC denominator. TestBoard_7953 uses `testboard_7953/v1` and its
4096 denominator. Earlier Array board identifiers and TestBoard_ADC124 require
their own compatibility work before registration.

The TestBoard reader accepts compact SensorParams schemas 1, 2 and 3. It retains
an immutable canonical calibration snapshot, its hash, routing, signed package
gain, included correction and applied off-state model. Missing gain preserves
charge inspection and makes calibrated force unavailable. Versioned models
remain selected by their recorded backend version.

TestBoard calibrated batches require absolute sensor voltages, actual per-route
Tc and Toff, matching physical routing and capture signature, and the evidence
tag `verified_route_telemetry`. Production firmware currently supplies aggregate
frame timing. The live adapters therefore report calibrated force unavailable.
The CapTest diagnostic adapter continues to reconstruct its recorded route
visits through `integration.captest_replay` and the shared forward model.

To add a backend, implement `create_stage(config, calibration)` and a prepared
stage returning `ElectricalResult` arrays. Register its explicit identity and
version. Shared decomposition and accumulation operate on those results.

### Board settings

Each backend may contain Pressure Map presets in
`boards/<board_id>/<version>/settings/`. Use the same JSON format as the
Pressure Map **Save Settings** action. Presets other than `default.json` can be
loaded manually using **Load Settings**.

On first detection, the GUI starts with the built-in Pressure Map defaults and
applies that backend's `default.json` if present. Changes are saved separately
for each board/backend version and restored on subsequent connections. The
**Load Default** button restores the board's `default.json`, or the built-in
defaults when no file exists, and saves the restored settings for that board.
An invalid default is reported in the status log.

Board settings are stored under
`~/.adc_streamer/shear/boards/<board_id>/<version>/`. The old shared settings
file is not assigned to a board automatically; use **Load Settings** to import
it for the desired board. Defaults apply to the GUI, not when constructing the
engine's numerical API configuration. Include preset JSON files in distributions
when building the engine package.

## Verification and resource limits

Run `uv run --no-sync python -m pytest` for the main app and engine tests.
Run `uv run --no-sync python -m pytest CapTest/tests` separately for CapTest.
Pinned source fixtures come from TouchID commit
`d5c45abe4d2cd10ae46940e95607efc6bcce43ee` and can be regenerated with
`python pzt-force-engine/tools/pin_reference.py` from the repository root.

The exact expanding median retains history. Allocation grows with session
duration and channel count. The recorded five-second synthetic benchmark
characterizes short offline capacity. Production acceptance still requires
long-session memory, GUI latency, concurrent-consumer and on-device timing
measurements. See the implementation report in `docs/reports/` for the remaining
acceptance work.
