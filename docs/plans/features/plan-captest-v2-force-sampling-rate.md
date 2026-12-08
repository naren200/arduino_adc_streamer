# CapTest TestBoard_7953 Force Display (V1 and V2): sampling rate, R_l and settled V_inf

Status: **Proposed 2026-12-08. Not implemented.** Plan only. All open questions were answered by the user on 2026-12-08 (D1-D8 below). Numeric defaults of step 3 are still provisional until the section 5 recordings exist.

Decisions in force (user, 2026-12-08):

- **D1 Scan:** Force Display scans only the displayed PZT's routes, so it can reach higher rates (section 1.2).
- **D2 `park_us`:** it does not enter any V2 or force calculation. It moves out of Settings into the tabs that use it (section 1.4).
- **D3 Lowest rate:** 500 Hz, for V1 and V2. The leak approximation stays; no exact leak term is planned (section 1.3).
- **D4 R_l:** Force Display takes one R_l per sensor. The R_l fit (step 4) fits each sensor. Combining values is a later decision.
- **D5 Partial package:** a PZT can be displayed with sensors missing, provided at least one sensor has a usable fit. The graph shows every missing sensor as not measured, and the total is marked partial (section 3.4).
- **D6 Saved V_inf:** V_inf is saved to disk. It is keyed only by what changes the measured voltage (section 3.1), not by d33, R_l, gates or the fitted parameters. A new measurement shows the difference from the last saved one.
- **D7 V1 = V2:** V1 Force Display gets the same workflow (rate, 5-route scan, Calc V_inf, saved V_inf, gated Start, partial package), except where V1 has no counterpart (section 3.6).
- **D8 R_l fit range:** the R_l fit covers at least the display range (T_l up to ~2 ms, i.e. 500 Hz) and goes further, to T_l ~20 ms. It measures at rest with no force. It uses the exact leak term of the voltage model, so the 2% leak limit of the force inversion does not apply. Longer T_l makes R_l identifiable (section 4.2; user, 2026-12-08).

Scope: Python only (CapTest and pzt-force-engine). Firmware 1.12.0 stays frozen: every step uses commands that exist today (`capcfg` scan lag, `capv2` with `lag_l_ns` up to 1 s).

Depends on: [V2 force display plan](plan-captest-v2-force-display.md) (start-up, drift fit, gates, recordings) and [V2 measurement plan](plan-captest-testboard7953-v2.md) (V2 fit, `V_inf`, latest file).

## 0. Why: evidence from 2026-12-07 recordings

Measured on PZT6 (array 1) Force Display recordings and the 7 Dec V2 fit records. Scratch analyses, not project code.

| Finding | Evidence | Status |
|---|---|---|
| The display reads every route at 603.5 Hz (50-route scan + 1500 us lag; T_l ~1656 us, T_m ~1.11 us). | sample timestamps | measured |
| At display start the sensors sit 412-647 LSB (outer) and ~1090 LSB (C) below their settled level, recover fast in ~0.2 s, then creep up slowly: time constant ~3-8 s (outer), ~5-20 s (C). | 4 unloaded drift-fit recordings, 63-123 s | measured |
| The display freezes V_inf at 1-3 s, mid-creep, so the frozen baseline is 1-2 LSB (outer) and ~4 LSB (C) below the settled level. | same | measured |
| 1 LSB of baseline offset reads as ~4.9 mN/s of apparent drift per route at 603.5 Hz (d33 600 pC/N, R_l 10 G). That explains the 5-23 mN/s drift fits. | V2 model applied to the recordings | model + measured |
| The settled level repeats within ~0.1 LSB across runs for B, L, R, T. C varied by ~2 LSB (one of four runs). After ~20 s a slow tail of ~0.1-0.17 LSB/min remains. | same; only 123 s of data | measured, short |
| The apparent drift per LSB of offset scales with the visit rate (switched-capacitor drain per visit): 4.9 / 2.5 / 1.3 / 0.7 mN/s at 1x / 2x / 4x / 8x slower. | V2 model only | **model, not hardware-tested** |
| R_l does not affect the V2 fit (T_l ~2.5 us, so T_l/(R_l C_pz) ~1e-5): refits at 1, 6 and 10 G are identical. In the display (T_l 1.66 ms) it does matter: 1 LSB offset reads as 5.72 mN/s at 1 G vs 4.81 at 10 G. R_l is assumed (10 G), never measured. | refits of ch 0 and 2 | measured (refit) |
| The V2 fit's own V_inf (last 128 samples, about 1 ms) is also taken before full settling (second half +1.2 LSB higher in all 508 records). But a +6 LSB V_inf shift changes C_pz and the force scale by under 1%, and the fit RMS gets **worse**. | refits of ch 0 and 2 | measured (refit) |

So the problem lies in the display baseline timing and in the leak assumption at long T_l, not in the V2 fit's V_inf. This plan therefore changes the display (steps 1-3) and adds an R_l measurement (step 4). It does not change how the V2 fit measures V_inf.

## 1. Step 1: Sampling rate and SPI rate in Force Display

### 1.1 Controls (Force Display tab, V1 and V2)

- **Sampling rate (kHz)**, meaning the per-route visit rate. Range 0.5 kHz (D3) up to the measured maximum (1.3). Default 0.6 kHz, which is close to today's ~603.5 Hz, but now with the 5-route scan.
- **SPI clock (MHz)**, default 20. The rate the board actually runs is shown next to it (Teensy divider), as the Settings tab does today.
- **Read-only timing panel**, for the selected package:
  - sweep period;
  - added lag (us);
  - predicted T_m: SPI frame timing minus `delta_mux` (calculated, as `force_timing` does);
  - predicted T_l: sweep period minus T_m;
  - the supported rate range (1.3), with the reason for each limit.
  - After a run, the measured median T_l and T_m from the timestamps appear beside the predictions.
- **Gap (200 ns) and first-clock delay (25 ns)**: also per tab, in an "Advanced" row, since T_m depends on them as well as on SPI (see 1.4).

### 1.2 Rate to scan mapping

- **Scanned routes (D1):** the protocol-1 scan contains only the displayed PZT's routes (5, one ADC), not all 50. `ScanConfig` already accepts any route subset. Each sensor frame is still followed by one Vmid frame, so every connection still starts from a Vmid-reset node, as in the 50-route scan.
- **Rate from lag:** the rate is set by the per-sweep `lag_us`:
  `lag_us = round(1/rate - base_sweep_s)`, clipped to 0..1 000 000.
  - `base_sweep_s` is the zero-lag sweep period, from the frame model the Force Calibration rate label uses (`(2 x routes + 8) x frame`), with routes = 5.
  - At 20 MHz that is about 18 frames x ~1.4 us, about 25 us, so the scan itself allows about 40 kHz. This is an estimate: measure it on hardware.
  - The practical maximum is set by streaming throughput (1.3), not by the scan.
- **Only T_l changes:** changing the rate changes only T_l. T_m comes from SPI, gap and first-clock delay. This matches the user's assumption, because the lag is spent with the mux parked on Vmid after the last route.
- **Achieved rate shown:** the lag is a whole number of microseconds, so the GUI shows the achieved rate, not the requested one.
- **Force Calibration keeps its 50-route scan:**
  - The d33 of a package was therefore measured under different scan conditions from a 5-route display.
  - The V2 model takes T_l and T_m per visit, so d33 should carry over, but that is an assumption.
  - Hardware check (section 5): the same known weight displayed at 3 rates (for example 0.6, 3 and 10 kHz) must give the same force within the calibration uncertainty.

### 1.3 Limits shown and enforced

- **Maximum:** the lower of `1/base_sweep_s` and the highest rate the stream sustains without `OVERRUN`/`GAP` problems.
  - At 10 kHz, 5 routes plus their Vmid samples are about 100,000 samples/s.
  - `force_display_panel` already paces the stream at short lags (the comment about 50 us lag and sleeping after every 32 chunks).
  - Slice 1a measures the sustained maximum on hardware at 20 MHz. The GUI upper bound is that value with a margin, recorded in the help text.
- **Minimum (D3): 500 Hz**, a fixed GUI floor for V1 and V2. Lag at most `2 ms - base_sweep_s`.
- **Leak check, kept as a safeguard:**
  - The engine refuses a V2 capture when `T_l/(R_l C_pz) > MAX_LEAK_RATIO` (0.02), because `force_gain` uses the linear leak term `T_l/C_pz` (`v2/force.py`).
  - At 500 Hz (T_l ~2 ms) this is satisfied for R_l down to ~1.0 G on the outer sensors and ~0.43 G on C.
  - The GUI checks it per sensor from that sensor's R_l (step 2) before starting. If a sensor's R_l is lower than that, the GUI names the sensor and its lowest valid rate, instead of failing after the start.
  - No exact leak term is planned (D3). Revisit only if step 4 measures an R_l below ~1 G.
  - For reference, the lowest rate the leak check allows per sensor is `1 / (0.02 x R_l x C_pz)`:

    | R_l | outer sensor (C_pz ~104 pF) | center sensor (C_pz ~235 pF) |
    |---|---|---|
    | 10 G | ~48 Hz | ~21 Hz |
    | 6 G | ~80 Hz | ~35 Hz |
    | 1 G | ~480 Hz | ~210 Hz |

- **Fitted-range warnings:** the display T_l (milliseconds) is far outside the V2 fit's T_l range (microseconds). That is the case today as well. The existing "timing extrapolation" warning stays, and the timing panel says so explicitly. Step 4 provides fitted data at long T_l.

### 1.4 Move acquisition timing out of the Settings tab

- **Remove** `spi_clock_hz`, `gap_ns` and `first_clock_delay_ns` from the Settings tab. Each tab that acquires gets its own controls, with the same defaults (20 MHz, 200 ns, 25 ns), saved in that tab's remembered state:
  - Capacitance measurement (main tab);
  - Off-state;
  - Force Calibration;
  - Force Display;
  - Scope Test and V2 Test (these already have their own SPI control and currently restore `settings.spi_clock_hz` afterwards).
- **Inventory to confirm when implementing:**
  - board drivers: `testboard_7953.py`, `base.py:190`;
  - `capfit`, `force_export`, `force_session`, `force_display`, `offstate_run`;
  - `scope_test_panel` and `v2_test_panel`, for their restore paths.
- **`park_us` (D2):** it also leaves Settings, with the acquisition timing.
  - It is the time the mux output node is held at Vmid before a `capburst`/`capalt`/`capoff` burst.
  - It sets the node's starting voltage, not the sensor's, and it limits the frames per burst (20 ms interrupt-masked budget).
  - It is not used by `capcfg` streaming (Force Calibration, Force Display) or by `capv2` (V2 Test uses `park_frames`). Scope Test has its own.
  - It therefore goes to the Capacitance and Off-state tabs, and it stays in the capacitance export signature (`force_export`).
- **Kept in Settings:** `vmid_frames`, `method`, `vref`, the R_bias table and the board baseline.
- **Export:** `force_export` records the capacitance-fit acquisition signature (SPI, gap, first-clock delay). It reads these from the measuring tab instead of global settings.
- **SPI check at display start:** `force_display.py:205` refuses a display whose SPI differs from `settings.spi_clock_hz`.
  - **V1:** keep the rule (`capture.schedule_mismatches`). V1 coefficients are valid only at the SPI, gap and first-clock delay of their capacitance fit. For V1 those three controls show the package's values, read-only. Only the rate (lag) is free, as `schedule_mismatches` already allows.
  - **V2:** the electrical model takes T_m per visit, so allow any SPI the V2 fit covered (its `spi_hz_range`), and warn outside it. The capture still measures `capv2timing` at the chosen SPI (`force_timing.measure`).
- **Old files:** settings files keep loading; unknown or obsolete keys are ignored. Result files are not migrated (memory rule: no backward compatibility for test files).
- **Slice:** this sub-step touches every acquiring tab, so it is a separate slice (1b) after 1a. See section 6.

### 1.5 Recording

- Every Force Display recording already stores `stream_config` (lag, SPI, gap, first-clock delay). It adds:
  - `sampling_rate_requested_hz` and `sampling_rate_achieved_hz`;
  - the predicted T_l and T_m;
  - the measured median T_l and T_m.
- The scan signature already changes with lag and SPI, so drift fits and V_inf records (step 3) from another rate are not reused.

## 2. Step 2: R_l input in Force Display

- **R_l per sensor (D4), in G ohm:**
  - One R_l field per sensor (B, L, C, R, T), each with its source: "assumed in V2 fit" (today 10 G, from the V2 Test tab) or, after step 4, "measured" with its SE.
  - Each field has a **From fit** reset, and there is one **All from fit** button.
  - Each sensor's minimum rate (1.3) is shown next to its R_l.
- **What uses it:** the display copies the package's electrical models and replaces `r_l_ohm`. That affects:
  - the charge factor and the retained fraction per visit;
  - the leak-limit check (1.3);
  - the basis hash, so a drift fit made at another R_l is not reused. V_inf records (step 3) **are** reused: V_inf is a voltage and does not depend on R_l.
- **Replay:** **Open recording** gets the same R_l control. The saved raw samples are recomputed with another R_l, which is the cheapest way to see its effect at different rates without re-measuring. The replayed file states the R_l used and that it differs from the recorded one.
- **Recording:** stores `r_l_ohm` per route and its source.
- **V1:** V1 has no R_l. Its disconnected loss comes from its leakage model (tau_off or the off-state leakage entry). For V1 the R_l fields are replaced by a read-only line naming the leakage source per sensor (D7, section 3.6).

## 3. Step 3: Settled V_inf before Start

### 3.1 Calc V_inf

- **Button and when it is enabled:** a new **Calc V_inf** button streams the selected package at the chosen rate and SPI, with the sensors unloaded. It is enabled once the package, rate and SPI are valid.
- **Settling detection, per route:** a route counts as settled when, over consecutive windows of `W` seconds (default 5 s):
  1. two adjacent windows' clipped means differ by less than `max(d_min, 3 x SE_diff)`, with `d_min` default 0.1 LSB;
  2. the slope over the last window is below `s_max`, default 0.02 LSB/s (about 0.1 mN/s per s at 600 Hz);
  3. no spike flag (the existing clipped-mean estimator).
- **Measuring V_inf:**
  - V_inf is the clipped mean of the next `A` seconds (default 10 s; ~6,000 samples at 600 Hz, standard error ~0.01 LSB).
  - Settling time and averaging are set in seconds but recorded in both seconds and visits. In the fit records the late creep ran at a roughly constant amount per visit, so settling at another rate may need a different time. The defaults are tuned with step-1 recordings (section 5).
- **Timeout:** default 180 s. A route that does not settle is reported with its last slope. The other routes still get their V_inf. The package can be displayed without that route (D5, section 3.4).
- **Stored per route:**
  - V_inf, SE, the settle time (s and visits), the windows used and the slope at the end;
  - the key fields (below) and the measurement time;
  - a short **reference level** (the clipped mean of the last `W` seconds).
- **Keyed only by what changes the measured voltage (D6):**

  | Key field | Why it changes V_inf |
  |---|---|
  | board instance, connector, array label, route | which physical sensor and input |
  | SPI clock (actual), gap, first-clock delay | set T_m, the connected time per visit |
  | lag (and so the achieved rate) | sets T_l; the settled level depends on the sampling (switched-capacitor pull per visit) |
  | ADC span (`vref`) | converts codes to volts |

  - **Not in the key:**
    - d33, gain source and gates: force calculation only;
    - R_l, C_pz, C_d, k and the electrical hash: the model used to read V_inf, not the voltage itself, so a V2 refit keeps V_inf;
    - drift fits;
    - the method: V1 and V2 measure the same voltage, so they share V_inf.
  - The scanned route set needs no key entry. It follows from the PZT (the route is in the key), and it acts on V_inf only through T_l, which the lag already covers.
- **Saved to disk (D6):** `Results/TestBoard_7953/force_display/vinf_latest.json`.
  - Per key: the latest V_inf block, plus a history of earlier blocks for that key, so drift between sessions can be seen.
  - It survives an app restart. Start may use it (3.3).
  - Results from before this plan are not migrated (memory rule).
- **Comparison with the last measurement (D6):** when Calc V_inf (or Fit drift) finishes and a saved value exists for the same key, the report shows per sensor:
  - the new V_inf, the last saved V_inf and their difference in LSB and mV;
  - that difference converted to apparent drift (mN/s at the current rate, R_l and d33), which shows what using the old value would have cost;
  - the time since the last measurement.
  The new value becomes the latest; the old one stays in the history.

### 3.2 Fit drift

- Fit drift runs the same settle-and-measure first, then fits the drift after V_inf (`t0` = end of the averaging window), not after 3 s.
- Its record carries the V_inf block. A successful drift fit therefore also satisfies "V_inf calculated" for that key.
- The existing per-route drift outcome, holdout and corrected-routes logic is unchanged.

### 3.3 Start

- **Enabled only** when a V_inf record (from Calc V_inf or Fit drift) exists for the current key. Otherwise the tooltip says "Calculate V_inf first".
- **Start opens a new stream:**
  - The sensors restart from the unsettled state (the start-up transient repeats on every stream).
  - The display hides samples until the run reaches the settle time measured for that key, plus a margin (default 20%). For that run it then re-checks settling with the same criterion over one window.
- **Consistency check:**
  - Compare the new run's short window mean with the stored reference level, per route.
  - If the difference exceeds `tol` (default 0.3 LSB, about 1.5 mN/s at 600 Hz), warn and offer **Recalc V_inf**. Do not silently start.
  - The 4 runs on 7 Dec support reuse for B, L, R and T (±0.1 LSB), but C moved by ~2 LSB once, so the check is required.
- **Time origin:** `t0` is the end of that check window. Force is relative to `t0` and V_inf is the **stored** value, as the user asked.
  - The start-up record states the hidden span, the check result and which V_inf was used (Calc or drift fit).
  - The `display_settle_s = 3` / `baseline_s = 2` path is removed for V1 and V2 (D7).
- **Seeds:** the V2 first transition after `t0` still uses the last pre-`t0` sample as its predecessor (existing seed logic).

### 3.4 Partial package (D5)

- **Which sensors are measured:** a sensor is "measured" when it has a usable V2 fit (no quality issue) **and** a settled V_inf for the current key. A PZT is selectable when at least one sensor has a usable V2 fit.
- **Eligibility change:** today `force_controls.eligibility` disables a PZT when any of its five routes has a quality issue. It changes to the at-least-one rule, and the reasons for each excluded sensor are listed in the combo tooltip and the context label.
- **Calc V_inf with a sensor that does not settle:** that sensor is marked "not settled" and the rest go on. If no sensor settles, Start stays disabled.
- **Graph:**
  - Each missing sensor keeps its legend entry, greyed, with "not measured" and the reason: "no V2 fit: MODEL_MISFIT", "not settled" or "excluded".
  - It gets no data line, plus a text label on the plot itself, so the gap is visible without opening the legend.
  - The **total** trace and its label say "partial: 4 of 5 sensors (B missing)".
  - Any view that combines sensors spatially (positions, centre of pressure) leaves missing sensors out and states it.
- **Recording and CSV:**
  - Recorded per sensor: `measured` (true/false) and the reason.
  - Missing sensors' CSV columns are empty, not zero.
  - The total's column header says partial.
- **Drift fit:** runs on the measured sensors only.
- **d33:** the package d33 is unchanged. A partial total is a lower bound on the package force and is labelled as such, not rescaled.

### 3.5 What this does not remove

- The 7 Dec data show a residual tail of ~0.1 LSB/min after settling, i.e. the drift rate itself grows by ~0.5 mN/s per minute. Settled V_inf removes the big start-up error, not this tail.
- Fit drift with per-route correction stays the tool for the tail.

### 3.6 V1 (D7)

V1 Force Display follows steps 1 and 3 exactly as V2. The only differences come from what V1 does not have:

| Item | V1 |
|---|---|
| 5-route scan, sampling rate, 500 Hz floor, timing panel | same as V2 |
| SPI, gap, first-clock delay | fixed to the package's capacitance-fit values, shown read-only (1.4) |
| R_l | not applicable; the leakage model source is shown (step 2) |
| Calc V_inf, settle detection, saved V_inf, gated Start, hidden span, consistency check | same as V2; the saved V_inf is shared with V2 (3.1) |
| Partial package | same rule: at least one sensor with a usable V1 fit |
| Fit drift | same flow (after V_inf) |

- **V1 timing data:** V1 uses the per-visit connected and disconnected times from the capture (`tc`). Those are recorded at the new rates the same way.
- **Check before relying on high rates:** whether V1's retained-fraction model holds at rates far from those of its coefficient fit is not known. V1 is checked with the same weight-at-several-rates test (section 5).

## 4. Step 4: Measure R_l

### 4.1 Where

- Recommended: in the **V2 Test** tab, as a separate fit purpose **R_l fit**. It reuses the existing `capv2` acquisition, record files, settling analysis and latest-file storage. A new tab would duplicate all of that.

### 4.2 Acquisition

- **Sweep (D8):** per route, `capv2` with `lag_m` 0 and a sweep of `lag_l` = 0, 0.25, 0.5, 1, 2, 5, 10 and 20 ms. SPI 20 MHz.
  - The values up to 2 ms cover the display range (500 Hz and faster).
  - 5-20 ms make the leak large enough to measure. At 20 ms with C_pz 104 pF the leak is ~1.9% per visit at 10 G and ~17% at 1 G, against ~7% per visit from the connection.
- **No leak-approximation limit here:** the fit uses the voltage model's exact `exp(-T_l/(R_l C_pz))` term (`forward.decay_factor`; `v2_fit` already differentiates it). `MAX_LEAK_RATIO` belongs only to the force inversion (`force_gain`, checked in `force_timing.validate`). The R_l fit therefore must not call the force-capture timing check.
- **Firmware limits and run time:**
  - Firmware limits: lag up to 1 s, 32768 frames (16,384 sensor visits), nominal run up to 600 s.
  - Each record must reach a settled V_inf (step-3 criterion) and keep at least 1,000 settled visits.
  - At 2 ms per visit, ~10,000 visits to settle is about 20 s. At 20 ms, the same count would be ~200 s and close the frame limit.
  - Whether settling counts in visits or in seconds at long T_l is not known (the fit records suggest visits; the display recordings cannot separate the two). The longest lags therefore start with 1 repeat and a record-length cap of 32768 frames. The settling test reports NOT_SETTLED instead of silently fitting.
  - Repeats: 3 up to 2 ms, 1-2 above, adjusted after the first run.

### 4.3 Fit

- **What is fitted:** R_l per route, with C_pz, C_d0 and k_cd fixed to the route's current V2 fit. V_inf stays per record, as now, but taken from the settled tail.
- **How R_l becomes visible:** through the per-visit leak `T_l/(R_l C_pz)` across the `lag_l` values.
  - At 2 ms with 104 pF that leak is ~0.2% per visit at 10 G and ~1.9% at 1 G. With the lags up to 20 ms, 10 G is ~1.9% per visit, so it is expected to be identifiable as well.
- **Does a long-lag R_l apply to the display?**
  - The display runs at T_l of 2 ms or shorter. The fit is therefore also done using only the lags up to 2 ms, and both results are reported.
  - If R_l from the long lags is consistent with the short-lag result (within its larger uncertainty), the long-lag value is used.
  - If not, R_l is not constant (for example voltage- or time-dependent, or confounded by the slow process). The fit is flagged and the display uses the short-lag result.
- **Cross-check from settled levels (report only):** the settled V_inf moves with T_l because the leak and the connection pull towards different voltages. The current model has one asymptote and takes V_inf per record, so it does not use this. The report plots V_inf against T_l per sensor, as a model check and for a possible later model with a separate leak target.
- **Lower bound when not identifiable:**
  - The fit then reports a 95% lower bound ("R_l > X G") instead of a value, and the display uses the bound with source "fitted lower bound".
  - The report also converts the bound into its display effect at 500 Hz: the change in apparent drift per LSB of offset between R_l = X and R_l = infinity.
  - If R_l cannot be resolved even with T_l up to 20 ms, its effect on a display at 500 Hz or faster is smaller still.
- **Checks reported, not hidden:**
  1. **Is R_l the same at every lag_l?** Fit R_l separately at each `lag_l`. If it is not constant, the single-asymptote model (leak and connection pulling to the same V_inf) or the missing slow process is the cause, and the fit is flagged **MODEL_MISFIT**.
  2. **Residual trend** against `V_t - V_inf`, with the existing limit.
  3. **Slow process at long T_l:** the slow start-up process (seconds) overlaps long-T_l records. The R_l fit uses only the fast transition and a settled V_inf, and it compares the result with a fit that excludes the first `n` seconds.
- **Storage:** the latest file gets per route `r_l_ohm`, `r_l_origin` ("fitted"), its SE, the `lag_l` range and the fit status. The display default (step 2) uses it when present. Otherwise it stays on the assumed value.
- **Optional:** compare with the tau_off (`capoff`) path. Its firmware (1.5.0 offstate) was compiled but never flashed, so this is optional and not a dependency.

## 5. Data to collect once step 1 exists

1. **Long unloaded recording:** one recording of 5-10 min at 600 Hz, to fix the step-3 defaults (W, d_min, s_max, A) and to see whether the slow tail ends.
2. **Same at other rates:** 2-3 min each at 500 Hz, ~2 kHz and ~10 kHz (within the measured maximum), to test the visit-rate prediction (section 0) and to measure how settling time scales with rate.
3. **R_l replay:** R_l replay (step 2) of those recordings at 1, 3 and 10 G.
4. **Same weight at several rates:** one known weight at about 0.6, 3 and 10 kHz with the 5-route scan, to check that the d33 measured with the 50-route Force Calibration scan carries over (section 1.2). The rate values are examples. 10 kHz depends on the measured throughput.

## 6. Order and rules

| Slice | Content | Depends on |
|---|---|---|
| 1a | Force Display, V1 and V2: 5-route scan of the displayed PZT, rate and SPI controls (V1 read-only SPI), lag mapping, timing panel, limits (500 Hz floor, measured throughput maximum), recording fields | none |
| 1b | Remove SPI, gap, first-clock delay and `park_us` from Settings; per-tab controls everywhere; V2 SPI rule | 1a |
| 2 | R_l per sensor, basis-hash change, leak-limit check, replay with R_l | 1a |
| 3 | V1 and V2: Calc V_inf, settle detection, saved V_inf (shared, minimal key) with history and comparison, drift fit after V_inf, gated Start, hidden span, consistency check, partial package display | 1a, 2; defaults from section 5 |
| 4 | R_l fit in V2 Test (`lag_l` up to 20 ms, exact leak term, short-lag vs all-lag consistency, value or lower bound); latest-file fields; display default | 2 |

- **Simulator:** each slice is tested on the simulator first. The simulator (`simv2`) has no slow start-up process, so slice 3 adds an optional slow-settling term to it. Otherwise settle detection is only tested against a flat line.
- **Hardware:** each slice is tested on hardware before the next slice that depends on its numbers.
- **Help and docs:** the help text and README are updated per slice.

## 7. Open questions

All resolved 2026-12-08: Q1 (D1), Q2 (D2), Q3 (D3), Q4 (D4), Q5 (D5), Q6 (D6), Q7 (D7), Q8 (D8).

Pending numbers, not decisions:

- The sustained maximum rate (slice 1a, hardware).
- The step-3 defaults W, d_min, s_max, A, `tol` and the timeout (section 5 recordings).
