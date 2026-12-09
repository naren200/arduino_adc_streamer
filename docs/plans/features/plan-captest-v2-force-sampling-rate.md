# CapTest TestBoard_7953 Force Display (V1 and V2): sampling rate, R_l and settled V_inf

Status: **Slices 1a–4 and saved drift-fit reuse implemented.** Full regression validation for slices 2–4 passed. The sustained rate, settling thresholds and R_l identifiability still require hardware measurements.

Decisions in force (user, 2026-12-08):

- **D1 Scan:** Force Display scans only the displayed PZT's routes, so it can reach higher rates (section 1.2).
- **D2 `park_us`:** it does not enter any V2 or force calculation. It moves out of Settings into the tabs that use it (section 1.4).
- **D3 Lowest rate:** 500 Hz, for V1 and V2. The leak approximation stays; no exact leak term is planned (section 1.3).
- **D9 Highest rate:** 20 kHz, for V1 and V2 (section 1.3).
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

- **Sampling rate (kHz)**, meaning the per-route visit rate. Range 0.5 kHz (D3) to 20 kHz (D9, 1.3). Default 0.6 kHz, which is close to today's ~603.5 Hz, but now with the 5-route scan.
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

- **Maximum: 20 kHz** per route (user, 2026-12-08), a fixed GUI ceiling for V1 and V2. The GUI also refuses a rate above `1/base_sweep_s` at the chosen SPI. That only binds at slow SPI clocks, since at 20 MHz the 5-route sweep allows roughly 40 kHz.
  - For reference, the user reports about 80 kHz as the fastest single-channel rate at 20 MHz SPI (user-reported, not re-measured here).
  - At 20 kHz, 5 routes plus their Vmid samples are about 200,000 samples/s.
  - `force_display_panel` already paces the stream at short lags (the comment about 50 us lag and sleeping after every 32 chunks).
  - Slice 1a checks on hardware that 20 kHz streams without `OVERRUN`/`GAP` problems. If it does not, the ceiling is lowered to the highest clean rate and recorded in the help text.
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

### 1.6 Saved drift-fit reuse (added by user, 2026-12-08)

This addition supersedes the earlier force-display plan's session-only restriction.
Before slice 1b, implement automatic reuse of the latest valid matching drift fit
from the existing Force Display recording directory for both V1 and V2.

- A checked-by-default **Use saved drift fit** preference controls reuse from disk.
  A fresh successful session fit remains usable independently of this preference.
  **Fit drift** always permits a new measurement; **Drift correction** still selects
  the plotted view for the attached fit.
- Validate the current recording format, JSON integrity hash, successful capture
  and force flags, completed fitted outcome, at least one corrected route, finite
  correction values, and the recomputed basis/drift key. Do not convert older formats.
  The key retains method, electrical model/revisions, board/connector/array label,
  polarity/leakage, scan/SPI/lag, gates, d33 and gain source. A changed key cannot
  silently reuse a fit. Failed/obsolete/corrupt candidates are reported and skipped.
- Reuse the fitted statistics stored in the self-contained recording JSON; raw
  companion data are not required to apply an already validated fit. No source
  recording is rewritten. Directory discovery is cached while files are unchanged.
- Show fit age, filename/source and corrected positions. New recordings retain
  the attached fit's source, content identity and age at Start. V2 retains its
  existing rebasing to the newly measured baseline; a saved fit does not prove
  unchanged physical drift. There is no invented expiry threshold.
- Restart/reconnect clears session objects but permits rediscovery of a compatible
  saved fit. A user can disable disk reuse or fit again. Reopened recordings keep
  their own attached correction and never substitute a newer fit.
- Test restart/reconnect reuse, V1/V2, mismatches, failed/corrupt/obsolete records,
  user opt-out, source/age recording, exact replay and source immutability.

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
| 1a | Force Display, V1 and V2: 5-route scan of the displayed PZT, rate and SPI controls (V1 read-only SPI), lag mapping, timing panel, limits (500 Hz floor, 20 kHz ceiling), recording fields | none |
| reuse | Saved matching drift-fit reuse (1.6), age/source, user opt-out | 1a |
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

- Confirmation that 20 kHz streams cleanly (slice 1a, hardware).
- The step-3 defaults W, d_min, s_max, A, `tol` and the timeout (section 5 recordings).


## 8. Slice 1a implementation record (2026-12-08)

Implemented only slice 1a. Force Display now owns its five-route scan and persisted
rate/SPI/Advanced controls, with V1 timing fixed to the capacitance-fit signature.
The timing panel separates predictions from post-run timestamp medians. V2 SPI
range warnings and per-model R_l leak checks run before Start; the measured
capv2timing delta is checked again before capstart. Stream faults are surfaced in
the status and recording. Force Calibration retains its 50-route scan, Settings
retains its timing fields, and firmware 1.12.0 is unchanged.

The implementation is in `CapTest/captest/force_display_timing.py`,
`force_display.py` and `force_display_panel.py`. The shared engine's
`boards/testboard_7953/identity.py` registers `captest-force-display-3`; earlier
display recording formats are refused without migration. The new recording's
`sampling` block stores requested/estimated achieved rate, per-route predicted
T_l/T_m and measured medians. README and Help describe the same behavior.

Evidence from the real simulator capture/record/replay path (not hardware):

| Method | Requested Hz | Estimated achieved Hz | Lag us | Measured visit Hz | Median T_m us | Median T_l us |
|---|---:|---:|---:|---:|---:|---:|
| V1 | 600 | 600.0816 | 1638 | 605.6202 | ~1.0000 | ~1650.2000 |
| V2 | 600 | 600.0816 | 1638 | 605.6202 | ~0.9725 | ~1650.2275 |
| V1 | 3000 | 2999.0403 | 305 | 3142.6776 | ~1.0000 | ~317.2000 |
| V2 | 3000 | 2999.0403 | 305 | 3142.6776 | ~0.9725 | ~317.2275 |

The frame model currently in Force Calibration gives **28.44 us**, rather than
the plan's approximate 25 us, for five routes at default timing. The independent
simulator's zero-lag capture measures **13.2 us**: it uses 12 frames per sweep and
100 ns frame overhead, while the prescribed rate-label model uses 18 frames and
580 ns overhead. The implementation retains the prescribed model, records both
predictions and measurements, and does not retune the simulator to match it.
The requested rate is bounded; the exact prescribed rounding can put the achieved
estimate slightly outside an endpoint (499.89 Hz for a 500 Hz request at defaults).

Tests specifically cover rate/lag mapping and quantisation, fixed and slow-SPI
limits, five-route contents, V1 read-only schedule, V2 SPI range warnings,
pre-start per-sensor leak refusal, timing recording fields, exact replay at two
rates for each method, and explicit GAP/OVERRUN failures at a 20 kHz request.
Existing display tests were updated where they asserted a 50-route scan, an
inherited calibration lag, or six streamed routes; the V2 startup/replay fixture
now uses a five-route scan. Their force, leakage, integrity and replay checks are
retained. No tests were weakened or newly skipped.

Hardware still must establish the maximum sustained clean rate (including whether
the 20 kHz request is sustainable), the actual five-route base sweep, and d33
transfer from the 50-route calibration using one known weight at several rates
(section 5). The 20 kHz ceiling and both sweep predictions remain unverified on
hardware. Slice 1b waits for the user's review and hardware test of this slice.
No behavior outside slice 1a was changed. The V2 SPI rule and the fit-model R_l
preflight are included here as explicitly requested by the implementation task;
R_l input controls and the other later-slice workflows are not implemented.

Final validation on the completed slice:

- `python -m pytest CapTest/tests -q -rs --junitxml=<temporary report>`:
  **1009 passed, 13 skipped, 5 xfailed, 0 failed** (842.59 s).
  The 13 unchanged Bash dry-run checks skip because Bash is unavailable. There
  were 86 warnings: JUnit xunit2/record_property compatibility warnings and existing
  pyqtgraph default-value deprecations. No test outcomes were changed for warnings.
- `python -m pytest pzt-force-engine/tests -q`: **129 passed, 0 failed** (4.36 s).
- Combined: **1138 passed, 13 skipped, 5 xfailed, 0 failed**. All 29 new tests pass.
  Relative to the earlier 1122-pass run, 29 tests were added and 13 existing Bash
  checks are skipped in this environment, accounting for the net increase of 16.
- The focused display/GUI checks and an offscreen GUI preview also passed.
  Python compilation and `git diff --check` passed. Each edited file retains its
  original working-tree line endings; the LF plan and V2 display test stay LF.
- No commit or push was made. Hardware was not exercised.


### Slice 1a follow-up: drift-fit stop timeout (2026-12-08)

The user reported repeated `LINK: the board did not acknowledge capstop` errors
at a requested 4.8 kHz / 60 s V2 drift fit. Both calculations completed but were
not attached because the captures lacked a validated stop handshake. A subsequent
ordinary display capture at the same rate stopped cleanly. The original failed
capture's 342,672 packets have consecutive sequence numbers, valid CRCs and no
overrun flags, but no final packet. The latest failed recording was also refitted
offline without changing it: all five drift rates match the saved rates exactly.
This verifies the numerical fit, not the lost hardware stop response.

A deterministic regression reproduced the identical capstop error with a stop
response available: the host's four-second stop deadline included decoding the
backlog before reaching that response. A second regression demonstrated that
statistics were calculated before capture was stopped. These host defects are
fixed; the saved hardware records do not establish exactly how much each
contributed to the observed timeout.

- Force Display now collects the fixed drift window, stops capture, then computes
  the same statistics from the final arrays. After baseline freeze, it avoids
  repeatedly concatenating the entire growing window while streaming.
- Stop drains raw packets to a temporary disk spool through the final response
  before assembling them, keeping memory bounded. Decode/callback time no longer
  consumes the handshake deadline. The final packet, acknowledgement and every
  CRC/sequence check remain required; corrupt or incomplete captures still fail.
- Display recordings add `capture_stop` diagnostics (queue sizes, raw drain
  counts/bytes and acknowledgement/decode times). The UI explicitly says a fit
  was discarded when capture/recording fails.
- `CapTest/captest/capture.py`, `force_startup.py`, `force_display.py` and
  `force_display_panel.py` implement the fix. New regressions are in
  `test_drift_capture_stop.py` and `test_gui_drift_capture_stop.py`.
- The shared stop/drain correction also applies to Force Calibration and other
  capture clients; their numerical behavior, scans and qualification rules are
  unchanged. This is the necessary shared-path effect of this follow-up fix.
- Firmware remains frozen; no old result is rewritten or attached as a valid fit.
  The application must be restarted to load the fix. Hardware confirmation of
  the repeated failing workflow is still required.


Follow-up validation on the final files:

- Regressions initially failed with the original code: slow queued decoding
  produced the exact capstop timeout despite an available stop response, and
  statistics ran while acquisition was active. Both now pass.
- The six focused stop/deferred-fit regressions pass. They also reject missing
  acknowledgements, missing final packets and negative acknowledgements, verify
  exact deferred/immediate numerical equivalence, and check bounded drift-history
  retention while acquiring.
- The real Qt-worker simulator workflow at requested 4.8 kHz / 60 s passes: its
  clean fit enables Drift correction immediately and attaches to the next Start.
- `python -m pytest CapTest/tests -q -rs -o junit_family=legacy
  --junitxml=<temporary report>`: **1016 passed, 13 skipped, 5 xfailed, 0 failed**
  (911.97 s). The 13 unchanged Bash checks skip because Bash is unavailable;
  75 existing pyqtgraph deprecation warnings remain.
- `python -m pytest pzt-force-engine/tests -q`: **129 passed, 0 failed** (3.50 s).
  Combined: **1145 passed, 13 skipped, 5 xfailed, 0 failed**. All seven added
  follow-up regression cases pass.
- Offline refit of `A1_PZT6_20261208T213301Z_2ba18e.force.json` and its unchanged
  companion samples took about 0.56 s for the numerical analysis. All five fitted
  drift rates exactly equal the saved rates; no old result was rewritten.
- Python compilation, whitespace checks and original line-ending checks pass.
  No commit or push was made. The fix still needs the user's hardware retry
  after restarting CapTest; no later implementation slice was started.


### Slice 1a follow-up: live-display latency (2026-12-08)

After the stop fix, the user reported delayed press response at a 4.8 kHz request.
The new diagnostics confirm real host backlog: the two clean display recordings
`A1_PZT6_20261208T224404Z_295fea` and `A1_PZT6_20261208T224446Z_78f0b2` had
30,991 and 10,904 queued packets at Stop (roughly 6.1 and 2.2 s of this stream).
Their stop acknowledgements now arrived in 32 and 16 ms; their saved captures
are valid. The older stop-timeout failure is therefore distinct from this live
processing delay.

Profiling identified per-packet NumPy assembly as the main cost: this hardware
usually sends one packet per sweep, about 5,050 packets/s. Force Display now opts
into bounded 64-packet processing batches. Each original packet is decoded and
CRC-checked, raw bytes are saved unchanged, and only clean consecutive compatible
packets share the vectorized assembly. The first packet establishes its original
Vmid reference and time epoch. Any header/sequence/boot/session/flags/tag/reset/
timestamp concern falls back to the original individual path, retaining exact
problem reports and intact-prefix callback boundaries. Force Calibration and
other clients keep the default individual assembly behavior.

Live frames now refresh every 50 ms rather than 250 ms. The GUI caches the frozen
per-run loading-rate indicator, reuses the run backend for gate labels, and avoids
queuing unchanged status messages on each poll. There is no sample dropping,
averaging, force-model change, firmware change or result-file migration.

Evidence (offline and paced replay, not live hardware validation):

- On a 20,000-packet prefix from the actual hardware recording, individual assembly
  took 2.2521 s and batching 0.1585 s (~14.2x faster). Every decoded sample array
  is exactly equal, including timestamps.
- The full V2/drift accumulation plus 581 live-frame snapshots processed the
  29.4682 s / 148,892-sweep / 148,868-packet recording in 7.9448 s (~3.71x real-time
  headroom, excluding serial I/O and GUI painting). Parameter, drift and corrected
  forces are bit-identical to full replay.
- A paced replay of 12,000 real packet bytes at 5,050 packets/s, through the real
  background receiver and Force Display processing, had at most 192 packets of
  processing backlog and 88.7 ms age of the latest published force frame. Its
  capture and stop handshake were valid. This is a short host benchmark, not a
  hardware press-to-screen measurement or a sustained-throughput ceiling.
- New tests in `test_capture_batching.py`, `test_live_display_latency.py` and
  `test_gui_live_display_latency.py` cover exact data/force/drift replay, 13 fault
  classes and counter wraps, callback-prefix equality, raw recording bytes,
  fast refresh, cached indicators and status coalescing.
- Hardware still needs a long live run at the same requested 4.8 kHz, checking
  press response and the final receive-queue diagnostics after restarting CapTest.


Latency follow-up validation on the final files:

- Focused capture, force/replay, stop, batching and GUI checks: **84 passed**.
- `python -m pytest CapTest/tests -q -rs -o junit_family=legacy
  --junitxml=<temporary report>`: **1036 passed, 13 skipped, 5 xfailed, 0 failed**
  (807.96 s). The 13 skips are unchanged Bash checks because Bash is unavailable;
  75 existing pyqtgraph deprecation warnings remain.
- `python -m pytest pzt-force-engine/tests -q`: **129 passed, 0 failed** (3.87 s).
  Combined: **1165 passed, 13 skipped, 5 xfailed, 0 failed**. All 20 newly added
  latency/batching regression cases pass; existing tests were not weakened.
- Original line endings, Python compilation and `git diff --check` pass.
  No commit or push was made. CapTest must be restarted to load the changes.
  Sustained live hardware press-to-display latency still needs confirmation.


### 2026-12-08: saved drift-fit reuse and slice 1b

User authorized saved drift-fit reuse (section 1.6), then the next original phase,
slice 1b. Implemented JSON validation/discovery with latest matching fit selection,
fresh session priority, persisted opt-out, age/source display and recording, and
V1/V2 exact replay coverage. Existing format-3 display fits are discoverable;
older formats are reported obsolete without migration. No source is rewritten.

The 7953 Settings form no longer exposes SPI/gap/first-clock delay/park. Independent
remembered controls now belong to V1 Fit Auto and Manual, each Off-state panel,
Force Calibration and the existing Force Display workflow. Capacitance/Off-state
jobs send their own SPI before acquisition. Exports use the frozen capacitance
snapshot, retain park in the signature, and check raw burst headers before adding
results so mixed timing cannot be relabelled. The calibration shortcut to measure
electrical inputs explicitly uses Manual timing; streaming uses calibration timing
and still scans 50 routes. Legacy settings seed capacitance timing; ADC124 is unchanged.

Scope has a first-clock-delay control and remembered timing. V2 remembers its
SPI/lag matrix, first-clock delay and park frames. Protocol inventory found capv2
has mandatory guard plus independent Lag_m/Lag_l, with no separate gap_ns or
park_us field: those existing controls retain their meaning; no firmware change
or artificial command field was added. Scope/V2 leave their clock on completion
and cancellation, with the board parked; the next workflow sets its own SPI.
This intentionally replaces restoring the removed global setting.

Existing GUI tests changed only their moved-widget/persisted-state expectations
and the explicit removal of global SPI restoration. New tests cover independent
tab snapshots, legacy settings, persistence, worker locking, actual measurement
SPI/gap/first-clock-delay/park, unchanged calibration scan size, exports after
another workflow, mixed raw timing refusal, Off-state timing and Scope commands.
Full-suite results will be recorded after the final run. Hardware timing and
physical saved-fit stability remain unverified here; firmware stays at 1.12.0.

Validation follow-up: the first full run was 1075 passed, 2 failed, 13 skipped,
5 xfailed (1090.24 s). One failure was the intentionally removed Settings SPI
widget still referenced by a Scope GUI test; its actual-divider assertions now
use the Manual timing panel, and Scope assertions remain. The other was the
existing 90 s wall-time bound for the 60 s / 4.8 kHz virtual-clock drift workflow;
the saved fit itself was valid. The worker no longer adds a 2 ms wall-time pause
on each virtual-clock drift poll. It still yields, keeps every simulated visit,
and retains pacing for interactive/real-clock simulation and the hardware path.
No timeout or integrity assertion was relaxed. The focused follow-up was 35
passed in 80.11 s; the long workflow call took 70.87 s. An earlier isolated run
before the pacing change passed in 85.59 s. Exploratory combined Qt runs also
hit a Windows native access violation; repeated GUI checks passed (69 tests,
then 43 after the scrolling fix). Final full coverage is being rerun as two
disjoint file groups, with every collected test included.

Final validation on the frozen implementation:

- Full CapTest coverage rerun as two disjoint file groups via `python` and
  `pytest.main`, equivalent to `python -m pytest` with those file lists:
  571 passed / 4 xfailed (473.72 s), and 506 passed / 13 skipped / 1 xfailed
  (511.64 s). **Combined: 1077 passed, 13 skipped, 5 xfailed, 0 failed**.
  The 13 skips are unchanged Bash-unavailable flashing tests; all 75 warnings
  are the existing pyqtgraph deprecations. JUnit case identities were compared
  to the original full collection: all 1095 cases included exactly once, with
  zero missing/extra cases and no failures/errors. Both previously failing
  tests passed in this full rerun; the 90 s bound remains unchanged.
- Full pzt-force-engine: **129 passed** (4.23 s).
- Total passing tests across both suites: **1206**. No firmware changes, result
  migration, commit or push. `compileall` and `git diff --check` passed; the
  existing CRLF/LF working-tree conventions were retained. Auto/Manual controls
  were visually inspected offscreen; scrolling keeps the taller timing forms
  reachable and the Off-state fields at their normal height.
- Hardware still needs the sustained streaming ceiling, five-route base sweep,
  known-weight/d33 comparison at several rates, per-tab timing review and saved
  drift-fit stability across real reconnects. R_l and settled-V_inf defaults
  remain the later slices' work. Slices 2–4 have not started.


## Slices 2–4 implementation record (2026-12-09)

- Slice 2 added per-sensor V2 R_l controls and reset actions, source and uncertainty
  labels, minimum-rate checks, and replay export with source identity. R_l overrides
  are scoped to the board instance, origin, connector, array label and package.
  A changed R_l invalidates drift compatibility and retains the V_inf key.
- Slice 3 added Calc V_inf, a history per acquisition key, a fresh consistency check
  before Start, and drift fitting after settling and averaging. Partial packages
  display only usable included sensors. Missing channels are named in the plots
  and left blank in CSV. The sum keeps the saved package d33. The provisional
  thresholds use the values in section 3.1. The simulator has an optional slow
  voltage term for continuous Force Display and V2 Fit. Calibration and the
  low-level diagnostic session retain their existing startup behavior.
- Slice 4 added the unloaded Lag_l sweep to V2 Fit. The solver holds the current
  electrical coefficients fixed and fits the exact voltage model. Reports retain
  settled V_inf, per-lag diagnostics, short-lag and full-range fits, and sensitivity
  to omitting the first second. An informative profile lower bound can become the
  default when a point estimate is unavailable. Profile intervals assume Gaussian
  weighted independent residuals and use variance inflation and a local Jacobian
  for the standard error. The latest file validates the fit against the fixed
  electrical parameters before applying it. Existing package calibration and
  electrical coefficients retain their identity.
- At the shortest lags, the frozen frame cap cannot provide enough elapsed time
  for the provisional settling and averaging windows. These records report
  NOT_SETTLED and are excluded. A sweep without valid short records cannot
  establish short-versus-long agreement. Hardware data should guide any adjustment
  to the settling settings. Firmware 1.12.0 uses the existing acquisition commands.
- Existing display UI tests now acquire V_inf for their selected timing before
  starting. A dedicated simulator test exercises the default windows. The earlier
  90-second high-rate drift regression continues to test stop and fit behavior.


The two CapTest groups and the final GUI rerun cover all 1,132 collected cases.
There were **1,114 passes**, 13 existing Bash-dependent skips and five existing
expected failures. The force engine passed all 129 tests. The Qt layout was
verified offscreen with the V2 controls visible. Hardware validation remains
open for sustained sampling, known-weight agreement, settling thresholds, and
the reliability of R_l estimates on the real sensors.
