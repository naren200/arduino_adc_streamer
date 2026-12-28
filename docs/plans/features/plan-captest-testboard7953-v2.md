# CapTest TestBoard_7953 v2 measurement plan

> **Naming, 2026-11-24:** the disconnected interval is `T_l` (`Lag_l`, `T_CS,l`); it was `T_e` (`Lag_e`, `T_CS,e`) when this plan was written, and the plan text has been renamed. Timing additions of the same date (configuration-specific `delta_mux`, `capv2timing`, batch check, 95 % fit window, per-channel loaded parameters, Vmid rejection, identifiability over `T_m` and `T_l`) are described in `docs/architecture/firmware/TESTBOARD_7953_CAPTEST.md` and `CapTest/README.md`.

Status: Implemented 2026-11-23 (engine v2, firmware 1.11.0 `capv2`, CapTest **V2 Fit** tab).

Firmware:

- The user flashed 1.11.0 on 2026-11-23.
- 1.12.0 adds `capv2timing`, the CCR report and the batch duration. The user flashed it (confirmed 2026-12-04); the board runs 1.12.0.

Hardware: the 2026-11-24 session ran on A1:0 and A1:2 (R_l 1 GΩ, R_m 1 MΩ). Both were `ACCEPTED`, with RMS 1.45 and 0.95 LSB under model revision 2. Qualification across all four ADCs (step 5) is still open.

> **Model revision 2 (2026-11-24), which supersedes the constant-`C_d` text below:**
>
> - `C_d` depends on voltage: `C_d(V) = C_d0 * (1 + k_cd * (V_ref - V_t))`, with `V_ref` = 1.25 V, evaluated at the sensor voltage `V_t` before reconnection. `C_tot`, `gamma` and the connected decay use `C_d(V_t)` (`MODEL_REVISION = testboard7953-v2-redistribution-rc-2`). Revision-1 files are obsolete under the no-compatibility decision (follow-on plan, section 8.5); the rev-1 compatibility code was removed in that plan's slice 0.
> - The fit has three parameters per route: `C_pz`, `C_d0` and `k_cd`. `k_cd` is fitted with `C_d0`, or fixed (entered, loaded, or off for constant `C_d`). A shared-`C_d` test per ADC (`fit_shared_cd`) checks whether `C_d0` and `k_cd` are common to an ADC's channels.
> - Identifiability is judged on the full Jacobian (`C_pz`, `C_d0`, `k_cd`). Variation in `T_m` or `T_l` separates `C_pz` from `C_d0`. `k_cd` additionally needs transitions over a sufficient span of `V_t`, which the start-up transient from about 0 V provides. A standard error of `k_cd` above `max_k_se_per_v` (default 0.25 /V) is `UNDERDETERMINED`.
> - The `log(a_k)` initializer in "Fitting both capacitances" holds only for constant `C_d`. Under revision 2 it is evaluated at a representative `V_t` and serves only as a starting point.
> - `C_d(V) <= 0` is mathematically invalid. For force use, a record must have `C_d > 0` over the whole ADC span; see the follow-on plan, section 2.5.
> - The fitted voltage range (`v_fit_range_v`), the electrical acquisition times, and the other metadata in the follow-on plan, section 8.2, are implemented in the parameter schema (`captest-7953-v2-params-2`).
>
> **Follow-on phase, proposed 2026-12-03:** [V2 force calculation, shared Force Calibration, and Force Display method selection](plan-captest-v2-force-display.md) adds a force term to this voltage model, inverts it into a charge-equivalent stream, and lets the common Force Calibration (d33_eff, drift, polarity) and Force Display tabs run with either V1 or V2.
>
> Effect on this plan:
>
> - The "no force" statements below apply to this tab only.
> - The `V_inf` fitted here is a fit-time quantity only. Force uses a `V_inf` measured in the start-up phase of each force run, at that run's scan timing. Force starts only once `V_inf` is stable.
> - The tab is retitled **V2 Fit** (approved). The module, the results folder and the file formats keep the `v2_test` name.
> - Every fit, refit or apply revision also merges the route into an automatic `v2_params_<instance>_latest.json`, used by **Use latest measurements**.
> - (2026-12-04) Every session, record and parameter file records the printed label of the array on each flex connector, and a fit is bound to (connector, label); see the follow-on plan, section 8.4.
> - (2026-12-04) No backward compatibility: sessions and records move to `captest-7953-v2-session-2` and `captest-7953-v2-record-2` (schema 2), and parameter files to `captest-7953-v2-params-2`. The `-1` files are obsolete: they are kept on disk and refused. The rev-1 (`k_cd = 0`) and `T_e`/`lag_e_ns` loading paths are removed, and the measurements are repeated (follow-on plan, section 8.5, which lists every format with its readers and writers).
> - (2026-12-04) Fits are kept in branches per (connector, array label). Changing a label never discards the other branch; returning an array to the same connector recovers its fits, subject to compatibility checks (follow-on plan, section 8.4).
> - A route is usable for force only with status exactly `ACCEPTED`.
>
> **Revision 3 (2026-12-04, user request; proposal 1 implemented 2026-12-07).** Proposal 1 (Q17) is implemented in slice 7 of the follow-on force plan; proposal 2 is decided; proposal 3 Phase A is implemented as slice 12 of that plan (simulator-tested), and Phase B waits for a user decision.
>
> 1. **Clipped-mean baselines in the fit.** `V_inf`, `V_vmid` and the two settling windows currently use medians (`v2_test._settling` and `_baseline`). Replace them with the clipped mean of the follow-on plan, section 3: median `m`, spread `s = max(1.4826·MAD, 0.5 LSB)`, drop samples with `abs(v - m) > 5s`, mean of the rest, standard error by the existing moving-block bootstrap of the same statistic, and the dropped count recorded.
>    - **Why.** A median of quantized codes is wrong by up to 0.5 LSB whenever the true level lies between codes (simulation: −0.30 LSB every time for a level 0.3 LSB above a code). The plain mean resolves fractions of a code but moves 0.2 LSB with 1 % of +20 LSB spikes. The clipped mean stayed within 0.03 LSB in both cases. The main gain is one estimator for the fit and the force start-up; the effect on fitted values is small (next item).
>    - **Settling windows.** The tail has 2 × 64 samples. A window with more than 2 % dropped, here more than one sample, is `NOT_SETTLED` with reason `spikes`. The thresholds (`max(3 LSB, 3·SE)`) are unchanged.
>    - **Unchanged.** Combining per-record values into `v_inf_refs` and `v_vmid_ref` keeps the median: those are continuous estimates, not codes, and the median guards against one bad record.
>    - **One implementation.** The function lives in the engine and serves both this fit and the force start-up, with tests on quantized levels and spikes.
>    - **Revisions.** This is a new analysis revision. Earlier sessions are obsolete for parameters (follow-on plan, section 8.5).
>    - **Evidence (2026-12-04).** Offline refit of the five hardware sessions that reached `ACCEPTED` (2026-11-24 175024; 2026-11-25 094412, 095100, 100832 and 104847; 13 route fits on ADC 1). Each was refitted with the saved fit configuration, once with the current median code and once with the clipped mean replacing the medians in `_settling` and `_baseline`. Nothing was saved. The median run reproduced the saved values (for example A1:0 in 175024: 105.07 pF, 6.683 pF, 0.651 /V, 1.453 LSB).
>      - `V_inf` per record moved by −0.30 to +0.08 LSB on average per route, and by up to 1.0 LSB in single records.
>      - Fitted values changed by at most 0.17 % (`C_d0`), 0.12 % (`C_pz`) and 0.003 /V (`k_cd`). RMS changed by at most 0.02 LSB. Every status stayed `ACCEPTED`. One record that was not settled became settled (104847 A1:0, 27 → 28 records).
>      - Conclusion: the fit is insensitive to the baseline estimator at this level, because most of its information comes from transitions far from `V_inf`. The change is still worth making for consistency with the force start-up, where the baseline error integrates.
> 2. **Array moved to another connector (decided by the user).** It needs a new fit. Each connector feeds different ADCs, with different resistors and parasitics, and sensors are not yet consistent between arrays. Fits are bound to (connector, array label).
> 3. **Per-ADC `C_d(V)`: evaluation first, no model change yet.**
>    - **Observation (user, 2026-12-04).** Three sensors fitted on one ADC gave the same `C_d(V)`. The saved sessions agree. On ADC 1, over A1:0, A1:1 and A1:2, five sessions on 2026-11-24 and 2026-11-25, and `R_l` settings of 1, 6 and 10 GΩ, `C_d0` was 6.44–6.69 pF and `k_cd` 0.645–0.683 /V, while `C_pz` ranged from 102 to 236 pF. In 175024 the shared fit gave 6.60 pF and 0.663 /V, `SHARED_CONSISTENT`. So far this is one ADC and one array.
>    - **Physical reason.** `C_d` is on the drain side of the MUX: the ADC input, the MUX output and the board. The flex traces are before the MUX, on the sensor side. So `C_d` should belong to the ADC, apart from small per-input MUX differences.
>    - **Phase A, evidence.** Add an **ADC `C_d` survey** (format `captest-7953-v2-cd-survey-1`): fit every valid route of one ADC individually, then run `fit_shared_cd`. Append the result to `Results/<board>/v2_test/v2_cd_survey_<instance>.json`: ADC, connector, array labels, date, firmware, SPI and timing settings, per-route and shared `C_d0` and `k_cd` with standard errors, RMS and the verdict. A comparison view lists the surveys per ADC. Run it on all four ADCs, with at least two different arrays per connector, and on more than one day.
>    - **Proposed criterion for Phase B** (to be confirmed after testing). For each ADC: every survey is `SHARED_CONSISTENT`, and the shared values agree across arrays and days within max(3 %, 2 combined SE) for `C_d0` and ±0.05 /V for `k_cd`.
>    - **Phase B, only after a user decision.** Store one `C_d(V)` record per ADC, from the pooled surveys. Route fits then fit `C_pz` only, with `C_d` fixed from the ADC record, which needs fewer conditions per route and identifies `C_pz` better. Each route record then carries `c_d_source = "adc"`, a reference to the ADC record, and the ADC record's uncertainty. The force path reads `C_d` from the route record either way, so force code does not change.

Date: 2026-11-23.

Revision: Independent connected/disconnected lags, datasheet SCLK edge reference, and measurement comparisons at new timing settings using fitted parameters.

Scope: TestBoard_7953 at rest, the CapTest **V2 Fit** tab, and a new voltage prediction model in the shared engine.

Implement a separate v2 measurement workflow that alternates one sensor channel with vmid, measures its settled baseline, and jointly fits sensor-side and drain-side capacitance across sampling settings. Finish every condition and repeat for one sensor channel before selecting another sensor channel. This phase predicts voltage and evaluates the model with the sensor unloaded; it does not calculate force (force is the follow-on plan linked above).

Here, v2 identifies the electrical model and test workflow. It does not introduce a new physical board identity or rename the firmware. Existing TestBoard_7953 v1 models, files, defaults, and workflows retain their behavior.

## Existing implementation and reuse

The repository already provides useful acquisition and application components:

| Existing component | Use in v2 |
| --- | --- |
| `pzt-force-engine/src/pzt_force_engine/boards/testboard_7953/v1/` | Reference for units, validation, and voltage conversion. Add a sibling `v2/`; copy applicable helpers without editing v1 calculations. |
| `CapTest/captest/scope_test.py` and `scope_test_panel.py` | Reuse planning, worker, cancellation, SPI restoration, raw storage, and plot workspace patterns. Scope mode 2 commands sensor/vmid alternately and measures a settled tail, but its common gap does not provide independent v2 lags. |
| `CapTest/captest/boards/testboard_7953.py` | Reuse route selection and the resolved board bias-resistor table. |
| `CapTest/captest/protocol.py`, `client.py`, and `sim.py` | Reuse packet decoding, real SPI divider calculations, timestamps, and simulation infrastructure. |
| `Arduino_Sketches/TestBoard_7953_CapTest/` | Add a dedicated acquisition capability with independent connected/disconnected lags and complete transient recording. Preserve existing commands. |

Current CapTest firmware declares version `1.10.0`. `capscope` supports alternating startup samples and a settled tail, but leaves the intermediate settling frames unrecorded. Its bounded packet contains at most 2048 sample frames plus the two leading pipeline frames. A v2 plot must distinguish recorded samples from unrecorded settling time.

The existing alternating capacitance fit uses effective `C_share`, curvature, and cycle-charge terms. Its exported values are not interchangeable with the physical `C_d` and `C_pz` defined here. Existing v1 SensorParams explicitly require the v1 backend and capacitance-proxy model. Do not load them as v2 calibration by relabeling fields.

## Electrical definitions and prediction

Use SI units inside the engine: seconds, ohms, farads, and volts. Display capacitance in pF, resistance in MΩ or GΩ, and time in µs where convenient.

| Symbol | Definition and source |
| --- | --- |
| `T_CS,l` | CS-fall-to-CS-fall period from a sensor acquisition to the intervening vmid acquisition. Its adjustable wait is `Lag_l`. |
| `T_CS,m` | CS-fall-to-CS-fall period from that vmid acquisition to the next sensor acquisition. Its adjustable wait is `Lag_m`. |
| `T_SCLK` | One SCLK period, `1 / f_SPI_actual`. |
| `delta_mux` | Time from CS falling to the second SCLK falling edge of the frame that selects the sensor. This is the datasheet MUX selection event; see the reference-point explanation below. |
| `Lag_l` | Nonnegative added wait while the sensor is disconnected and the MUX is parked on vmid; independent of `Lag_m`. Zero means no added wait beyond the mandatory frame timing. |
| `Lag_m` | Nonnegative added wait while the sensor is connected, before its acquisition; independent of `Lag_l`. |
| `T_l_lag`, `T_m_lag` | User-facing names for `Lag_l` and `Lag_m`, respectively. These are the same two added waits, not additional timing terms. |
| `T_l` | Disconnected interval under the requested model: sensor-acquisition CS fall to the next sensor selection, `T_CS,l + delta_mux`. |
| `T_m` | Connected interval: that sensor selection to the next sensor acquisition, `T_CS,m - delta_mux`. |
| `C_pz` | Sensor capacitance including parasitics on the MUX input side; fitted, loaded, or entered by the user. |
| `C_d` | MUX drain capacitance including parasitics on the output side; fitted, loaded, or entered by the user. |
| `C_tot` | `C_pz + C_d`. |
| `gamma` | Charge redistribution factor, `C_pz / C_tot`. |
| `R_l` | User-applied sensor leakage resistance; default `10e9 Ω` (10 GΩ), fixed during fitting. |
| `R_m` | Bias resistance resolved from board configuration for the selected ADC/MUX and channel, including configured overrides. |
| `R_eff` | Parallel resistance, `R_l*R_m / (R_l + R_m)`. |
| `V_inf` | Median sensor-channel voltage after settling under the same sensor/vmid alternation and timing condition, with no pressure applied. |
| `V_vmid` | Measured median voltage of channel 15. Store separately from `V_inf`. |
| `V_t` | ADC-measured sensor voltage at sample index `t`. |
| `V_next` | Prediction for the next sample of the same sensor, at index `t+1`; this skips the intervening vmid sample. |

Implement the requested model with explicit denominator parentheses:

```text
Exp_Rl   = exp(-T_l / (R_l * C_pz))
Exp_Reff = exp(-T_m / (R_eff * C_tot))
a        = gamma * Exp_Rl * Exp_Reff

V_next = a * V_t + V_inf * (1 - a)
       = V_inf - a * (V_inf - V_t)
```

`V_vmid` is a measured reference and reset-quality check; it does not replace `V_inf` in this equation. Measure `V_inf` separately for every timing condition and repeat. Use shared capacitances for a sensor across conditions, without forcing their measured baselines to be equal.

Require finite positive `C_pz`, `C_d`, `R_l`, and `R_m`; finite voltages; nonnegative `T_l`; and positive `T_m`. For these values, `0 < gamma < 1` and `0 < a < 1`, so the prediction approaches `V_inf` monotonically from either side. Evaluate extreme exponents without overflow and report numerical underflow if it removes parameter sensitivity.

## Timing contract and validation

The ADS7953 datasheet, SLAS605C, section 8.1 (page 28) and section 8.4.1 (page 29), specifies the **second falling edge of SCLK** for MUX channel selection. Figures 1 and 2 on page 18 show the clock-edge reference. This establishes which edge to use; it does not mean two full SCLK periods measured from the first rising edge.

The source of the existing `1.5 / f_SPI` is `CapTest/captest/capfit.py`, in `analyze_burst()` and `analyze_vinf()`. It is added to the CS-to-first-rising-edge delay. For mode 0 and a 50% duty cycle, the first rising edge is time zero for clock counting, the first falling edge is at `0.5*T_SCLK`, and the second falling edge is at `1.5*T_SCLK`. Therefore:

```text
delta_mux = t_CS_to_first_rising + T_SCLK + t_SCLK_high
          = t_CS_to_first_rising + 1.5*T_SCLK  # 50% duty cycle
```

The firmware configures `SPI_MODE0`. Thus the older 1.5-period term and the datasheet's second falling edge are consistent when they use that reference point. A CS-to-switch shorthand of `2*T_SCLK` is exact only when CS-to-first-rising is half a period with a 50% duty cycle. Use the actual edge delay and duty cycle; do not apply a half-cycle correction twice. The v2 switch event is definitively the second falling edge, with scope checks verifying that the implementation follows the specified timing.

Use separate frame periods throughout. Let `A` be the CS fall acquiring sensor sample `V_t`, `B` the next CS fall acquiring vmid, and `C` the next CS fall acquiring sensor sample `V_next`. In the frame beginning at `B`, the MUX selects the sensor at `B + delta_mux`:

```text
T_CS,l   = B - A = T_CS,l_base + Lag_l
T_CS,m   = C - B = T_CS,m_base + Lag_m
T_l      = (B + delta_mux) - A = T_CS,l + delta_mux
T_m      = C - (B + delta_mux) = T_CS,m - delta_mux
T_sensor = C - A = T_l + T_m = T_CS,l + T_CS,m
```

Apply `Lag_l` in the CS-high wait after the frame beginning at `A`, once the MUX has selected vmid. Apply `Lag_m` in the wait after the frame beginning at `B`, once the MUX has selected the sensor. These waits must extend only their respective intervals. Select the lag from the actual MUX state after the frame's second falling edge, tracking the one-frame command pipeline; neither the just-transmitted command nor the returned sample tag alone identifies that state.

For the production-style preset, keep `Lag_l = 0` and vary `Lag_m`: vmid keeps its short mandatory frame while the sensor connection is extended. With both lags zero and matching base timing, `T_CS,l = T_CS,m`; if overhead makes the acquired periods differ, retain the measured values. The general case must never assume equal CS periods. The original shorthand `T_l = T_CS + 2*T_SCLK`, `T_m = T_CS - 2*T_SCLK` is a special case with equal periods and that CS-to-edge delay.

Do not put `T_sensor`, the whole sweep duration, or an added lag alone into either exponent. Derive the times from acquisition settings and the actual frame schedule. Retain the requested clock, divider, actual clock, both requested lags, CS-to-first-clock timing, duty cycle, measured CS timestamps, and switch-edge convention in every run.

The existing SPI implementation quantizes requests using a 240 MHz divider. Reuse `protocol.actual_spi_hz()` and `spi_command_hz()`. Derive both CS periods from frame timestamps after correcting the documented timestamp-to-edge offset. Hardware overhead makes `16/f_SPI + mandatory_guard + Lag_l_or_m` only a planning estimate. Define the v2 lag fields as added waits beyond the mandatory guard, and explicitly translate legacy total-gap settings when importing them. Do not use Scope Test's fixed overhead estimate as measured timing. Store per-transition values rather than substituting a whole-run median when jitter is material.

Validate ADS7953 minimum acquisition time and frame period independently of this model. Preserve firmware limits: frame period at least 1 µs, the current 325 ns acquisition check, SPI no faster than 20 MHz, and bounded interrupt-masked acquisition. `T_m > 0` alone does not prove valid ADC acquisition.

## Measurements for each sensor channel

Run this ordering in a background worker:

```text
for sensor channel in selected routes:
    resolve R_m and channel parameter choices
    for sampling condition in the approved timing matrix:
        for repeat in requested repeats:
            condition sensor history while parked on vmid
            measure the vmid baseline before the transient
            start sensor, vmid, sensor, vmid, ...
            record the complete settling transient and a stable tail
            validate and save raw evidence
    fit and plot this channel across its valid conditions
    save its result before proceeding to the next sensor channel
park converters on vmid and restore the prior SPI settings
```

The same sensor route remains selected for the entire condition matrix and all repeats. The intervening selection of vmid is mandatory. There is exactly one vmid frame between sensor samples, with no other sensor channels scanned. Disable the old alternating method's long/short-cycle modulation for these runs; use one fixed condition per transient. Other ADCs stay parked.

### Rest and starting state

Tell the user to leave the sensor unloaded and untouched throughout the run. Parking vmid resets the drain but does not directly force the disconnected sensor to vmid. Allow a configurable sensor rest interval distinct from drain warmup, and record its duration and the previous channel history. With `R_l = 10 GΩ` and `C_pz = 100 pF`, the sensor leakage time constant is 1 s; a short drain warmup does not establish a repeatable sensor voltage.

Use a preliminary acquisition to choose sufficient rest and transient length. Repeat after additional rest if the startup span is too small to identify decay. A trace already at `V_inf` is valid baseline evidence but cannot identify both capacitances. Do not introduce pressure or require an assumed zero sensor voltage to create the transient.

### Baselines and settling

Measure `V_vmid` from a stable pre-switch vmid group and retain all intervening vmid values during alternation. Measure `V_inf` from a stable sensor tail under the same alternating sequence. Save sample count, median, spread, and drift for both baselines. Check vmid reset against the measured reference, not nominal 1.25 V.

Use configurable, noise-aware settling thresholds with recorded defaults. A proposed initial rule requires at least 64 sensor samples in each of two adjacent tail windows, median difference below `max(3 LSB, 3*SE_difference)`, and an equivalent bound on fitted tail drift over a window. Estimate median uncertainty with block resampling when samples are correlated. Measure a separate vmid stability statistic over matching windows. Extend the acquisition until these checks pass or a configured time/sample limit is reached; reaching the limit is `NOT_SETTLED`, not a successful `V_inf` measurement.

Reserve the settled tail for baseline estimation; define the transient fit window independently so thousands of nearly constant tail samples do not hide transient error. Save all data, including excluded windows and the reasons for exclusion.

### SPI and independent lag matrix

Start with the following proposed matrix, then adapt it using the pilot transient and supported timing limits:

At each requested SPI rate of 5, 10, and 20 MHz, support the following scenario families. All listed lags are extra time above mandatory valid frame timing:

| Scenario | `Lag_m` values | `Lag_l` values | Purpose |
| --- | --- | --- | --- |
| Production-style connected sweep | 0, 2, 10, 50 µs | Fixed at 0 | Vary `T_m` with a short vmid interval. |
| Disconnected sweep | Fixed at a valid selected value, initially 2 µs | 0, 2, 10, 50 µs | Vary `T_l` while holding `T_m` approximately fixed. |
| Symmetric reference | 0, 2, 10, 50 µs | Equal to `Lag_m` | Compare with the previous equal-gap scenario. |
| Custom pairs or grid | User-selected values | Independently selected values | Test arbitrary timing combinations, including longer vmid parking. |

Default to the production-style sweep with three repeats per valid cell, adjustable by the user. Offer the other scenario families explicitly; do not automatically run every possible Cartesian product. Deduplicate identical `(actual_SPI, Lag_m, Lag_l)` cells. The worker completes every selected scenario and repeat on the current sensor. Preview both actual CS periods and expected `T_l`/`T_m`, reject invalid cells before starting, and recalculate timings from acquired timestamps afterward. Add intermediate `Lag_m` values if long connections settle before enough transient samples are available. Extend either lag range only when acquisition and cancellation limits permit it. Zero added lag must still satisfy mandatory CS-high time and the ADC acquisition limit; reject unsupported zero-lag/clock combinations or show the required minimum guard explicitly.

Changing `Lag_m` isolates connected decay; changing `Lag_l` isolates the requested disconnected leakage factor; changing SPI changes the switch-edge delay and base periods. Include multiple distinct actual `T_m` values with measurable decay contrast. Match conditions using measured times, since software overhead can prevent nominally equal settings from producing exactly equal intervals. Because leakage through 10 GΩ may be negligible over microseconds, retain `R_l` as an applied input and report sensitivity. At 100 pF its time constant is 1 s, so probing that term may require millisecond-to-second `Lag_l` values. Such long waits need cooperative cancellation, wrap-safe timestamps, and vmid holding without extra unreported sensor visits; a null effect in a short-lag sweep does not establish leakage resistance.

## Acquisition reuse and firmware boundary

Add an explicit, capability-gated v2 acquisition command supporting `Lag_m` and `Lag_l`. Existing `capscope` has a common gap, while `capalt`'s `gap_long_ns` stretches the connected phase only on alternating cycles. Neither interface expresses two independent, fixed state-based lags for every cycle. Reuse their low-level frame execution and Scope analysis patterns, but keep the existing command semantics intact. Use mode 0 or a captured park group for the initial vmid baseline. Decode by returned channel tags and pipeline position: the first two startup frames are vmid results, not sensor observations. Preserve their actual acquisition timestamps.

The new command/request must carry both lag values and return their applied values along with actual timing telemetry. Precompute connected and disconnected frame contexts and select them by pipeline-aware MUX state. Use one fixed `(Lag_m, Lag_l)` pair per transient, including its settled baseline. Validate each phase's frame period/acquisition constraints separately, and size buffers and deadlines from the sum of the two periods. A long lag must run with interrupts enabled during the wait and allow cancellation without selecting the sensor early.

Retain the same sensor/vmid alternation, ordered timestamps and tags, a genuine pre-switch vmid group, and recorded data through the stable tail. The existing unrecorded Scope settling interval cannot supply measured points for a full startup-to-settled plot. If a complete transient exceeds a bounded packet, provide continuous buffered/chunked recording. Design USB transfer so that transport does not insert undocumented extra disconnected intervals. Any pause must be represented in actual per-transition timing or break the prediction chain. Keep interrupt-masked blocks bounded and cancellation responsive.

Implement the host codec, firmware response, simulator, replay, and tests together, with explicit capabilities and a versioned record layout. Reuse the current integrity checks and add equivalent integrity coverage for the new payload. Do not reinterpret existing `CB` burst flags or change legacy packet lengths. A board without the v2 two-lag capability may show the tab but must explain the required firmware capability before starting; do not silently replace two requested lags with one common gap.

Treat missing intermediate data as a visible gap. Never concatenate startup and tail as though they were consecutive samples, fit a one-step transition across an unrecorded gap, or draw a continuous measured trace through it. A condition without enough recorded coverage to meet the requested complete-transient behavior remains incomplete until the acquisition extension supports it.

## Fitting both capacitances

For each sensor, fit one shared positive pair `(C_pz, C_d)` to all valid timing conditions. Each condition/repeat supplies its own measured `V_inf`, `V_vmid`, actual times, and initial sensor sample. Keep `R_l` and the resolved `R_m` fixed. The user can independently choose Fit, Use entered value, or Use loaded value for either capacitance. Fixed inputs remain fixed; if both are fixed, run prediction and report RMS without optimization.

The primary objective is the ordinary RMS of one-step prediction errors over the declared transient windows:

```text
e[k,i] = V_measured[k,i+1]
         - predict(V_measured[k,i], T_l[k,i], T_m[k,i], V_inf[k])

RMS = sqrt(sum(e[k,i]^2) / N_valid_transitions)
```

Here `k` identifies a condition/repeat and `i` identifies consecutive sensor samples within an uninterrupted record. Use actual sensor samples as predecessors, never vmid. The first sensor sample has no predecessor and seeds the trace; do not include it in the one-step objective. Invalid tags, timing, clipping, resets, missing frames, and discontinuities break predecessor linkage.

Optimize positive capacitances in log space with deterministic multiple starts and physical search bounds recorded in the result. Use an explicit numerical solver dependency or a deterministic NumPy solver following current fitting patterns; do not make successful v2 fitting depend silently on whether optional SciPy happens to be installed. Select the converged solution with the lowest stated RMS and report starts that failed or reached bounds.

A useful initializer and identifiability diagnostic is:

```text
log(a_k) = log(gamma) - T_l,k/(R_l*C_pz) - T_m,k/(R_eff*C_tot)
```

A single timing setting identifies one decay coefficient, not both capacitances. When off leakage is negligible, timing variation gives approximately `log(a_k) = log(gamma) - T_m,k/(R_eff*C_tot)`: slope estimates `C_tot` and intercept estimates `gamma`, from which `C_pz = gamma*C_tot` and `C_d = (1-gamma)*C_tot`. Use this only as initialization/diagnosis; minimize voltage errors with the full requested equation. Avoid sample-ratio logarithms near the baseline, where noise dominates.

Check Jacobian rank/conditioning, parameter correlation, sensitivity to bounds and applied `R_l`, and uncertainty from resampling whole repeats and baseline windows. If the data cannot distinguish two capacitances, label the result `UNDERDETERMINED` and retain the best-fit candidate with its uncertainty; do not present it as an accepted measurement. Offer the user the existing fixed-parameter option or recommend additional timing contrast.

Report pooled RMS and per-condition RMS in volts and ADC LSB. Also report an equal-condition diagnostic and residual plots so a long or easy condition does not conceal a poor fit elsewhere. Keep the declared primary objective unchanged. Hold out a repeat or timing condition when sufficient data exist and report its prediction RMS separately.

Structured residuals indicate that the requested model may be insufficient. Flag `MODEL_MISFIT` using a recorded noise-relative threshold and residual trend check. Keep the requested model and failed evidence visible; do not silently add v1 charge-injection, curvature, leakage-current, or force corrections to improve RMS.

## Plots in the v2_test tab

Provide a combined comparison and selectable per-condition detail. Label every trace with actual SPI clock, `T_m_lag` (`Lag_m`), `T_l_lag` (`Lag_l`), `T_l`, and `T_m`. Use elapsed wall time for the x-axis, with the first sensor selection marked as the transition from the pre-switch vmid segment.

Show the following distinct information:

1. A horizontal `V_vmid` line spanning the voltage plot, at the median measured for this run, with its value and units in the legend. Retain the measured pre-switch vmid samples as acquisition evidence.
2. Measured sensor samples from startup through settling, with intervening vmid samples optionally visible.
3. One-step `V_next` predictions evaluated at the next sensor sample time.
4. A recursive predicted curve seeded at the first measured sensor sample, using only prior predictions thereafter. This makes accumulated model error visible.
5. A horizontal `V_inf` line spanning the voltage plot, at the settled sensor median measured for this run, with its value and units in the legend. Mark its baseline window and show a residual panel with RMS and quality flags.

Always show both horizontal reference lines with distinct styles, including when individual vmid sample markers are hidden. If their levels coincide, retain both legend entries and indicate their common voltage. Reference-line visibility must not depend on displaying baseline samples or uncertainty bands.

The first vmid-to-sensor voltage jump is displayed as measured data. The recurrence does not predict it without an independent initial sensor state, so the fitted line begins at the first sensor sample. Do not join the vmid baseline to that seed as a calculated transition. Mark missing data and show predictions across them only if the entire intervening frame schedule is known and explicitly propagated; never score such a span as a one-step observation.

Include a comparison of measured and fitted decay versus `T_m` and residual versus `T_m`, grouping by `T_l`. Offer the complementary comparison versus `T_l` at matched `T_m`. Distinguish excluded conditions and manually supplied parameters. Export the same plots with their run metadata.

### Measure and compare at new timing settings

After fitting a sensor, allow the user to enter any supported SPI rate, `T_l_lag`, and `T_m_lag`, including combinations not used for fitting, then choose **Measure and compare**. Reuse the fitted `C_pz` and `C_d` unchanged for that sensor, with its applied `R_l` and configured `R_m`. Freeze and identify the parameter snapshot before acquisition; changing the timing inputs does not trigger a capacitance refit.

For each new timing combination:

1. Validate the timing and resolve the actual SPI rate and both lag values.
2. Run a new unloaded measurement on the same sensor, retaining the vmid pre-switch group, sensor/vmid alternation, complete transient, and stable tail.
3. Measure `V_inf` and `V_vmid` again at that rate. Expect `V_vmid` to remain stable, but verify it instead of copying its previous value. Compare both new baselines with the prior measurements and flag unexpected shifts using the recorded noise/drift criteria; do not force them to match.
4. Derive actual `T_l` and `T_m` from the new acquisition and generate the one-step and recursive voltage predictions using the frozen capacitances and newly measured `V_inf`. Seed the recursive curve with the new first sensor sample.
5. Plot the new measured samples and predictions together with the two horizontal lines at the newly measured `V_inf` and `V_vmid`. Report comparison RMS and quality independently of the original fitting RMS.
6. Save the comparison as a new measurement record linked to the original parameter snapshot. Preserve the original fit, its training data, and its diagnostics. Only an explicit later Refit action can incorporate the new data into a new parameter revision.

Allow multiple new timing comparisons to accumulate for overlay and export. Mark a timing combination outside the fitted timing range as an extrapolation while still allowing measurement within valid hardware limits. A changed timing signature alone must not prevent this workflow. Continue to require the same physical sensor/board configuration or an explicit compatible parameter mapping. A saved model can be compared with saved raw measurements offline; generating a new measured comparison requires a board connection.

## Application structure and persistence

Add the exact tab title `v2_test` for a recognized TestBoard_7953 connection, using the existing driver capability and workspace lifecycle patterns. Show connection/capability status; disable acquisition while disconnected or another workflow owns the device. Keep saved results available for offline review. Exclude the tab from ADC124 and other board workflows.

The tab contains sensor selection, a timing matrix with separate editable `T_m_lag` (`Lag_m`) and `T_l_lag` (`Lag_l`) columns and scenario presets, repeats, rest and settling controls, default `R_l = 10 GΩ`, read-only resolved `R_m` with its source, and Fit/Entered/Loaded choices for each capacitance. There is no implicit coupling between the lag controls; the symmetric preset assigns equal values explicitly. Provide Run, Cancel, Refit, Load parameters, Apply entered parameters, and Export. Add a **Compare with fitted parameters** area with SPI rate, `T_l_lag`, `T_m_lag`, the selected parameter snapshot, and a **Measure and compare** action. Display `C_tot`, `gamma`, `R_eff`, baselines, RMS, uncertainties, and acceptance status as derived results. Refit saved raw data without reacquisition. Applying inputs rebuilds predictions and records a new analysis revision without replacing the original fitted record.

Place responsibilities in separate modules:

| Proposed location | Responsibility |
| --- | --- |
| `pzt-force-engine/src/pzt_force_engine/boards/testboard_7953/v2/forward.py` | Pure voltage model, validated electrical parameters, scalar/vector prediction, recursive prediction. |
| `.../v2/timing.py` | Versioned derivation of `T_l`/`T_m` and timing validation. |
| `.../v2/sensor_params.py` | Versioned, owned parameter records and validation. |
| `CapTest/captest/v2_test.py` | Setup, per-channel execution state machine, acquisition adapters, settling and cancellation. |
| `CapTest/captest/v2_fit.py` | Joint fit, fit windows, uncertainty, identifiability, and residual diagnostics using the engine predictor. |
| `CapTest/captest/v2_test_panel.py` | Widgets, worker signals, plots, and user actions. |
| `CapTest/captest/v2_io.py` | Raw session storage, parameter loading, analysis revisions, CSV and plot export. |
| `CapTest/captest/gui.py` and board drivers | Narrow capability, tab, workspace, busy-state, and teardown integration. |

Expose an explicit voltage-only v2 API callable for one physical route. The current force batch API requires complete five-position package steps; do not create artificial package data to run a single-channel test. In this phase, direct v2 module selection is sufficient: do not register a v2 force-stage factory or route existing force profiles to it. Any later shared-registry exposure must advertise voltage prediction separately and reject force requests explicitly. Existing `CapTest/captest/force_model.py` remains on v1.

Use separate v2 settings and result schemas, for example `captest-7953-v2-params-1` and `captest-7953-v2-session-1`, with `board_backend_version = "v2"` and a named voltage model revision. Save results under the established board results root in a `v2_test` subfolder. Each session stores:

- Board identity/instance, firmware capability/version, boot ID, ADC route, voltage span, and 12-bit conversion denominator 4096.
- Raw packets or lossless raw records, codes, tags, timestamps, sequence continuity, and acquisition phase labels.
- Requested and applied `Lag_m`/`Lag_l`, scenario preset, actual clock, CS-to-first-rising timing and duty cycle, second-falling-edge switch convention, per-transition `T_CS,m`/`T_CS,l` and `T_l`/`T_m`, and their provenance.
- `R_m` value/source/config snapshot; applied `R_l`; capacitance values, units, Fit/Entered/Loaded origin, and source-file fingerprint when loaded.
- Rest history, baseline samples/statistics, fit inclusion masks, solver settings, diagnostics, fit covariance/uncertainty, and quality flags.
- Per-condition `V_inf`, `V_vmid`, one-step and recursive predictions, residuals, and aggregate/per-condition RMS.
- Run purpose (fit acquisition or comparison using fixed parameters), source parameter snapshot identifier/fingerprint, fitted timing range, extrapolation status, baseline changes, and separate fit/comparison RMS.

Save parameter changes atomically and validate before applying. Reject incompatible board/model/schema, nonfinite or nonpositive physical inputs, and a different route unless the user explicitly maps the parameter record. Loading a v2 record into v1 or a v1 record into v2 must fail clearly. Do not subtract a board blank from these capacitances: their definitions already include the appropriate parasitics. Preserve entered/loaded values separately from fitted candidates and do not overwrite either automatically.

## Implementation sequence and verification

1. **Electrical and timing contract.** Add the v2 pure predictor, timing model, typed inputs, and parameter schema. Verify the requested algebra, units, fixed point, monotonic approach, vector/scalar equivalence, and extreme valid values. Encode the datasheet's second falling edge and both CS periods explicitly; verify the CS-to-first-rising reference and duty cycle.
2. **Acquisition and simulator.** Add channel-major scheduling and the additive two-lag firmware capability, reusing Scope infrastructure. Test complete-transient coverage against packet/time limits and add continuous recording when needed. Simulate independently generated RC/redistribution traces, quantization, baseline differences, and timing jitter. Extend existing test doubles without changing v1 simulator defaults.
3. **Joint fitting and replay.** Recover known capacitances from noiseless and noisy synthetic data across timing conditions, with tolerances based on noise and conditioning. Test fixed/fitted combinations, multiple minima, baseline uncertainty, insufficient startup span, single-condition degeneracy, and poor timing contrast. Use an independent forward-data generator to catch timing/sign mistakes shared by predictor and fitter.
4. **Tab and storage.** Add controls, worker progress, plots, reanalysis, schema validation, and exports. Verify both horizontal baseline lines and the new-timing Measure and compare workflow: it acquires fresh data and baselines, uses the frozen parameter snapshot, computes new predictions/RMS, and leaves the original fit unchanged. Test baseline-shift flags, overlapping reference lines, supported timing outside the training range, cancellation, disconnect, board switch, busy-state ownership, no route interleaving, and restoration after errors. Compare offline replay to the saved predictions and fit inputs.
5. **Hardware qualification.** Validate CS/SCLK timing and tags, vmid settling, repeatability after sensor rest, and residuals across the timing matrix. Start with one route on each of the four ADCs, covering their configured bias resistances; then test representative small and large sensors. Where available, compare known capacitors or independent capacitance measurements before claiming absolute accuracy.

Add focused tests such as `pzt-force-engine/tests/test_testboard_7953_v2.py`, `CapTest/tests/test_v2_timing.py`, `test_v2_fit.py`, `test_v2_session.py`, `test_v2_io.py`, and `test_gui_v2_test.py`. Exercise startup tag alignment, a missing frame, an unrecorded settle gap, counter wrap, and SPI-divider rounding. Verify that increasing only `Lag_m` changes only `T_m`, increasing only `Lag_l` changes only `T_l`, and zero/symmetric/asymmetric lag cases retain the correct edge offsets. Test pipeline-aware lag placement, non-50% duty timing, both codec fields, replay, and cancellation during a long vmid wait. Run existing engine contract/pinned-v1 tests and the CapTest scope, alternate, Vinf, protocol, board, and GUI tests relevant to the changed integration points.

Typical validation from the repository root, adjusted to the final touched files:

```powershell
uv run pytest pzt-force-engine/tests
uv run pytest CapTest/tests/test_v2_timing.py CapTest/tests/test_v2_fit.py CapTest/tests/test_v2_session.py CapTest/tests/test_v2_io.py CapTest/tests/test_gui_v2_test.py
uv run pytest CapTest/tests/test_scope_test.py CapTest/tests/test_alternate_method.py CapTest/tests/test_vinf_mode.py CapTest/tests/test_protocol.py CapTest/tests/test_gui_boards.py
```

Build `Arduino_Sketches/TestBoard_7953_CapTest` with `pio run -e teensy41_captest` and document the hardware validation results. Scope `Lag_m` and `Lag_l` separately to confirm that the intended MUX state spans the added wait. Software simulation does not establish actual hardware timing or absolute capacitance accuracy.

## Completion criteria

- A TestBoard_7953 connection exposes `v2_test`; its acquisition handles one sensor's full timing matrix and repeats before touching another sensor.
- Every tested sensor sequence includes channel 15 between sensor samples and a measured unloaded settled baseline for its condition.
- `Lag_m` and `Lag_l` are independent throughout the UI, firmware, telemetry, fitting, plots, export, and replay. The production-style preset uses short vmid timing with `Lag_l = 0`; nonzero `Lag_m` does not stretch `T_l`.
- The engine uses the exact versioned v2 prediction with measured/derived `T_l` and `T_m`; v1 remains behaviorally unchanged.
- Both capacitances can be fitted together, entered, or loaded independently, with applied `R_l` defaulting to 10 GΩ and `R_m` coming from board configuration.
- Accepted fits have sufficient timing contrast, verified timing, a stable measured baseline, uncertainty, and recorded RMS. Unidentifiable or misfitting results remain visibly flagged.
- Plots show pre-switch vmid, the recorded settling transient, measured sensor values, one-step predictions, recursive predictions, and both `V_inf` and `V_vmid` as labeled horizontal reference lines.
- After fitting, any supported user SPI rate, `T_l_lag`, and `T_m_lag` combination can trigger a fresh measurement and a comparison plot using the frozen fitted capacitances and newly measured baselines. This does not overwrite or automatically refit the original calibration.
- Raw evidence and settings can reproduce the fit and plots offline. Cancellation and errors park the board and restore sampling configuration.
- The v2 workflow produces voltage predictions, capacitance estimates, and quality diagnostics only. It does not produce force or alter existing force workflows. (Force from these parameters is delivered separately by the follow-on plan, in Force Display; `v2_test` itself stays force-free.)

## Related repository references

- [CapTest README](../../../CapTest/README.md)
- [Shared engine README](../../../pzt-force-engine/README.md)
- [TestBoard_7953 CapTest protocol and architecture](../../architecture/firmware/TESTBOARD_7953_CAPTEST.md)
- [Existing measurement revision plan](plan-captest-measurement-revision.md)
- [Existing force calibration plan](plan-CapTest-Force_calibration.md)
- [V2 force calculation, shared Force Calibration, and Force Display method selection (follow-on)](plan-captest-v2-force-display.md)
- [7953 board descriptor](../../../CapTest/boards/TestBoard_7953.json)
- ADS7953 datasheet, SLAS605C, supplied local copy: `c:/Users/shera/OneDrive/Documents/Circuits/ADCs/TI/ADS7953-12bit-16ch-opamp/ads7953-Datasheet.pdf`; Figures 1 and 2 on page 18, sections 8.1 and 8.4.1 on pages 28 and 29.
