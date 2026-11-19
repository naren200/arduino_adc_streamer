# PZT force engine implementation

Implementation status recorded on 2026-11-16. The shared numerical extraction
and consumer migrations are implemented. The full plan remains open for the
production TestBoard timing path and hardware acceptance.

## Implemented surfaces

The installable `pzt-force-engine` package contains versioned PCB1.7 and
TestBoard_7953 electrical implementations, frozen configuration, immutable
batch/result contracts, shared conditioning, decomposition, event accumulation,
Jerk profiles and force-layer cancellation. The source reference is pinned at
`d5c45abe4d2cd10ae46940e95607efc6bcce43ee`.

Pressure Map now decomposes electrical increments before component event
accumulation. The old channel-first package reset policy was removed.
Its historical tests were replaced with reference-stage, adapter and lifecycle
coverage. Spatial loading and unloading tests remain in the application suite.
The two center-reference examples and their sign/axis variants are covered.

Live processing receives raw observations before ghost removal and display
conditioning. The worker processes array batches, preserves ordered zero/config
commands through queue saturation, reports lost input, and rejects stale
generations. Time Series zero preserves force measurement state. The settings
UI has the Calculation, Algorithm and Visualization groups, a persistent shear
reference selector, and SensorParams load/reload with an accepted snapshot.
File changes disable live use until reload.

Analysis complete-package force traces use the typed engine API. Single-route
diagnostics retain their explicit shared helper. Its Jerk decomposition,
causal-median/window sum and optional HPF integration use package modules.
Capture exports include resolved configuration, calibration snapshots/hashes,
source-conditioning metadata and manual measurement-zero events.

CapTest forward math, frozen correction decoding, diagnostic accumulation and
replay now live in the package. Compatibility imports retain module identity.
The first unloaded fit/check windows are anchored to the requested capture
duration so delivery batches cannot shift the labelled windows. Old packets
without a wall-clock timestamp retain unavailable acquisition-time metadata.

TouchID remains on its separate branch. The package includes its compatible
pipeline adapter and source fixtures. Its application branch migration can be
performed when that consumer is integrated.

## TestBoard timing audit and remaining software work

`TestBoard_7953/src/ApiProtocol.cpp` encodes ADC codes, an average interval and
sweep start/end timestamps. `PztController::captureBlock()` measures the whole
scan around both ADC-bus stream executions. Manual and Auto-1 paths include
ADS7953 pipeline priming, tail conversions and Vmid parking. The footer has
insufficient evidence to reconstruct each route's connection and release times
for the calibrated predictor.

The engine accepts explicit verified route timing and rejects insufficient
production input. A production per-route telemetry capability, paired firmware
and host implementation, rollover/loss tests and recording support remain to
be implemented and validated. General asynchronous visit-to-package-step
assembly also remains for that integration. The current typed API accepts
complete package steps, while CapTest retains its time-ordered route replay
adapter.

The package supplies a shared-session subscription API with immutable result
reuse and an explicit gap after input goes unprocessed without subscribers.
Further acceptance work includes connecting future sub-app subscriptions,
complete per-observation lifecycle event recording,
hardware timing and known-load validation, held/release sequences on both
boards, long captures, and GUI end-to-end latency under maximum acquisition
load. These are open plan items.

## Validation evidence

| Verification | Outcome |
| --- | --- |
| Main application and engine suite through the standard pytest entry point | 1,364 passed, 5 skipped, 44 subtests |
| Final engine package suite | 91 passed |
| Full CapTest suite | 744 passed, 13 skipped |
| Static engine lint | Passed |
| Wheel build and isolated installation | Passed with NumPy and Numba alone |
| Offscreen settings review | Both board layouts rendered and the example file imported all 50 routes |

The two full suites passed 2,108 tests in total. The package checks
include exact pinned force and Jerk parity through both public interfaces,
random chunk and single-observation equivalence, both shear modes, compiled
policy parity, failed-batch recovery and shared subscription behavior.
The application checks cover queued lifecycle commands, source voltage/polarity,
ADC conversion order and unavailable TestBoard package readouts.

Verification used `python -m pytest` from the repository environment and
`python -m pytest CapTest/tests` for CapTest. Static checks used
`ruff check pzt-force-engine --select F`. The built wheel was installed into a
fresh temporary environment and matched the pinned force and Jerk fixtures
through the public API with NumPy 2.5.5.

The 2026-11-13 offline benchmark uses 50 routes, ten packages, 340-row batches
and 17,000 synthetic complete sweeps/s over five seconds. Both shear modes
achieved approximately 2.2x throughput margin. The largest recorded p99 compute
time was below the represented 20 ms batch interval. The benchmark includes
reference Jerk and force outputs and records first-batch timing separately.
See `pzt-force-engine-offline-benchmark-2026-11-13.json`.

The exact expanding medians allocated approximately 200 MiB for PCB force plus
Jerk and 100 MiB for TestBoard Jerk at the end of that workload. Session-duration
memory budgets and sustained live readiness require further measurement.
The PCB workload is an engineering stress case. The supported PCB acquisition
maximum still needs its own hardware characterization.
