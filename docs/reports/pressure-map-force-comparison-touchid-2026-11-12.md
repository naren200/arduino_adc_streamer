# Force calculation comparison: TouchID piezo engine and local Pressure Map

Date: 2026-11-12. Scope: PCB1.7_SPI / `Array_PZT_PZR1.7`.

## Sources and scope

- Remote branch `feature/touchid`, verified at commit
  `d5c45abe4d2cd10ae46940e95607efc6bcce43ee` against GitHub and the remote ref.
- Current local working tree on `main`, HEAD
  `f2afe15`. The inspected Pressure Map/force files have no uncommitted changes.
  Existing unrelated CapTest work was left untouched.
- This compares `core/piezo_engine` on that branch with the current local
  Pressure Map force display, including its supporting acquisition and GUI paths.
  It does not substitute the local Analysis calculation for the Pressure Map
  calculation. The branch engine is explicitly derived from its Analysis path.
- Both use the PCB1.7 MG24 RC/MUX force model here. The proposed TestBoard_7953
  CapTest SensorParams importer and nonlinear read predictor are outside this
  comparison and are not implemented by either of these PCB1.7 force paths.

## Main finding

The physical RC increment equation and the spatial shear/normal decomposition
have the same origins, but their composition is different:

```text
Local Pressure Map:
  five centered voltages
    -> five gated RC force accumulators
    -> shear/normal decomposition of accumulated channel forces
    -> current normal/shear values and force-map layers

TouchID ForceStage:
  five causally centered voltages
    -> five ungated RC force-increment series
    -> smooth outer increments and extract shear; form normal increment
    -> three independently gated accumulators: Normal, Shear LR, Shear TB
    -> three force traces
```

These are different numerical algorithms, not just different file layouts. The
opposite-sign/minimum shear rule is nonlinear, and thresholds/resets add more
nonlinear behavior, so decomposition and accumulation cannot generally be
exchanged without changing the result.

## 1. File structure and responsibilities

### Branch: `core/piezo_engine`

| Files | Responsibility |
| --- | --- |
| `pipeline.py` | Composes median filtering, derived proxy channels and force stage; aligns output lengths; manages global sample timeline and leading warmup trim |
| `force_stage.py` | Expanding-median voltage centering, RC increments, trailing means, shear/normal combination, and the three role integrators |
| `force_integrator.py` | Shared pure RC increment formula, vectorized increment calculation and stateful event/zero/decay integrator |
| `config.py`, `force_settings.py` | Frozen physical/algorithm/timing configuration, role-specific thresholds, defaults and serialization |
| `timing.py` | Resolves capture metadata/edge timing into a timing policy; supports Auto, Manual, Continuous and inferred timing |
| `median.py`, `baseline.py` | Causal median-N despiking; persistent expanding median and bounded sums |
| `streaming.py`, `batch.py` | Causal raw-count integration and voltage-domain shear/normal proxy features; scalar-equivalent vectorized decomposition |
| `shear_detector.py`, `normal_force_calculator.py`, `shear_constants.py` | Shared spatial decomposition, signed normal total and centroid math/constants |
| `overlay.py` | Separate Analysis baseline-removed/window-sum Jerk overlay; not the force stage |
| `channel_names.py`, `live_window.py` | Named output-channel contract and immutable equal-length windows |
| `__init__.py` | Package marker |

This is a numerical core, independent of PyQt and serial I/O. `baseline.py`
uses Numba for the expanding median. The engine can be used for a whole file or
incrementally. Its canonical input layout is one five-position package in
B/L/C/R/T order; the default named-channel contract uses `PZT3_*`. The lower
derived-channel class also accepts an explicit position-to-column map.

Callers are outside the package:

- `data_processing/analysis_workbench.py` builds `ForceStage` for Analysis force
  traces and starts a new stage per gap-free segment.
- `core/texture_piezo/application/stream_processor.py` adapts
  `PiezoEnginePipeline` for TouchID streaming/model inputs.
- A pipeline with `compute_force=False` returns absent force outputs (`None`).
  The fallback TouchID live configuration actually uses this setting; force is
  not computed for every TouchID model merely because the module exists.

### Current local app

| Files | Responsibility |
| --- | --- |
| `data_processing/binary_processor.py` | Decodes acquisition blocks, extends device timestamps, performs ingest conditioning and feeds force once per received block |
| `data_processing/pzt_blip_filter.py`, `pzt_ghost_removal.py` | Upstream PZT despiking/optional ghost conditioning |
| `data_processing/adc_plotting.py` | Captures the recent-window Time Series baseline consumed by force; baseline changes reset force |
| `gui/signal_integration_panel.py` | Pressure Map controls, persistence, package/routing resolution, batch dispatch, Jerk shapes and Force rendering orchestration |
| `data_processing/force_block_worker.py` | Background queue; maps sweep/repeat observations into per-position voltage/timing; runs force engine |
| `data_processing/pzt_force_calculation.py` | Voltage-to-force recurrence and per-channel event/quiet/natural-zero/re-arm state |
| `data_processing/pressure_force_display.py` | Five channel accumulators per package, coherent reset/decay, derived normal/shear, stored spatial force layers |
| `data_processing/pzt_timing_context.py`, `adc_mux_timing.py` | MG24 connection-to-sample, sample-to-disconnection and repeat timing |
| `data_processing/shear_detector.py`, `normal_force_calculator.py` | Spatial decomposition and normal total/centroid |
| `data_processing/pressure_map_generator.py`, `pressure_map_array_generator.py` | Jerk spatial fields and array/force-grid composition |
| `gui/pressure_map_widget.py` | Force/Jerk grids, readouts, color scale, shear arrows and display-only floors |
| `constants/pzt_force.py`, `constants/shear.py`, board profile/timing JSON | Defaults, spatial constants and board-specific acquisition/timing configuration |

The numerical pieces exist separately, but their orchestration and settings are
more distributed across GUI, ingest and worker modules. The force display is a
multi-package live visualization system rather than a standalone trace engine.

`data_processing/signal_integration_processor.py` describes a dormant streaming
integration path. Its presence is not evidence that live force runs through it:
the active force entry point is the binary processor's
`process_pressure_force_block` call, and the active Jerk display has processing
helpers in `gui/signal_integration_panel.py`.

## 2. Detailed workflows

### Branch force workflow

1. `PiezoEnginePipeline` applies causal median-N despiking (default 3), or skips
   it if the input-conditioning record says it was already applied upstream.
2. Counts become volts using `counts * Vref / 4095`; default Vref is 3.3 V.
3. `ForceStage` subtracts each position's expanding causal median: the median
   of all that position's observations up to and including the current one.
4. `ForceRateStage` calculates physical dF for every valid adjacent sample,
   without thresholding, event gating or reset. It retains the true previous
   centered voltage across push/chunk boundaries.
5. A causal trailing mean (default six samples, partial windows at startup)
   smooths each outer-channel dF for shear detection. Normal uses unsmoothed dF
   minus the extracted shear vector.
6. Three `PztForceChannelIntegrator` instances accumulate the combined Normal,
   LR and TB increments with `accumulate_raw=True`. This bypasses the RC
   conversion on the second stage; it does not convert a newton value again.
7. Each role has its own event/zero/quiet/decay state. Normal and shear have
   separately configurable threshold profiles; both shear axes use the shear
   profile but keep independent state.
8. The full pipeline returns aligned arrays. With default integration/jerk
   windows 30/22, it drops the first 29 output samples, but force has already
   accumulated those samples. The Analysis caller uses `ForceStage` directly
   and does not apply that pipeline warmup trim.

The generic pipeline accepts explicit timestamps or generates a global `i/fs`
grid with fs latched on the first call. TouchID's streaming adapter deliberately
uses the uniform engine grid instead of forwarding jittering live timestamps.
The Analysis caller supplies its snapshot time axis and resets at detected gaps.

### Local Pressure Map force workflow

1. Binary ingest prepares the block, including optional ghost correction and
   causal median-of-3 filtering of the PZT columns.
2. The GUI force entry point resolves complete five-position packages and
   requires Time Series baselines. Missing baselines put the force path into a
   waiting/reset state. Processing runs while the force display is active.
3. Blocks accumulate until the force dispatch rate gate opens (default 20 Hz).
   The worker receives sweep IDs, times, routing, baselines, polarity and an
   immutable-during-capture MUX timing reference.
4. For every retained repeat, the worker subtracts the stored baseline in counts
   (or skips the extra subtraction for ghost-net-centered data), converts by
   `Vref/4095`, and applies the sensor configuration's common polarity.
5. Each package has five `PztForceChannelIntegrator` objects. Each gates voltage
   according to its event state and applies the RC recurrence into its own
   accumulated force. `self_reset_enabled=False` prevents a channel from
   independently zeroing the whole measurement's numerical state.
6. The package engine latches channel reset recommendations and performs a
   coherent package reset when all channels are quiet/resolved. The stuck-force
   fallback decays all five accumulators together using the configured time
   constant and eventually clears the package/layers.
7. The current five accumulated forces, multiplied by per-position calibration
   signs, feed `ShearDetector`; its residual feeds `NormalForceCalculator`.
   Normal/Shear outputs are derived each observation, not accumulated again.
8. Force render layers consume the already-built Jerk spatial shapes. Numerical
   force acquisition does not recompute pressure-map rasterization per sample.

The bounded worker queue can evict an old batch. Duplicate observation IDs are
ignored; missing/nonsequential observations cause a reset rather than a force
increment spanning the missing data. Hiding/resuming or rebuilding the engine
also affects state. These are extra lifecycle differences from merely splitting
a continuous stream into arbitrary chunks.

## 3. Physical force equation: essentially shared

For a baseline-centered voltage v at one sensor position:

```text
tau_on = Rleak * C
tau_off = Roff * C                         # only when enabled
alpha = exp(-t_on/tau_on - max(dt_wall-t_on, 0)/tau_off)
beta = exp(t_pre/tau_on)
dF = (C/d33) * beta * (v[n] - alpha*v[n-1])
```

Omit the off-state exponent term when disabled. `t_on` is clamped to the
observation interval; if no separate MUX exposure is supplied, the recurrence
uses the full interval. Both select center capacitance for C and outer
capacitance for B/L/R/T, and convert pC/N to C/N.

The branch factors this into `_pzt_charge_delta_force`, shared by its scalar
integrator and vectorized `compute_pzt_force_rate_series`. Locally it is embedded
in `PztForceChannelIntegrator.process_centered_sample`.

Despite the branch's name “force RATE” and “jerk,” its function returns a force
increment in N **per observation**, not a derivative in N/s: there is no division
by dt. Its role integrators sum these values directly. No additional dt
multiplication or second RC calculation is required.

There is a material distinction in what v means: local force uses event-gated,
fixed-baseline voltage before this recurrence; branch `ForceRateStage` uses
ungated, expanding-median-centered voltage. Thus the same formula does not imply
the same dF sequence.

### Timing for PCB1.7

Local force uses MG24's physical ADC/MUX timing context per observation: repeat
intervals while connected, post-previous-sample plus pre-current-sample exposure
between bursts, and position-specific pre-sample compensation for ADC input 1/2.
Wall time starts from acquisition/device timestamps and sample offsets.

The branch force stage consumes a resolved `TimingPolicy`: a single connected
duration or continuous mode, plus per-label pre-sample compensation. Its
metadata resolver can derive the connected duration from explicit PZT metadata,
calculated MUX timing, a block-timing sidecar, or reported interval metadata;
Manual/Infer are explicit alternatives. Auto fails when timing cannot be resolved.

The branch engine itself does not reproduce local per-repeat MG24 exposure
selection. To compare recordings, the caller's sample layout and timing policy
must be matched to the local sweep/repeat handling. A shared board identity is
insufficient to establish equivalent timing.

## 4. Shear calculation

For any five-channel input x, both scalar detectors use:

```text
Sx = sign(xR) * min(abs(xL), abs(xR))      if xL and xR are nonzero/opposite-sign
Sy = sign(xT) * min(abs(xT), abs(xB))      if xT and xB are nonzero/opposite-sign
otherwise the corresponding component = 0

shear vector by position = {C:0, L:-Sx, R:Sx, T:Sy, B:-Sy}
residual = x - shear vector
shear magnitude = hypot(Sx, Sy)
angle = atan2(Sy, Sx)                    # positive X right, positive Y up
```

The branch and local `ShearDetector` class ASTs are identical; the branch force
stage uses a vectorized version of this rule. The significant difference is x:

- Local force: current accumulated sensor forces.
- Branch force: trailing-mean sensor increments for shear, then accumulation of
  extracted shear increments into separate force outputs.

An idealized example isolates the ordering difference, with no smoothing,
thresholds, resets or other active positions:

| Observation | dF_L | dF_R | Shear of that increment |
| --- | ---: | ---: | ---: |
| 1 | -1 | +1 | +1 |
| 2 | +1 | +1 | 0 |

Accumulating first gives final `(F_L,F_R)=(0,2)`, so local-style final shear is
0. Extracting first and accumulating shear gives +1. These are arbitrary force
units to illustrate the noncommutativity, not a replay of a physical capture.

The branch's actual six-sample mean and role event machines introduce additional
differences beyond this simplified example.

## 5. Normal-force calculation

Both use a signed normal total. Compression/tension follows the center sign,
with outer sign-count/magnitude inference when the center is zero. A common
outer offset U is chosen as:

```text
compression: U = max(0, min(outer residuals))
tension:     U = min(0, max(outer residuals))
none:        U = 0

normalized[p] = residual[p] - U
normal total = sum(normalized[p]) + 5*U = sum(residual[p])
```

Since the shear vector sums to zero, normal total is also the sum of the five
original input values in exact arithmetic. The offset stabilizes centroid
calculations; it does not subtract force from the normal total.

- Locally: `Normal = sum(current channel forces after calibration signs)`.
- Branch: `dNormal = sum(raw per-channel dF)`, followed by the separate Normal
  role's gating, accumulation and reset policy. Outer smoothing changes the
  shear estimate but cancels out of this normal sum algebraically; finite
  floating-point rounding can remain.

Therefore the order change alone need not change normal if all input increments,
gating, resets and signs were equivalent. Those conditions do not hold in the
default pipelines because baseline, timing and event policy differ.

The branch and local `NormalForceCalculator` class ASTs are identical. Local
centroid math is `x = spacing*(R-L)/(R+L+C)`, analogously for y, with denominator
guard and spacing clamp, applied after the common offset. The branch
`ForceStage` only returns scalar force traces and does not emit a force centroid
or force raster; `_normal_force_total` vectorizes only the total-force part.

## 6. Defaults and policy differences

These are code defaults, not a claim about the user's currently loaded settings:

| Item | Local Pressure Map | Branch default `EngineConfig.force` |
| --- | --- | --- |
| Center/outer C | 150/150 pF | 150/150 pF |
| Rleak | 1 MOhm | 1 MOhm |
| d33 | 600 pC/N | 120 pC/N (Analysis profile) |
| Activity threshold | 0.01 V on each voltage channel | 0.01 N on combined per-observation normal/shear increments |
| Zero floor | 0.02 N per channel, coordinated at package | 0.05 N for each role |
| Minimum event peak | 0.05 N | 0.05 N |
| Relative zero band | 0.1 of event peak | 0.1 of event peak |
| Quiet hold / release fraction | 0.15 s / 0.5 | 0.15 s / 0.5 |
| Stuck hold / decay tau | 1.0 / 1.0 s | 0.5 / 0.5 s |
| Baseline | Stored recent-window Time Series median | Expanding causal median |
| Shear-only dF smoothing | None in numerical force decomposition | Trailing mean, default 6 samples |
| Reset ownership | Five channels with coherent package policy | Three independently resetting output roles |

The 120 versus 600 d33 would alone give a fivefold difference in ungated force
for otherwise identical inputs. It does not guarantee a fivefold relationship
after thresholds/resets. Branch `ForceSettings.from_mapping` with a partial map
resolves against the base profile (600 pC/N); `EngineConfig`'s default force
object is built from the separate Analysis profile (120 pC/N). Explicit saved or
model configurations can override either. The branch comments identify its
force-domain noise thresholds as starting values needing capture-based tuning.

Normal/shear increments are already converted before the branch role machines
see them. The internal reused field is still named `noise_threshold_v`, but
`new_role_integrator` fills it from the newton-domain role threshold. Reusing the
local numeric voltage threshold in that role would change its meaning.

## 7. Jerk displays and force rendering are separate calculations

Local Pressure Map also has a Jerk display: selected baseline removal (stored
median by default or HPF), moving voltage sum (default 30 samples), polarity,
threshold/gain calibration, then shear/normal spatial decomposition and map
generation. This produces voltage-domain proxy fields. HPF/window settings
affect those fields and the shapes reused by the Force raster; they do not feed
the local RC force integrators as the numerical force input.

Its Force raster adds load layers using current normalized absolute Jerk shapes,
and unloads the stored layers LIFO so release cancels previous loading shapes.
Raster magnitude and opacity, Newton color scale and arrows are presentation
operations layered over the numerical force state. A changed spatial shape can
change the map without changing the scalar normal-force equation.

The branch has two voltage-domain proxy recipes alongside force:

- Engine features (`streaming.py`): trailing mean of raw volts (jerk window 22)
  minus the current expanding median, then shear/normal decomposition. Its
  separate integrated raw-count channels use a bounded sum (window 30).
- Analysis Jerk overlays (`overlay.py`): first subtract expanding median per
  sample, then take a trailing sum, then decompose. These are explicitly separate
  from the engine's Jerk features and from the physical ForceStage.

Matching labels such as “normal,” “shear,” or “jerk” across these outputs is not
enough to establish matching units or algorithms. Neither the name “Pressure
Map” nor the force grid by itself establishes a pressure value in pascals.

## 8. Verification performed

- Verified remote branch tip and inspected committed branch files without
  checking out the branch or disturbing the working tree.
- Parsed both scalar decomposition classes and confirmed identical class ASTs
  for `ShearDetector` and `NormalForceCalculator`.
- Executed the ordering example above with the local scalar detector: extract
  then sum = 1; sum then extract = 0.
- Local focused tests: 71 passed across
  `test_pzt_force_calculation.py`, `test_pressure_force_display.py`,
  `test_shear_detector.py`, and `test_normal_force_calculator.py`.
- Extracted the branch numerical package and its two focused force test modules
  into a temporary directory. The app's local environment lacked Numba, so the
  tests ran in an isolated uv environment with Numba and NumPy 2.4.2, without
  changing app dependencies: 17 passed, 1 speed test deselected. These include
  force-stage/pipeline chunk equality, predecessor continuity, reset behavior,
  explicit/uniform timestamp equality and warmup handling.
- These checks validate the inspected code behavior. No common hardware capture
  was replayed through both complete applications, and no new hardware force
  calibration or accuracy comparison was performed.

For a later numerical parity study, first align sample conditioning, voltage
baseline, physical constants, polarity, per-repeat timing, input segmentation,
and event policies. Then compare raw per-position dF separately from accumulated
normal/shear. Even with those inputs aligned, the documented shear ordering and
smoothing differences remain deliberate algorithm differences.

## Source entry points

Branch links are pinned to the inspected commit:

- [Force stage and combination](https://github.com/sheramir/arduino_adc_streamer/blob/d5c45abe4d2cd10ae46940e95607efc6bcce43ee/core/piezo_engine/force_stage.py#L216)
- [Shared RC formula](https://github.com/sheramir/arduino_adc_streamer/blob/d5c45abe4d2cd10ae46940e95607efc6bcce43ee/core/piezo_engine/force_integrator.py#L108)
- [Pipeline composition](https://github.com/sheramir/arduino_adc_streamer/blob/d5c45abe4d2cd10ae46940e95607efc6bcce43ee/core/piezo_engine/pipeline.py#L157)
- [Frozen engine configuration](https://github.com/sheramir/arduino_adc_streamer/blob/d5c45abe4d2cd10ae46940e95607efc6bcce43ee/core/piezo_engine/config.py#L250)
- [Force profiles](https://github.com/sheramir/arduino_adc_streamer/blob/d5c45abe4d2cd10ae46940e95607efc6bcce43ee/core/piezo_engine/force_settings.py#L81)
- [Timing resolution](https://github.com/sheramir/arduino_adc_streamer/blob/d5c45abe4d2cd10ae46940e95607efc6bcce43ee/core/piezo_engine/timing.py)

Local entry points:

- `gui/signal_integration_panel.py:1359`: force block entry point;
  `:1492`: batch construction; `:4180`: active Jerk preprocessing.
- `data_processing/force_block_worker.py:259`: voltage/baseline mapping;
  `:291`: MUX timing.
- `data_processing/pzt_force_calculation.py:219`: per-channel recurrence/event
  machine.
- `data_processing/pressure_force_display.py:157`: accumulated force
  decomposition; `:244`: spatial layers; `:360`: five channel states;
  `:410`: coherent package reset.
- `data_processing/shear_detector.py:78` and
  `data_processing/normal_force_calculator.py:88`: spatial decomposition.
