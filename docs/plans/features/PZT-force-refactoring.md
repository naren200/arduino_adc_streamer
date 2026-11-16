# Plan: PZT-force-refactoring

Created: 2026-11-10. Revised: 2026-11-13.

Status: Software implementation in progress, with production TestBoard timing
and hardware acceptance pending as of 2026-11-16. See the
[implementation report](../../reports/PZT_FORCE_ENGINE_IMPLEMENTATION_2026-11-16.md)
for completed surfaces, validation and remaining work. This revision replaces
`plan-pressure-map-force-settings-and-captest-calculation.md` and expands its
scope from Pressure Map settings to the complete PZT calculation architecture.
The plan below retains the full intended acceptance scope.

## 1. Objective and scope

Create a repository-root folder named **`pzt-force-engine`** containing the single
shared implementation of PZT signal conditioning, board-specific electrical dF,
accumulated channel/package force, normal force, shear force, and Jerk proxy
calculations. Consumers will include:

- adc_gui Pressure Map **Jerk Display** and **Force Display**;
- adc_gui **Analysis**, including offline replay and calculated-force exports;
- TouchID and other present/future adc_gui sub-apps that need these calculations;
- CapTest's forward force reconstruction, so its calibration/display/replay math
  cannot drift from TestBoard calculations in the engine.

Support **PCB1.7_SPI / Array_PZT_PZR1.7** and **TestBoard_7953** initially. Make new
boards implement a small electrical backend contract instead of duplicating
normal/shear, accumulation, settings, and orchestration code. Other Array aliases
must be routed only after checking their acquisition/electrical compatibility;
do not silently classify every board as PCB1.7. TestBoard_ADC124 is a future
backend, not implicitly covered by the TestBoard_7953 model.

Retain the original plan's three settings groups, SensorParams import/readiness,
TestBoard timing audit, provenance, coherent lifecycle and display isolation.
Expand them as described below. This revision intentionally supersedes the old
requirements to preserve Pressure Map's calculation order and leave Analysis's
calculation implementation untouched: both must migrate to the shared engine.

**High-frequency real-time operation is a primary requirement.** The engine must
keep up with the supported acquisition rates across the active sensor groups,
arrays and concurrent consumers. Use vectorized array/matrix operations over
groups of sensors and batches of observations wherever the mathematics permits.
Do not design the normal production path around Python calls or objects for
each individual sample. Batch execution must preserve sample order, validity,
event semantics and numerical reference behavior; efficiency cannot be achieved
by silently skipping observations or changing the force algorithm.

## 2. Sources of calculation behavior

### PCB1.7 reference

Use the previously examined **`feature/touchid`** branch's `core/piezo_engine.
Recheck and record the reference commit at implementation time.

Reference modules include `pipeline.py`, `force_stage.py`, `force_integrator.py`,
`config.py`, `force_settings.py`, `timing.py`, `median.py`, `baseline.py`,
`streaming.py`, `batch.py`, `overlay.py`, `shear_detector.py`, and
`normal_force_calculator.py`. Port/extract only the relevant numerical core;
do not merge the entire feature branch or add a dependency on TouchID/model GUI
code. Preserve the reference fixtures and document their source.

The source's physical force flow is:

```text
causal despiking -> expanding-median voltage centering
    -> ungated per-position electrical dF
    -> trailing-mean outer dF for shear detection
    -> normal/shear increments
    -> independently gated Normal / Shear LR / Shear TB accumulators
```

This differs from the current local Pressure Map flow, which gates/accumulates
five channel voltages before decomposing their force states. Migration is an
intentional algorithm change, not a promise of identical old Pressure Map
normal/shear traces. The comparison in
`docs/reports/pressure-map-force-comparison-touchid-2026-11-12.md` is supporting
evidence, not a second specification of the new engine.

### TestBoard_7953 reference

Use the **current local `CapTest/captest/` PZT force reconstruction**, especially
`force_model.py`, `force_zero.py`, `sensor_params.py`, and the forward-model calls
in `force_session.py` / `force_display.py`. The request's “pzr force” is treated
as this PZT charge/force path, not the separate PZR/555 resistance signal.

The current compact consumer export is `captest-sensor-params-1`, **schema 3**.
Version 2 added measured off-state information; version 3 adds assumed
constant-current off leakage. Read schemas 1/2/3 with explicit migrations and
reject unknown versions. The full force-input manifest is a different format
and currently has its own schema version; do not confuse the two version numbers.
See `docs/guides/CAPTEST_SENSOR_PARAMS_FORMAT.md`.

The original example remains:
`CapTest/Results/TestBoard_7953/TestBoard_7953_SensorParams_2026-11-10_19-55-41Z.json`.
At the original inspection its ten five-channel groups had null package gains
and `force_ready: false`. Validate the actual selected file at load time; it can
be replaced in place by CapTest. Missing gain permits electrical inspection and
charge analysis, not a fabricated calibrated Newton result.

## 3. Proposed folder and file structure

The requested hyphenated root folder is the package project directory. Python
imports use the valid identifier **`pzt_force_engine`** inside it:

```text
pzt-force-engine/
  pyproject.toml                    # installable local package; explicit dependencies
  README.md                        # units, public API, board/backend recipe
  src/pzt_force_engine/
    __init__.py                    # stable public API exports
    api.py                         # engine/session creation and requested outputs
    models.py                      # observations, dF, forces, Jerk, validity, IDs
    config.py                      # frozen versioned engine/algorithm configuration
    profiles.py                    # PCB reference, raw calibration, Jerk profiles
    pipeline.py                    # composes shared stages and selected backend
    registry.py                    # explicit (board, backend version)/capability lookup
    lifecycle.py                   # generations, reset/zero, gaps and reconfiguration
    conditioning/
      median.py                    # causal median-N; conditioning provenance
      baseline.py                  # expanding median and explicit baseline policies
      noise.py                     # noise estimates/threshold metadata, explicit units
      windows.py                   # chunk-invariant trailing sums/means
      highpass.py                  # explicit optional HPF profile, not dF preprocessing
    integration/
      raw.py                       # exactly-once per-route and package sums
      events.py                    # gates, hysteresis, natural-zero, re-arm, quiet logic
      force.py                     # component-force accumulation; no second RC conversion
      jerk_features.py             # reference engine voltage-domain Jerk features
      jerk_overlays.py             # baseline-then-window-sum Analysis/display profiles
    decomposition/
      shear.py                     # zero-relative and center-relative strategies
      normal.py                    # returned normal residual, signed total and centroid
    spatial/
      force_layers.py              # numerical force-layer load/unload bookkeeping
    boards/
      base.py                      # backend protocol, capabilities, validation errors
      pcb17/
        __init__.py                 # board identity; available versions registered explicitly
        v1/
          __init__.py
          config.py                # Cpzt/Rleak/d33 and ADC convention
          delta_force.py           # PCB1.7 RC recurrence, pure electrical conversion
          timing.py                # MG24 visits/repeats and metadata resolution
        # v2/ ...                   # future version, added when a new model is implemented
      testboard_7953/
        __init__.py                 # board identity; available versions registered explicitly
        v1/
          __init__.py
          config.py                # immutable per-route model/package sensitivity
          sensor_params.py         # compact JSON parsing, migration and readiness
          delta_force.py           # CapTest predictor -> dQ -> calibrated dF
          leakage.py               # applied lambda/tau_off/constant-current models
          corrections.py           # included residual bias OR signed charge rate
          timing.py                # Tc/Toff/sample time and signature compatibility
          calibration_math.py      # pure fitting helpers extracted if shared by CapTest
        # v2/ ...                   # future version, added when a new model is implemented
    serialization.py               # config/result provenance, snapshots, schema migration
  tests/
    test_pipeline.py
    test_chunk_equivalence.py
    test_integration_events.py
    test_shear_modes.py
    test_normal_force.py
    test_jerk_profiles.py
    test_configuration.py
    test_lifecycle.py
    test_performance_contract.py     # sustained throughput, latency, queue/memory bounds
    boards/pcb17/v1/
    boards/testboard_7953/v1/
    fixtures/                      # pinned reference outputs and calibration examples
```

Shared files contain no PCB-specific electrical equation. Board files do not
duplicate shared decomposition, event policies, or generic accumulation. A
backend may provide different required timing/conditioning/capabilities, but
does not choose a hidden alternative normal/shear pipeline in a GUI callback.

**Merged integration folder.** `integration/` contains both force accumulation
and Jerk feature/overlay calculations; there is no separate `jerk/` folder.
The explicit `jerk_features.py` / `jerk_overlays.py` names preserve the distinction
between the two Jerk profiles while grouping their window-based calculations
with the shared accumulation stages. Pipeline and consumer imports use
`pzt_force_engine.integration.*` for all these modules.

### Versioned board implementations

Place each board's complete electrical/timing implementation in an explicit
version folder, initially `boards/pcb17/v1/` and
`boards/testboard_7953/v1/`. A later model can coexist under
`boards/pcb17/v2/`, for example. These are calculation/backend versions, distinct
from PCB hardware revisions, firmware versions, engine package versions and
SensorParams JSON schema versions. TestBoard backend `v1` can read compact JSON
schemas 1/2/3; those schemas do not select three different backend folders.

- Resolve the pair `(board_id, board_backend_version)` through `registry.py`,
  for example `("pcb17", "v1")`. Keep board aliases in the explicit identity
  mapping; the parent board package must not silently re-export whichever
  implementation happens to be newest.
- Require a resolved `board_backend_version` in engine configuration, profiles,
  model bundles, result provenance, calibration compatibility checks and saved
  recording metadata. A UI/profile can offer a default for a new session, but
  must resolve and persist the exact version before calculation starts.
- Recordings and model bundles replay with their recorded version. Never change
  old calculations simply because `v2/` has been added or made the new-session
  default. Unsupported/unavailable versions produce an explicit reason rather
  than falling back. Migrate older metadata lacking a version to `v1` only when
  its known model/configuration can be identified compatibly; otherwise report
  the unresolved version instead of guessing.
- Introduce a new backend version when electrical equations, timing semantics
  or calibration interpretation change incompatibly. Internal optimization or
  shared bug prevention can remain in the same version only when its numerical
  contract is preserved and tested. Keep engine/shared algorithm versions and
  profiles pinned too; a board version alone does not freeze every shared stage.
- Reuse stable common code instead of copying all shared stages into each
  version. If a helper must evolve incompatibly, preserve the dependency needed
  by earlier versions. Calibration migration/recalibration requirements must be
  explicit; do not apply a `v1` gain/model automatically to `v2`.
- Add version-specific fixtures/tests beside each implementation's test folder,
  including coexistence, exact version selection, rejected incompatible
  calibration and unchanged historical replay after registering a newer version.
- Resolve/cache the backend and its coefficient arrays at session creation or
  reconfiguration. Version selection is not an extra per-sample operation.

All numerical calculations of the named quantities belong here. App modules
may adapt sample layout, run workers, record data and render engine results;
they must not retain independent force/Jerk equations. Numeric force-layer
bookkeeping moves into the engine; Qt painting, color palettes, dock layout and
general map raster rendering remain presentation concerns. Existing map shape
generators can consume the engine's residuals without redefining normal/shear.

Install the local package from the main app and CapTest development environments
using explicit local/editable dependency configuration. Update root `pyproject.toml`,
the uv source mapping and documented pip/launch paths as appropriate; the current
root project uses `tool.uv.package=false`. Support installed wheels for standalone
sub-apps. Do not add caller-specific `sys.path` edits or import a hyphenated name.
Use NumPy and the reference expanding-median dependency (Numba) explicitly;
SciPy is needed only for profiles that select HPF. Audit Python-version support
against package/dependency metadata before fixing the package minimum version.

### Responsibilities of the seven engine entry modules

These files separate the public interface, exchanged data, configuration,
calculation sequence and measurement-state transitions. They are proposed
responsibilities, not seven already implemented components; small modules can
remain small without building an unnecessary framework around them.

**`api.py` — how an app uses the engine.** Provide the stable public entry points
used by adc_gui, Analysis, CapTest and TouchID: create an engine/session, submit
an observation batch, request named outputs, zero the measurement or reset a
session. The caller should not need to construct internal stage objects or know
which electrical module implements its board. A conceptual usage is:

```python
engine = create_engine(config)
result = engine.process(observation_batch)
engine.zero()
```

These names are illustrative. Requested outputs can include raw dF, accumulated
channel/package force, Normal/Shear or Jerk; unrequested expensive outputs need
not be calculated. The production interface is batch-oriented, even when an
adapter happens to receive a batch containing one observation.

**`models.py` — data exchanged between stages and apps.** Define structured
input/results such as ObservationBatch, DeltaForceResult, ForceResult and
JerkResult. They carry sample values, physical sensor identities, timestamps,
Tc/Toff, calculated arrays, units, validity and generation IDs. Their purpose is
to make the meaning of values explicit, including the distinction between
unavailable calibrated force and measured zero. Use arrays plus shared batch
metadata, rather than constructing one Python dataclass per sample. Frozen
dataclasses can describe a batch envelope; array ownership/read-only rules must
also prevent a producer from mutating data still in use by another consumer.

**`config.py` — exact settings for one calculation.** Define and validate the
resolved board/electrical calibration, timing, conditioning, shear-reference
mode, algorithm thresholds and requested outputs, including the exact
`board_backend_version`. Frozen configuration prevents
accidental mutation while a worker is processing; changing settings creates a
new validated configuration. Versioning defines the meaning of saved settings
and supports deliberate migration. It records calculation choices, not Qt
widgets or presentation-only colors. Validate and normalize static parameters
at configuration time rather than repeating that work for every observation.

**`profiles.py` — named starting collections of settings.** Examples include
`pcb17_reference_v1`, `raw_calibration_v1` without event suppression/automatic
zeroing, and explicit Jerk feature/window-sum profiles. A profile supplies
defaults; a configuration records the fully resolved settings actually used.
Explicit user overrides are resolved once, and the resulting configuration is
saved so replay does not depend on whatever defaults exist in a later release.
Profiles select existing stages/policies; they are not separate copied engines.

**`pipeline.py` — the calculation sequence.** Connect conditioning, the selected
board's electrical dF, raw accumulation, normal/shear decomposition, component
event/accumulation and requested results. It maintains stage state across batch
boundaries and handles smoothing/warmup alignment so every physical observation
is processed once. Equations remain in the numerical modules. This file
orchestrates batch calls over those modules rather than dispatching an entire
Python object/method chain separately for every sensor sample.

**`registry.py` — selecting the board implementation.** Map a recognized board
identity and explicit backend version to a backend and its capabilities/requirements.
PCB1.7 needs its
Cpzt/Rleak/d33 and MG24 timing; TestBoard_7953 needs per-route models, package
gain and Tc/Toff. Unsupported boards or missing capabilities return explicit
reasons. Adding a board registers a new electrical backend while reusing shared
normal/shear, accumulation and configuration behavior. Resolve this lookup when
creating/reconfiguring a session and group compatible routes for batch execution;
do not search board names inside the numerical inner loop.

**`lifecycle.py` — transitions between measurement states.** Define consistent
rules for zeroing, restarting, gaps, calibration changes and reconfiguration.
Zero Force changes the measurement reference and can retain valid electrical
predecessor history. A physical gap/restart breaks predecessor history because
the next dF cannot bridge missing data. Calibration/algorithm changes establish
a new generation and invalidate obsolete queued results. A generation ID lets
the GUI reject a late result produced with old settings. `pipeline.py` manages
ordinary processing; `lifecycle.py` manages transitions between measurement
states, including transitions inside a batch via explicit validity/generation
masks rather than ignoring its boundaries.

## 4. Engine API, data flow and units

Expose an immutable configuration and a stateful session, conceptually:

```text
EngineConfig(board, board_backend_version, electrical_parameters, timing, conditioning,
             algorithm, shear_reference, jerk_profile, requested_outputs)
ForceEngine(config).process(ObservationBatch) -> EngineResult
ForceEngine(config).reset(reason) / zero(reference)
calculate_recording(batches, config) -> the same results as streaming
```

Exact class names can be finalized during implementation, but these contracts
are required:

- **ObservationBatch:** physical `(board instance, array, package, position,
  ADC, input)` identities; sample values with explicit counts/volts indication;
  per-route timestamps and required Tc/Toff; validity, sequence/session/generation
  identities; and upstream conditioning provenance.
- **Electrical result:** signed per-route raw dF (N), dQ (C) and predictor
  residual (V) where available, original timestamps, validity and model revision.
  Uncalibrated dQ must remain available without claiming dF in N.
- **EngineResult:** raw accumulated per-route forces, raw package sum, processed
  Normal/Shear LR/Shear TB, magnitude/direction, decomposition residuals and
  removed components, requested Jerk outputs, centroid where meaningful, units,
  quality reasons, and zero/reset/discontinuity events. Absent/invalid calibrated
  output is not represented as a measured zero.
- **Provenance:** board/electrical model and `board_backend_version`, engine/config version/hash, calibration
  snapshot/hash, timing source, conditioning, shear mode, algorithm profile and
  generation. Name raw package force and decomposed normal force distinctly.

SI units inside the physical paths are V, F, ohm, s, C and N. dF is an increment
per observation, **not N/s**, even where the source calls it “force rate.” Do not
multiply dF by dt again. Voltage-domain windowed “Jerk” is a named proxy output,
not physical force jerk in N/s; state its units/window normalization explicitly.

Run both force and Jerk through one input-conditioning stage when sharing input;
honor the conditioning record so the causal despiker never runs twice. Preserve
board-required absolute versus centered voltage semantics. Rendering frequency,
visible array selection and model window requests must not consume a physical
observation twice or change the raw numerical sequence.

The shared flow is:

```text
typed observations + board/config/calibration
    -> verified conditioning and board-specific electrical dF
    -> raw channel/package accumulation for diagnostics and CapTest parity
    -> shared normal/shear decomposition of electrical increments
    -> shared component event/gating/accumulation policy
    -> typed scalar traces, residuals and spatial-layer input

verified voltage observations -> explicit shared Jerk profile -> Jerk/residuals
```

Raw accumulation and processed component accumulation are separate requested
outputs, not two integrations of the same displayed quantity. For asynchronous
TestBoard routes, raw sums retain time-ordered visit contributions as in CapTest;
decomposition uses defined complete package steps with each new route increment
included once. Do not reuse stale increments or invent interpolation across a
missing route. Record the package-step timing/alignment rule.

### High-frequency real-time execution and efficiency

Treat real-time throughput, bounded latency and responsive acquisition/display
as acceptance criteria for both board backends. High numerical update frequency
is independent of GUI refresh frequency: process every valid observation at the
acquisition rate while rendering snapshots at a lower chosen rate.

**Batch and sensor-group layout.** Use contiguous numeric arrays, for example
`[time, package, position]` for complete five-position package steps, or
`[time, route]` with route-to-package indices for physical acquisition data. Keep
timestamps, Tc/Toff, validity and generation information aligned with the arrays.
Precompute routing/index maps and coefficient arrays at configuration time;
broadcast board/per-route constants across a batch. Group routes sharing a
compatible electrical model/calculation path, while retaining each route's own
coefficients and timing. Shape examples are internal representations, not a
requirement to fabricate synchronous readings for asynchronous hardware.

**Vectorize the arithmetic that permits it.** Calculate code-to-voltage
conversion, leakage prediction, exponentials, electrical innovations/dQ/dF,
opposite-sign/center-relative pair detection, removed vectors, normal residual
reductions, magnitudes and other stateless operations with NumPy array
operations, broadcasting, masks or appropriate matrix/reduction operations.
Use trailing-window/prefix computations with carried state for sums/means.
Use vectorized/segmented accumulation where it preserves the prescribed addition
order. Do not use matrix multiplication simply for its name when an elementwise
operation or reduction is the appropriate calculation.

**Keep causal state correct.** Electrical predecessor linkage, expanding medians,
event hysteresis, natural-zero/re-arm and stuck-force policy have sequential
dependencies. Carry their required state between batches. Where those stages
cannot be expressed safely as independent vector operations, use a compiled
batch kernel/scan (for example Numba) that advances observations in order and
handles the channel/component arrays together. A sequential loop inside a
compiled batch kernel is acceptable; a chain of Python callbacks for each sample
is not the intended hot path. Resets/gaps within a batch must retain their exact
positions, rather than be moved to a convenient chunk boundary. Do not enable
fast-math or reorder floating-point sums in a way that breaks the required
reference/chunk equivalence without an explicitly reviewed numerical contract.

**Reduce per-batch overhead and repeated work.** Validate static configuration,
load JSON, resolve profiles/backend/routing, build calibration arrays and hash
provenance outside the acquisition loop. Reuse scratch buffers where safe and
avoid repeated full-stream copies, array/dictionary conversion, per-sample
logging/signals, or accumulating complete capture history in each pipeline
stage. Return one array-based result per batch. Share computed results among
subscribers using the same session/config; do not rerun identical electrical
calculations separately for each displayed widget. Separate distinct configs
deliberately so reuse never crosses incompatible calibration or algorithm state.

**Bound batching delay and backlog.** Dispatch arriving groups of observations
using a configurable maximum batch size and maximum wait time. Batching should
amortize computation without waiting for a large batch that violates the latency
budget. Run calculation workers outside the GUI event loop. Bound queued work
and temporary/output buffers; make overflow an explicit discontinuity with
diagnostics. Coalesce presentation results before discarding physical input;
rendering less often must not cause intentional force-data loss. Offline replay
can use larger chunks through the same engine and must reproduce live outputs.

**Measure reference-state memory and startup cost.** The exact expanding median
retains history and is not a bounded sliding window. Measure its memory/time
growth over the supported session duration rather than claiming all engine
memory is constant. A bounded-window alternative would be a separately named,
validated profile, not a hidden optimization. Prepare/compile required kernels
before acquisition becomes ready; report cold initialization separately from
steady-state performance so a first-call compilation pause is not mistaken for
a sustained real-time capability.

**Establish and verify performance budgets.** During characterization, record
the supported maximum observation/sweep rates, channel/package/array counts,
repeat modes, consumer combinations, expected session duration and reference
test hardware for each board. Fix maximum batch wait/end-to-end latency and
CPU/memory budgets from these workloads before integration. Avoid inventing one
universal Hz number across boards with different observation semantics. The
default engineering target is at least **2x the maximum supported incoming
observation throughput** in steady-state replay, leaving capacity for live I/O,
recording and consumers; any lower target needs an explicit documented scope
decision and evidence that supported operation remains sustainable. For a
continuous maximum-rate stream, batch processing should average no more than
half the acquisition time represented by its observations, and p99 compute time
should remain below that acquisition time for representative dispatched batches.
Check actual end-to-end latency as well, including dispatch wait and backlog;
isolated fast array arithmetic alone is not sufficient evidence.

Benchmark both full boards/all active sensor groups and the smallest latency-
sensitive batches, both shear modes, enabled correction/event/Jerk profiles,
multiple subscribers and representative long recordings. Report observations
and complete package steps per second, average/p95/p99 processing time, maximum
backlog/input loss, end-to-end age of results, CPU usage and memory growth.
Include correctness comparisons beside the speed measurements. Hardware-
specific thresholds belong in a recorded benchmark profile; ordinary CI tests
should check algorithmic/batch behavior without brittle machine-speed assertions.

## 5. Board-specific electrical calculations

### PCB1.7

Use the reference's pure RC increment, with position-specific C:

```text
tau_on = Rleak * C
alpha = exp(-t_on/tau_on)                 # add off-state exponent if enabled
beta = exp(t_pre/tau_on)
dF = (C/d33) * beta * (v[n] - alpha*v[n-1])
```

With off-MUX resistance enabled, add
`max(dt_wall - t_on, 0)/(Roff*C)` to the decay exponent. v is baseline-centered
voltage; convert PCB1.7 counts by `Vref/4095` for its 12-bit reference convention.
Carry the real previous route sample across chunks; the first sample seeds
history and has no increment.

Port the source's causal median, expanding-median baseline, default six-sample
outer-increment shear smoothing, and independent Normal/LR/TB event accumulators.
The latter sum already-converted increments (`accumulate_raw` semantics), rather
than applying RC conversion twice. Maintain separately named Normal and Shear
thresholds in N per observation. The source's reused internal `_v` field names
must not leak misleading units into the new API/UI.

Keep center/outer Cpzt, capacitance unit, Rleak, d33, noise diagnostics and
off-MUX options. Preserve explicit saved electrical values during migration.
New reference profiles can adopt the source's defaults (including Analysis's
120 pC/N), but never silently replace an explicitly saved 600 pC/N value. Frozen
profile versions make the choice reproducible rather than tab-dependent.

Resolve MG24 t_on, repeat timing and ADC-specific t_pre in this backend. Reconcile
the source's metadata timing policy with local per-repeat timing helpers using
explicit fixtures; do not lose repeat exposure by reducing all observations to
an unexplained average. Identical timestamps/timing/config must give identical
results in live, Analysis and TouchID. The caller may supply explicit device
timestamps or a documented uniform replay grid; that choice is part of config.

### TestBoard_7953

Read the current SensorParams JSON into immutable per-route models and signed
**package** sensitivity. Use local CapTest's forward predictor:

```text
V = ADC_code * voltage_span_v / 2**adc_bits
V_stored = applied_off_state_model(V_previous, Toff)
d = VD - V_stored
E = exp(-Tc / (Rb * Ctotal))
V_pred = VD - E * ((1 - c0 - c1*d)*d + qv)
e = V - V_pred
e_corrected = e - bias_v                  # only included residual-bias correction
dQ = common_polarity * relative_polarity * Ctotal * e_corrected
dQ -= q_rate_c_per_s * dt_visit           # alternative included charge-rate correction
dF_route = dQ / signed_package_d33_eff
```

Raw force accumulates dF relative to an explicit zero reference. Use `/4096` for
the 12-bit CapTest convention; do not share PCB1.7's denominator accidentally.
Use absolute sensor voltages and calibrated VD, not Time Series median-zeroed,
HPF, moving-sum or ghost-net-centered voltages. Reuse raw acquisition data before
incompatible display transformations; preserve conditioning identity on replay.

Apply the saved off-state model exactly once, before the connected read map:

- Fixed lambda: `Vleak + (V_previous - Vleak)*lambda`; null Vleak means VD.
- Applied tau_off: `target + (V_previous-target)*exp(-Toff/tau_off)`.
- Applied schema-3 constant current:
  `V_previous - current_c_per_s*Toff/capacitance_f`. Preserve the saved
  capacitance source and `user_assumed` status; this is not a measured sensor
  leakage. Missing old-schema fields do not inject the UI's 150 pC/s default.
- None: keep previous voltage unchanged. Unmeasured/proposed/stale/bounded-only
  data do not manufacture an applied correction. Current, lambda and tau models
  are mutually exclusive according to CapTest's validity rules.

Apply only included bias OR charge-rate corrections from a compatible model
revision. Charge rate is already signed; do not flip it again. Do not reuse
drift/gain fitted for a different leakage model. Preserve correction scope
(`unloaded_check_only`) and calibrated/assumed/provisional status.

Tc, Toff and dt_visit are different quantities. Invalid observations, missing
packets and changed sessions break predecessor linkage. A policy force reset
clears/references its accumulated output without repeatedly destroying the raw
electrical predictor history; a physical discontinuity clears both.

This raw path must match CapTest before downstream event handling or center-mode
normal/shear removal. CapTest's scalar known-mass gain calibrates package charge
sum, not independently calibrated sensor shear or a center-relative residual.
Keep `raw_package_force_n` available when processed normal differs from it.

## 6. Shared shear modes and normal-force calculation

Add persistent **Shear reference** under Force Algorithm:

1. **Zero baseline** (`zero_reference`) — the existing opposite-sign pair rule;
   initial default for compatibility with the PCB reference.
2. **Center sensor** (`center_reference`) — the new option below.

Implement both in shared `decomposition/shear.py`, so Jerk, Force, Analysis and
TouchID use the same selected strategy and normal residual. Store this choice
in configuration/exports/model bundles; switching it starts a new processed
measurement generation rather than combining incompatible event histories.

### Existing zero-baseline mode

For a signal vector x in the stage's declared units:

```text
Sx = sign(R)*min(abs(L), abs(R))           when L/R are nonzero, opposite-sign
Sy = sign(T)*min(abs(T), abs(B))           when T/B are nonzero, opposite-sign
removed = {C:0, L:-Sx, R:Sx, T:Sy, B:-Sy}
normal_residual = x - removed
```

The removed vector sums to zero. Signed Normal is the residual sum, equivalently
the original input sum in this mode. Preserve normal type/centroid handling and
the offset cancellation `sum(residual-U) + 5*U = sum(residual)`.

### New center-reference mode

Use C as the comparison reference, without subtracting C from the center's own
normal contribution. An eligible L/R pair straddles C:

```text
(L-C)*(R-C) < 0
m_lr = min(abs(L-C), abs(R-C))
Sx = sign(R-C)*m_lr                       # positive right; example magnitude is 2
```

T/B uses `(T-C)*(B-C) < 0`,
`m_tb = min(abs(T-C), abs(B-C))`, and `Sy = sign(T-C)*m_tb`
(positive up). A pair equal to C or on the same side of C contributes no
center-relative shear. Apply the selected profile's noise/tolerance consistently
at that stage; comparisons must not mix V, dF or accumulated N thresholds.

The requested example specifies **same-direction removal from the two positive
outer readings**, not the old equal-and-opposite removed vector:

```text
L=10, C=5, R=3; no T/B contribution
m_lr = min(10-5, 5-3) = 2
normal_residual[L] = 10-2 = 8
normal_residual[C] = 5
normal_residual[R] = 3-2 = 1
Normal = 8+5+1 = 14
shear magnitude = 2                     # Sx = -2 with right-positive convention
raw input/package sum = 18
```

Simply subtracting C for pair detection and reusing the old antisymmetric
residual would leave Normal at 18 and **would not satisfy this requirement**.
Return both signed removed components and normal residual explicitly; downstream
code must sum the residual, not optimize it to the original input sum.

User-selected behavior: apply center-relative extraction to **all eligible
pairs, including mixed-sign outer readings**. There is no automatic fallback to
zero-baseline extraction. “Eligible” still means the pair straddles C, regardless
of either reading's sign relative to baseline zero.

Use the following signed-removal rule for each outer sensor in an eligible pair:

```text
sign(x) = +1 for x>0, -1 for x<0, 0 for x=0
removed[i] = sign(x[i]) * m_pair
normal_residual[i] = x[i] - removed[i]
removed[C] = 0
normal_residual[C] = C
Normal = sum(normal_residual[p] for p in C/L/R/T/B)
```

The signed shear direction is still determined by `R-C` or `T-C`, independently
of the signed removal from each reading. Positive outer readings have m
subtracted; negative readings have m added; an exactly zero reading has no
signed removal. Ineligible pairs have zero shear and zero removal. In this
definition m is determined only by distances from C, not by the readings'
distances from zero. Do not clamp m to the original absolute reading or replace
it with `min(abs(L),abs(R))`: that would change the selected center-relative
calculation. A residual may cross baseline zero when m exceeds the magnitude of
a mixed-sign reading; preserve and test that result rather than silently
switching algorithms or rectifying it.

Examples below use only L/C/R, with no T/B contribution and no smoothing:

| L | C | R | Center-relative magnitude | Signed Sx | Residual L / C / R | Normal |
| ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 10 | 5 | 3 | 2 | -2 | 8 / 5 / 1 | 14 |
| -10 | -5 | -3 | 2 | +2 | -8 / -5 / -1 | -14 |
| -1 | 5 | 10 | 5 | +5 | 4 / 5 / 5 | 14 |
| 10 | 5 | -1 | 5 | -5 | 5 / 5 / 4 | 14 |
| -3 | 0 | 7 | 3 | +3 | 0 / 0 / 4 | 4 |
| 0 | 2 | 5 | 2 | +2 | 0 / 2 / 3 | 5 |
| -1 | 5 | 3 | 0 (both below C) | 0 | -1 / 5 / 3 | 7 |

For `L=-1,C=5,R=10`, zero-relative extraction would give magnitude 1; the
selected center-relative magnitude is 5. This is a regression case proving
mixed signs do not trigger a hidden fallback. When C=0, the rule reduces to the
existing zero-reference extraction/removal. For opposite-sign nonzero outer
readings, their two signed removals cancel in the normal sum; for same-sign
readings they do not. Thus the shortcut Normal=raw input sum is not generally
valid in center-reference mode.

Document direction under L/R swaps, T/B swaps and whole-signal sign reversal;
test all combinations. Both axes use the unchanged original center and disjoint
outer pairs, so processing LR cannot change TB's reference. The center enters
the final normal sum once. Full Normal includes T/B residuals as well.

The example is a unit test of the decomposition on one same-domain input vector.
In the PCB reference pipeline x is electrical dF (smoothed for pair detection),
then component increments accumulate. In a Jerk profile x is the voltage proxy.
An accumulated-channel diagnostic may apply the same pure function to N, but
must not be substituted for the reference's decompose-before-accumulate force
path. For smoothed force detection, subtract the selected removed vector from
the unsmoothed force increments and return that residual explicitly. In the new
center-reference mode, smooth C with the same window as the outer detection
signals so comparisons use the same time support; retain outer-only smoothing
in zero-reference mode to match the source. Smoothing is a configured stage and
may affect center-mode Normal as well as Shear. The worked example is evaluated
without smoothing, or after a constant input has filled the smoothing window.
When smoothing is active, compute eligibility, m, direction and removal signs
from that same smoothed detection vector, freeze the removed components, then
subtract them from the unsmoothed normal input. Do not recompute the removal
signs from a differently conditioned signal or from an already-modified residual.

Keep a raw/no-event policy for CapTest reproduction alongside the shared component
event policy for displays. “Ungated” means every valid electrical increment is
computed; “gated” means the later algorithm accepts/suppresses contributions
according to noise/event state. No GUI should threshold the backend silently.

## 7. Jerk profiles and accumulation policies

Move the actual Jerk equations into the engine rather than treating every
output labeled Jerk as identical. Preserve explicit versioned profiles:

- **PCB reference feature profile:** trailing mean of raw voltage (default
  window 22) minus current expanding median, then shared decomposition;
  integrated count features use their separate bounded-sum window (default 30).
- **Analysis/display window-sum profile:** causal baseline removal, then trailing
  voltage sum and shared decomposition. Keep window sum versus mean explicit.
- **Existing HPF display profile:** preserve selectable HPF/window behavior as an
  explicit shared conditioning/Jerk profile if retained by the UI. HPF is not
  silently inserted into either board's physical electrical conversion.

Expose requested profiles by stable names, units and parameters. Identical
profile/config/input must match across apps; differing configured profiles must
be visibly identified rather than described as a live/offline discrepancy.

Shared accumulation owns natural-zero, quiet-release, minimum event peak,
re-arm, zero floor/band and stuck-force behavior. Use source-compatible separate
Normal/Shear thresholds. Preserve manual zero and explicit group reset events,
but do not retain the old Pressure Map package state machine as a second hidden
production force algorithm. Temporary compatibility wrappers call the engine;
historical fixtures document the intentional change in behavior.

If an existing per-channel force trace needs event-conditioned channel outputs,
provide that as an explicit requested channel-policy output from the same shared
integrator. Keep it distinct from raw channel force and do not feed it back into
the reference component-force path. CapTest's deliberately provisional/current-
gain diagnostic displays may keep their explicit status/source through an
adapter; they must not bypass the stricter calibrated compact-import readiness
contract or label an assumed gain as validated.

Separate backend raw state from conditioned state. Requesting only Jerk avoids
force work; requesting force diagnostics does not add an extra RC pass. Preserve
chunk equivalence, including first samples, warmup, partial smoothing windows
and predecessor carry. Reference pipeline warmup trims output after integration;
it does not discard physical samples before force calculation.

## 8. Settings layout retained and expanded

Keep these consecutive Pressure Map groups and use the same configuration model
in Analysis/sub-app settings adapters:

| Group | Contents |
| --- | --- |
| **PZT Force Calculation** | Active board/model, PCB manual Cpzt/Rleak/d33/noise options, TestBoard JSON controls/table, voltage/ADC convention, calibration/readiness, timing source and electrical corrections |
| **Force Algorithm** | Shear reference selector; Normal/Shear event noise thresholds in their proper domain; zero floor/band, minimum event peak, quiet hold/release, stuck enable/hold/decay; algorithm/Jerk profile and relevant smoothing/window settings; Reset Force |
| **Force Visualization** | Force color max, arrow gain/threshold, presentation floors, display cadence and dropped-force-sample diagnostics |

For PCB1.7 preserve its editable physical parameters and explicit saved values;
show both existing voltage-noise diagnostics and force-domain role thresholds
with distinct names/units where used. Never mechanically migrate a V threshold
into N: the five-channel nonlinear combination has no universal scalar factor.

For TestBoard load/reload a user-selected compact SensorParams file. Show file
name/update/hash, array/package, B/L/C/R/T routing and read-only Rb, Ctotal, VD,
c0, c1, qv, signed package gain, fit domains and correction statuses. Do not
hard-code the example path or auto-select a “latest” export. `qv_v` is a model
coefficient, not a noise estimate. Runtime noise/event settings do not overwrite
calibration. Reset Force resets measurement state, so it belongs to Algorithm.

Keep shared geometry controls in a single place. Derive or configure a
model-aware display floor (TestBoard uses imported C and abs(package gain)),
label it as presentation-only rather than calibrated uncertainty. Color/arrow/
opacity settings and cadence must not clear or numerically alter engine state.
Distinguish lost force observations from skipped Jerk render frames.

## 9. TestBoard file readiness and timing gate

Keep the original import protections, now owned by the backend:

- Validate format/schema/model, finite positive Rb/C, finite VD/c0/c1/qv,
  nonzero signed package gain for calibrated output, signs, origin and ADC span.
- Bind by physical `(array, pzt, position, ADC, input)` identity; reject duplicate
  or mismatched routing. Preserve missing packages and invalid results as
  unavailable, not zero, and calculate only compatible ready packages.
- Check electrical quality, gain status, correction/model revision, voltage/
  force/off-time domains, board instance and scan signatures. Compare relevant
  signature fields explicitly; missing compatibility evidence is unknown.
- Parse/validate the complete new file before atomically replacing accepted
  state. A failed import retains previous validated configuration. File changes
  at the same path require explicit reload and a new configuration generation.
- Never add legacy gains, reverse-polarity signs or baseline subtraction on top
  of the already imported TestBoard coefficients/polarities. Null sensitivity
  must not fall back to the PCB d33 or CapTest's provisional display gain.

Production TestBoard streaming currently exposes aggregate footer timing, while
CapTest records route connection/release timestamps. The required compatibility
phase must audit manual/Auto-1 engines, repeated reads, Vmid parking and ADS7953
pipeline timing against the calibrated sequence. Only proven compatible modes
enable calibrated output.

Prefer opt-in versioned per-route connection/release telemetry if production
timing cannot otherwise reproduce Tc/Toff. Define capability negotiation, exact
records, clock rollover and loss/session identity before coordinated firmware/
host changes. Keep the existing frame path usable by existing clients. A
verified schedule-derived alternative needs documented error bounds and hardware
validation; average sample time alone is insufficient. Store the timing evidence
for reload. Old insufficient captures remain viewable but cannot claim compatible
TestBoard force. A new CapTest-firmware acquisition mode is not implied by a
calibration file picker.

## 10. adc_gui and sub-app migration

| Current surface | Required adjustment |
| --- | --- |
| `adc_gui.py`, `gui/__init__.py` | Compose shared engine sessions/services and lifecycle only; keep business equations out of the main window |
| `gui/signal_integration_panel.py` | Replace force construction/settings dictionaries with engine config/adapters; use engine Jerk/normal/shear/residual outputs; build three settings groups and Shear reference control |
| `data_processing/binary_processor.py` and board routing | Feed typed source observations once; retain an absolute-voltage/raw-count branch for TestBoard before incompatible display conditioning |
| `data_processing/force_block_worker.py` | Become an off-GUI-thread engine worker; snapshot config/timing/IDs and propagate typed results/errors; no force equations |
| `data_processing/pressure_force_display.py` | Become a presentation adapter to engine force/layer outputs; remove duplicate physical integration, normal/shear and reset policy |
| `data_processing/pzt_force_calculation.py` | Move pure math/policy into package; temporary import adapters only during migration, then remove obsolete code |
| `data_processing/shear_detector.py`, `normal_force_calculator.py` | Replace with engine imports/adapters; no independent copies of either shear mode or normal sum |
| `data_processing/adc_mux_timing.py`, `pzt_timing_context.py` | Move PZT timing math to PCB backend; retain thin app adapters for acquisition/status consumers |
| `data_processing/adc_plotting.py`, ghost/blip conditioning | Own UI baseline controls/source evidence; declare prior conditioning; delegate PZT numerical transforms where shared; avoid accidental double centering/despiking |
| `gui/pressure_map_widget.py`, pressure-map generators | Render typed engine normal/shear/residuals and layer results; preserve geometry, layer cancellation, boundaries, array composition and palette behavior |
| `gui/analysis_panel.py`, `data_processing/analysis_workbench.py` | Replace offline PZT/Jerk/normal/shear calculation branches with batch replay of the same engine; align gap/warmup/profile semantics and metadata |
| `constants/pzt_force.py` and settings/export helpers | Move numerical profiles/constants into engine; app constants retain UI limits/style; migrate existing keys and write engine provenance |
| TouchID `core/piezo_engine` / stream adapters | Replace private engine implementation with this package; retain model/window adaptation, named channels and requested-output optimization |
| `CapTest/captest/force_model.py`, force session/display/replay | Delegate forward predictor, leakage, charge/force accumulation to shared backend/core; keep acquisition, calibration wizard, recording/export ownership in CapTest |

TouchID is currently on another branch: prepare/review that consumer migration
when integrated, without importing the whole app as a dependency. Until then,
validate with the pinned branch fixtures and a standalone consumer adapter test.
CapTest remains the parameter measurement/JSON producer; avoid an engine-to-
CapTest dependency or duplicate implementations. Move any required pure fitting
helpers with stable adapters, while calibration workflows/UI stay in CapTest.

Deprecate old wrappers after all live/offline/export/sub-app import sites migrate.
Use an import/call-site audit so no dormant second force or Jerk calculation
survives accidentally. Update user/architecture docs and dependency/launch steps.

## 11. Lifecycle, persistence and reproducibility

Use a versioned normalized configuration with calculation, algorithm (including
shear mode and Jerk profile), and separate visualization settings. Keep the
existing Pressure Map save/load workflow; centralize migration and also read the
Analysis settings/model-bundle representations.

- Preserve explicit saved Cpzt/d33/units and old single-Cpzt migrations. Keep
  each board's values when switching boards; select source defaults only for
  missing values/new profiles. Record the algorithm-version change on legacy
  settings instead of claiming unchanged Pressure Map outputs.
- Store accepted calibration snapshot/hash, source path/metadata, board/routing,
  exact board backend version, timing source, conditioning, engine/algorithm versions and selected shear
  mode. A source path alone is insufficient for replaced-in-place companions.
- Changed/missing source files must be surfaced; retain the accepted snapshot
  for inspection/replay, not silent live activation of an unresolved revision.
- On calculation/policy/shear/routing changes, validate before committing,
  drain obsolete batches, create a new generation, reset affected processed
  outputs/layers and reject late results from old generations. Preserve raw
  predictor state only where the explicitly documented operation allows it.
- On drops, restart, invalid timing, missing routes or pauses, break linkage and
  start/report a new relative-force segment. Visibility changes must not reset a
  shared session still used by another consumer. Pause only when no subscribed
  consumer requires processing; resume with an explicit discontinuity if data
  were not processed.
- Time Series zero is independent of TestBoard calibrated VD and the PCB
  reference expanding median. Reset Force establishes the engine's documented
  measurement reference; changing a plot baseline must not silently rewrite
  calibration or contradict another consumer's session state.
- Display Array selection is presentation-only. Maintain independent package/
  array identities and do not mix same-numbered packages across arrays.
- Exports/replay retain sample/timing evidence, config/calibration snapshot,
  raw and processed output identity, and zero/gap events. Same observations and
  config must reproduce both raw and conditioned results regardless of batching.

## 12. Implementation sequence

1. **Pin references and characterize.** Freeze the PCB branch commit, local
   CapTest forward math/schema and existing display/layer behavior. Inventory all
   live/offline/export/sub-app force/Jerk calculation/import sites.
   Measure both boards' maximum-rate workloads and define throughput, latency,
   session-duration and resource budgets, including all active sensor groups.
2. **Specify/package the engine.** Finalize typed contracts, units, board registry,
   configuration/profiles, sample alignment and dependency/launch integration.
   Create the merged integration layout and explicit per-board `v1` packages;
   define version selection, compatibility and historical replay migration.
   Specify the selected all-pairs center-relative rule, including signed removal,
   zero readings, sign crossings and smoothing, before implementing the stages.
   Specify array layouts, batch limits, compiled causal kernels and worker/result
   ownership, and record the performance benchmark profiles.
3. **Extract PCB1.7 reference.** Place shared stages and PCB electrical/timing
   backend in the proposed folders; prove reference output and chunk parity
   before adding the new shear mode. Preserve actual timing/profile inputs.
4. **Extract TestBoard forward model.** Add schemas 1/2/3 reader, route/correction/
   gain readiness and raw dQ/dF; migrate CapTest callers without a second equation.
5. **Complete TestBoard timing compatibility.** Implement the audited production
   input/timing path and any paired protocol changes plus recording support.
6. **Add common center-reference shear.** Implement settings/result schema and
   full Normal residual handling, with the exact user example and sign/axis tests.
7. **Migrate adc_gui Jerk/Force and Analysis.** Replace calculations through thin
   adapters, preserve presentation functionality, migrate settings/provenance and
   ensure shared-session/reset behavior is explicit.
8. **Migrate/validate TouchID and remaining consumers.** Replace branch-private
   imports, preserve bundle configuration and absence of unused force output;
   remove obsolete numerical implementations after the call-site audit.
9. **Validate and document.** Hardware timing/known-load validation, live/replay
   equivalence, sustained full-rate throughput/latency/resource benchmarks,
   dependency/install instructions, release notes and final cleanup.

Each phase must remain independently reviewable. This document does not authorize
starting implementation or merging either source branch.

## 13. Verification and acceptance

This update changes only the plan. During implementation use the targeted-test-
selector skill and focused tests for each slice; do not rely only on GUI checks.

Required numerical/package tests:

- PCB1.7 raw recurrence and full zero-reference normal/shear/Jerk outputs match
  pinned source fixtures at the same config, conditioning and timing. Retain the
  reference's chunk-equivalence tests, first-sample and warmup behavior.
- TestBoard predictor, applied leakage (none/lambda/tau/current), included bias
  OR signed charge rate, dQ, per-route dF and raw package force match current
  CapTest on the same recorded observations and calibration. Include an
  independent hand calculation rather than only wrappers calling shared code.
- Backend-specific ADC denominators, no extra dt, signs applied once, no second
  RC conversion, route/array mapping, clipping/range validity and gaps.
- Both shear modes: exact `10,5,3 -> residual 8,5,1; shear magnitude 2;
  Normal 14`, ordinary zero-relative fixtures, mirrors/negative values, equal-
  center and same-side cases, mixed-sign center-relative extraction (no fallback),
  zero endpoints, allowed residual sign crossings, both axes, threshold boundaries,
  smoothing and correct center counted once. Include `L=-1,C=5,R=10` giving
  shear magnitude 5 and residual `4,5,5`, not the zero-relative magnitude 1.
  Assert raw sum 18 and processed Normal 14 remain distinct in the original
  positive example.
- No unchanged sum-of-inputs shortcut in center-reference normal calculation.
  Normal/centroid/spatial consumers use the returned normal residual.
- Independent role thresholds, event tails, quiet-held press, re-arm, release,
  stuck decay and raw/no-event profile; distinguish reset from electrical gap.
- Whole-file/random-chunk/single-observation runs agree; selecting outputs does
  not change retained state. All consumers using identical profile/config/input
  agree on raw dF, accumulated force, Normal/Shear and Jerk.
- The package imports without PyQt, serial ports, adc_gui modules, CapTest GUI,
  TouchID/model runtimes or working-directory path hacks. New backend tests can
  register a small fake backend without editing shared decomposition.
- Board versions can coexist and are selected explicitly. Adding a newer version
  does not change `v1` fixtures or recorded replay; unsupported versions and
  incompatible calibration are rejected, and missing-version migration follows
  the documented compatibility rule. Jerk and force stages import through the
  merged integration package with no duplicate Jerk implementation left behind.
- Batch/array kernels match scalar reference calculations for both boards,
  including gaps/resets within a batch, varied chunk sizes, smoothing boundaries,
  both shear modes and event transitions. No optimization drops samples, repeats
  configuration/JSON work per observation or changes prescribed numerical order.

Required integration tests:

- Three groups/Shear reference UI, units, board-dependent contents, profile and
  legacy settings migration, independent board values and config round trip.
- SensorParams schemas 1/2/3, null/provisional gains, partial coverage, bad signs/
  nonfinite values, mismatched/duplicate routes, stale/signature/domain/model
  conflicts and replaced/missing files; invalid calibrated outputs stay absent.
- Same-path reload is atomic; old worker generations cannot repaint stale force;
  drops/pauses/routing/array changes and subscriber visibility preserve lifecycle.
- Pure visualization edits do not reset/change force; source conditioning runs
  exactly once. Jerk shape reuse and LIFO load/unload cancellation remain correct.
- Analysis gaps and replay profiles, TouchID model config/shear-mode compatibility,
  explicit `compute_force=False` absence, metadata/archive/timing round trip.
- Any transport change covers capability negotiation, old-frame compatibility,
  timing rollover and missing/reordered packets with paired firmware/host tests.
- Replay and live-load benchmarks demonstrate the documented throughput margin,
  p95/p99 compute and end-to-end latency budgets, bounded backlog, and zero
  engine-caused input drops at the supported maximum workload. Include concurrent
  displays/Analysis/sub-app consumers, responsive GUI, cold versus warm kernels,
  and long-session memory growth. Record hardware/configuration with results;
  do not infer real-time readiness from a single short offline speed test.

Start from existing force, normal/shear, Pressure Map, worker, Analysis, timing,
archive/export and CapTest model tests; move pure numerical cases into the
package and leave consumer integration tests in their apps. Use the prior
comparison's test results as historical evidence, not proof of new behavior.

Manual acceptance must demonstrate both boards, the selected center-reference
example, known-load/held/release sequences, raw-versus-conditioned readouts,
logic-analyzer or equivalent validation of TestBoard visit timing, both arrays,
reload/export replay, and multiple consumers sharing the engine at supported
high acquisition rates. Record which timing/force/performance validations require
hardware and any remaining unsupported modes.

Completion means one engine owns all named numerical calculations, both initial
backends work with validated inputs, each app consumes its API, both shear modes
produce the specified residual/normal values, and obsolete duplicate calculations
are removed. Sustained real-time calculation must meet the declared throughput,
latency and resource budgets without silent data loss. A folder, file picker or
set of forwarding wrappers alone is not completion of this refactor.
