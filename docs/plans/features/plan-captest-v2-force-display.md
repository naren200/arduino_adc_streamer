# CapTest TestBoard_7953: V2 force calculation, shared Force Calibration, and Force Display method selection

Status: Slices 0–12 implemented (2026-12-07), simulator-tested only; hardware verification (section 13) is pending.

Plan history: Proposed 2026-12-03. Revised the same day after an independent review, again on 2026-12-04 with the user's decisions, a third time on 2026-12-04 after a second review (section 15.2), a fourth time the same day with the user's Force Display start-up decision (section 15.3), and a fifth time after a third review (section 15.4). **Ready for implementation** (user, 2026-12-04). Slice 0 is implemented. No open question blocks the remaining implementation: the numeric values (Q18, Q19) are tested on hardware after implementation, with the defaults given here. Several results are simulation-only and are listed as pending validation in section 15.2. Section 10 gives the implementation order and the rules for the coding agent.

Decisions in force:

- **Initial testing runs with the noise gate off** (threshold 0, both tabs). The gate stays configurable for later testing (section 6).
- **Force Display starts after a short settle** (3 s), with no drift test. A separate **Fit drift** button, with a user-set duration, fits the drift before the display, and a **Drift correction** check box applies it or not (sections 3.7 and 7.4; Q21).
- **Force Calibration keeps one combined procedure** for its unloaded step and trial pretests: settle, baseline, drift fit, independent verification, then a common `t0` (section 3).
- **Q13** gate rule, revised by simulation: a step adds zero force when **both** its samples lie in the baseline band (section 6.1).
- **Q14** limits: L1–L7 are in section 14. L2, L3, L5 and L6 were redefined by the second review.
- **Q15** the capture path is assumed to have the same switch delay as `capv2`. No firmware change; the added uncertainty is specified in section 2.3.
- **Q16** array labels per connector, with stored branches per (connector, label) (section 8.4).
- **Q-obsolete** files from before this plan are obsolete and are not migrated (section 8.5).

Scope: Python only, covering the shared engine and CapTest. Firmware does not change. The board runs firmware 1.12.0 (flashed by the user; confirmed 2026-12-04). Force Calibration and Force Display keep the existing continuous capture protocol 1 (`capcfg`/`capstart`) and its 50-route physical scan.

Depends on:

- [CapTest TestBoard_7953 v2 measurement plan](plan-captest-testboard7953-v2.md). Its `v2_test` workflow fits `C_pz`, `C_d0` and `k_cd` per route, with `C_d(V) = C_d0 * (1 + k_cd * (V_ref - V))`, model revision `testboard7953-v2-redistribution-rc-2`. Its `V_inf` is a fit-time quantity only (section 3).
- [CapTest force calibration plan](plan-CapTest-Force_calibration.md). Force Calibration (d33 fit, unloaded drift) is in sections 6–6.5, Force Display in 6.7, and source selection in 6.8. The V1 calculation keeps its current increments, with the noise gate (section 6), the start-up procedures (section 3) and the array labels (section 8.4) added. Files from before this plan are obsolete (section 8.5).

## 1. Goal

1. Add a force term to the v2 voltage model. For each sensor sample, invert the measured `V_next` to get the force increment `F_delta`.
2. Express the V2 result as a **charge-equivalent stream** (`d33_eff * F_delta`, in C), in the same role as the V1 charge proxy. One **Force Calibration** tab then serves both methods: d33_eff fit, drift and polarity check. One **Force Display** tab shows force for either method.
3. Add a **Calculation method** selector (V1 / V2) to Force Calibration and Force Display. In each tab, **Load force inputs** and **Use latest measurements** load the electrical parameters of the selected method.
4. Select the Array and PZT package after loading parameters. Only packages whose five routes passed that method's electrical fit can be selected.
5. Start every force capture by measuring the per-route baseline (`V_inf` in V2) after a settle, and set a common origin `t0`. `V_inf` is not a fixed fit parameter. Nothing before `t0` is calculated or displayed as force.
   - **Force Display** waits only the settle (3 s). Drift is fitted separately, on request, with the **Fit drift** button, and applied or not with the **Drift correction** check box (3.7, 7.4).
   - **Force Calibration** uses the combined procedure (section 3): it also fits and independently verifies the per-route drift before `t0`.
6. Add a user-defined noise gate, 0–5 LSB, default 0 (off) for initial testing. A step whose two samples are both still at the baseline adds zero force; the integration itself continues (section 6). It applies to V1 and V2. The threshold is also shown as an **Equivalent 1-channel loading rate** (section 6.2).
7. Standardize the CapTest tab names (section 9, approved).
8. Record which physical array, by its printed label, is on each of the two flex connectors, in every fit, calibration and force file (section 8.4).
9. Make no attempt to read result files from before this plan: they are reported obsolete and the measurements are repeated (section 8.5).

## 2. Force model

### 2.1 Equations (as specified)

Symbols and units follow the v2 plan. `T_l`, `T_m` and `V_inf` are per route; `T_l` and `T_m` are per transition. `C_tot` and `gamma` use `C_d(V_t)` (model revision 2).

```text
Exp_Rl   = exp(-T_l / (R_l * C_pz))
Exp_Reff = exp(-T_m / (R_eff * C_tot(V_t)))
gamma    = C_pz / C_tot(V_t)
a        = gamma * Exp_Rl * Exp_Reff                 (retained fraction per visit; 1 - a is the reset loss)

V_next[F=0] = V_inf - a * (V_inf - V_t)              (existing predict_next)

Delta_t  = T_l + T_m                                 (s; sensor acquisition to next acquisition)
Jf_t     = F_delta / Delta_t                         (N/s; force rate, constant over Delta_t)

V_next  ≈ V_next[F=0] + d33_eff * Jf_t * K_t
K_t      = (1 - Exp_Reff) * R_eff + gamma * (T_l / C_pz) * Exp_Reff        (Ω)
```

The `/Delta_t` in the first form of the original request was a typo, confirmed by the user (Q1). `d33_eff*Jf_t` is a current in A.

**Where `R_l` enters.** `R_l` is an applied input (default 10 GΩ; the 2026-11-24 hardware fit used 1 GΩ). It enters `Exp_Rl` in `V_next[F=0]`, and through `R_eff = R_l || R_m` both `Exp_Reff` and the connected term of `K_t`. The approximation replaces only the exact disconnected response `R_l * (1 - Exp_Rl)` with `T_l / C_pz`, so that term does not use `R_l`.

**Bound on the approximation.** Let `x = T_l / (R_l * C_pz)`. Then `R_l*(1 - exp(-x)) / (T_l/C_pz) = (1 - exp(-x))/x ≈ 1 - x/2`, so the disconnected term is overstated by about `x/2`.

- With the measured A1:0 values (105 pF, 1 GΩ, so `R_l*C_pz` = 0.105 s), a 255 µs sweep gives `x ≈ 0.0024`, an error of about 0.12 %.
- A sweep with 1.5 ms added lag gives `x ≈ 0.017`, about 0.9 %.
- The scan permits lags up to 1 s, where `x` is about 10 and the approximation fails.

At Start, compute the largest `x` over the package routes for the actual scan. Refuse Start when `x > x_max`, show the largest supported lag, and record `x_max` and the largest `x` (limit L4, section 14).

Record `FORCE_MODEL_REVISION = "testboard7953-v2-force-1"` (approximate leak term) in every snapshot and recording.

### 2.2 Inversion and charge-equivalent stream

For every linked transition `t -> t+1` of a route, `V_t` is the measured voltage and `V_meas = V_{t+1}`. `s` is the board polarity × the route's relative polarity.

```text
r_t       = V_meas - V_next[F=0]                (V; model residual)
c_t       = Delta_t / K_t                       (F; residual-to-charge factor, varies with timing and voltage)
dQ2_t     = s * c_t * r_t                       (C; equals d33_eff * F_delta_t)
F_delta_t = dQ2_t / d33_eff                     (N)
F(t)      = sum of accepted F_delta from t0     (N; section 2.4 defines the first transition)
```

`dQ2` takes the role of V1's per-visit `dq`, with the same units and sign convention. `c_t` takes the role of V1's constant `C_total`. It is per visit, because it depends on `T_l`, `T_m` and `C_tot(V_t)` (section 5.2).

Short-step check, used in tests: when `T_m << R_eff*C_tot`, `K_t ≈ (T_m + T_l*Exp_Reff)/C_tot ≈ Delta_t/C_tot`, so `c_t ≈ C_tot(V_t)`.

**Retained fraction and reset loss, both methods.** Sections 3 and 6 use the same two quantities for V1 and V2, evaluated at the route's start-up baseline:

| Quantity | V2 | V1 |
| --- | --- | --- |
| Retained fraction `a` (dimensionless) | `gamma * Exp_Rl * Exp_Reff` at `V_t = V_inf` | the slope of the V1 prediction at its baseline: with `d = v_d - V`, `predict` gives `d_next = exp(-tc/tau) * ((1 - c0 - c1*d)*d + qv)`, so `a_V1 = exp(-tc/tau) * (1 - c0 - 2*c1*d*)` at the start-up level `d*` |
| Reset loss | `1 - a` | `1 - a_V1` |
| Charge factor `c` (F) | `c_t = Delta_t/K_t` at `V_inf` | `C_total` |
| Residual bias from a baseline error `ε` (V) | `(1 - a)*ε` | not applicable: the V1 residual does not use the start-up level, which only centres the gate band |

`a` is never used where `1 - a` is meant, or the other way round. Every positive limit that divides by a gain uses `abs(d33_eff)`.

### 2.3 Timing source (V2 only; V1 timing unchanged)

The V2 fit derives `T_m` and `T_l` with a configuration-specific switch-delay estimate (`v2/switch_delay.py`). That estimate combines:

- the software CS-store-to-TDR time and the launch time, both measured by `capv2timing`;
- `PCSSCK` and `SCKDIV`, read back from the LPSPI CCR;
- the duty-cycle term.

It is reported with an uncertainty and lists the latencies it cannot verify. Capture (`capture.py`) uses `protocol.mux_select_delay_s = first_clock_delay + 1.5/f_SPI`. Both use the second-falling-edge convention, but the delay estimates are not equivalent. V2 force must use the same estimator as the V2 fit:

1. **At Start (V2)**, before the start-up procedure, run `capv2timing <adc>` for each ADC of the package at the scan's SPI clock. This needs firmware ≥ 1.12.0; older firmware refuses V2 Start with "flash firmware 1.12.0". Compute `delta_v2` per ADC with `switch_delay.estimate`, using the same configuration and revision as the fit, with its uncertainty `σ_sd` and unverified-latency list. A V2 parameter record fitted with the legacy estimate is obsolete (8.5).
2. **Per visit**, recompute from capture's raw timestamps: `T_m = ts_rel - ts_conn - delta_v2` and `T_l = ts_conn + delta_v2 - previous ts_rel`. Do not reuse capture's `tc` and `toff`, which contain the legacy delta. V1 keeps `tc` and `toff` unchanged.
3. **Capture-path timing equivalence: an assumption (Q15, option (a)).** `capv2timing` measures the software launch of the `capv2` frame code. The capture loop is different firmware code, and its timestamp-to-CS-fall relation is not characterised. The plan **assumes** that the capture path has the same software terms as `capv2`. No firmware change is made.
   - **Added uncertainty.** The assumption carries `σ_cap = 50 ns` (1 SD), about 30 CPU cycles at 600 MHz. It is combined with the estimator's own uncertainty: `σ_delta = sqrt(σ_sd² + σ_cap²)`. The CCR-derived terms are the same LPSPI configuration at the same clock; the start-up reads the CCR back to confirm this.
   - **Record.** Every snapshot and recording stores `timing_equivalence: "assumed"`, `σ_cap`, `σ_sd` and `σ_delta`.
4. **Effect of a delta error, and its limits.** A delta error `δ` changes `T_m` by `δ` and `a` by `δa`; `K_t` is dominated by its `T_l` term and barely changes. The residual error is `δa*(V_inf - V_t)`. Under **restricted conditions** this is a pure gain error of `δa/(1 - a)` times the force, which Force Calibration absorbs into `d33_eff`. For A1:0 that is about 0.46 % for 40 ns and about 0.6 % for `σ_cap`. The conditions are:
   - `δa` is the same at every voltage visited. `C_d(V)` makes `a` and `δa` depend on `V_t`, so the error differs between loading and unloading, and with the operating voltage.
   - All routes have the same `δa/(1 - a)`. Otherwise the package error depends on how the load is distributed across the routes, which one `d33_eff` cannot absorb.
   - The deviation recovers completely. The sum of deviations equals the injected signal over `1 - a` only when the deviation returns to the baseline; a reading taken during a transient carries an extra boundary term.
   - Calibration and display use the same scan and timing (the scan signature is in the basis, 4.2).

   The plan therefore does **not** claim that calibration absorbs the error. Limit L6 bounds the part that remains after calibration, and the tests in item 6 measure it.
5. **Record** in snapshots and recordings: `delta_v2` per ADC with method, revision and uncertainties (item 3); the CCR read back; the capture legacy delta, for reference; and the per-visit `T_m` and `T_l` provenance.
6. **Tests.**
   - **Real paths.** The capture assembler processes simulated chunks, and `switch_delay.estimate` processes a simulated `capv2timing` reply, both from `simv2` and the capture simulator, with no shared assumed delay injected. The resulting `T_m` and `T_l` must match the simulator's ground truth within the reported uncertainty, and the V1 `tc` and `toff` must be unchanged.
   - **Sensitivity matrix.** Inject a capture-path delay offset of ±σ_cap and ±2σ_cap into the simulated capture, calibrate `d33_eff` on a reference loading, then measure the remaining force error over:
     - operating voltage: deviations up to ±1 V from `V_inf`, across the span;
     - loading rate: 0.25, 1 and 10 N/s;
     - direction: loading and unloading, positive and negative deviations;
     - route contributions: one route; five equal routes; a centre-dominated split (0.6 centre, 0.1 for each other route) with the centre route of opposite polarity, as on the board (memory note `testboard7953-center-sensors`);
     - recovery: complete, and a reading taken mid-transient.

     L6 is evaluated on this matrix.

`T_l` in the full scan is about one sweep period, far longer than the `v2_test` fit range (`Lag_l` ≤ ~50 µs). A value outside the parameter record's `t_l_range_s` or `t_m_range_s` raises a **timing extrapolation** warning, which does not block (H4).

### 2.4 Validity, linkage and the t0 boundary

A transition contributes only when all of these hold:

- Both samples are `valid`.
- The timestamps increase.
- `T_m > 0`.
- There is no capture problem between the two samples.
- Its later sample is after `t0`, and its earlier sample is the route's seed or a later sample.

**t0 boundary rule (one rule for live calculation, recording, CSV export and replay):**

1. `t0` is the timestamp of the last sample of the scan sweep that completes the qualifying start-up check (3.3), or, in Force Display, the sweep that ends the settle (3.7). It always falls on a sweep boundary.
2. Each route's **seed** is its last valid sample with timestamp ≤ `t0`. It must lie in the final sweep, or later than the route's last capture problem. If no such sample exists, the Force Calibration start-up continues to the next check; the Force Display and press-check starts extend the settle sweep by sweep until every route has a seed, and give up with a capture error after 1 s more.
3. The seed carries `F = 0`. Its code is the predecessor for the first gate comparison (6.1).
4. The first counted transition is seed → the route's first valid sample after `t0`. It is counted **in full**, with its whole `Delta_t`, even though the interval straddles `t0`; there is no partial weighting.
5. The recording stores `t0` and, per route, the seed's sample index and timestamp. Replay starts from those seeds without recomputing them. The CSV's first row per route is the seed, with `F = 0`.

This matches V1's rule of no integration across gaps. Clipping (code 0 or 4095) gives the V1 clipping warning. A voltage outside the record's fitted voltage range `v_fit_range_v` gives a **voltage extrapolation** warning, which does not block.

### 2.5 C_d(V) validity

`C_d(V) <= 0` is mathematically invalid, not an extrapolation. The engine raises `ModelError` there. Policy: a V2 route record is usable for force only if `C_d(V) > 0` over the whole ADC span `[0, V_span]`. Check this when the record is loaded, since `C_d` is linear and only the two endpoints need checking. Otherwise the package cannot be selected, with the reason "C_d(V) not positive over the ADC span". The runtime then cannot reach an invalid `C_d`. The engine check stays as a safety net: if it raises, the transition is excluded, counted, and shown as an error.

## 3. Start-up and drift fitting

The previous per-route slope test is withdrawn. With its parameters and 0.5 LSB noise, the allowed slope was about 0.000165 LSB/s, while a one-second slope estimate has about 0.028 LSB/s statistical uncertainty, so stationary simulations timed out (second review). In its place, the existing adaptive unloaded-drift workflow (`force_session._check_linear_pretest` with `force_zero.analyse_linear`: 10 s settle, 30 s minimum, check every second, 120 s timeout) is extended into the Force Calibration start-up procedure (3.1–3.6). There is one implementation, used by:

- the Force Calibration unloaded step (mode `unloaded_only`);
- each weight trial's pretest (mode `continuous_to_weight`).

Force Display does not run it at Start. It uses a short settle, and an optional drift fit started by the user (3.7; Q21, 2026-12-04).

`V_inf` and the drift correction are never taken from a parameter file. In Force Display, a drift fit made earlier in the same session may be applied, rebased to the new `V_inf` (3.7).

### 3.1 Why baseline and drift belong together

In V2, a baseline error `ε` gives a residual `(1 - a)*ε` every visit: a constant charge rate of `c*(1 - a)*ε*f_visit`. For A1:0, at 3.9 kHz and `abs(d33_eff)` = 600 pC/N, that is about 0.033 N/s per LSB of `ε`. A drift fit on the same frozen baseline measures exactly this rate, together with any physical drift, and the correction removes both. The baseline therefore needs to be stable, not exact to a small fraction of an LSB, provided the correction is fitted against the same frozen `V_inf`. V1 has no `V_inf` term; its stable levels are recorded as evidence and centre the gate band.

### 3.2 Procedure

At each check time `t` (every 1 s from the 30 s minimum):

**Windows at check time `t`**, with the current fit length `L_f` and check length `L_c`:

```text
check    = [t - L_c,            t       ]
fit      = [t - L_c - L_f,      t - L_c ]
baseline = [t - L_c - L_f - 2,  t - L_c - L_f]      (2 s; may overlap the end of the settle)
```

A check is made only when the fit window starts at or after `t_settle`. At the defaults (`L_f` = `L_c` = 10 s, `t_settle` = 10 s) the first check is at 30 s, the existing minimum. `L_f` and `L_c` only grow, never shrink, within one run: after a check where P fails, `L_f` moves to the next step of its ladder (10, 20, 40, 80 s); after a check where R fails, `L_c` moves to the next step of its ladder (10, 20, 40 s). Both may grow after the same check. A longer window is used as soon as the data since `t_settle` allow it.

1. **Settle.** Samples before `t_settle` = 10 s are not used for fitting, as in `force_zero.UNLOADED_SETTLE_S`; only the baseline window may reach back into its last 2 s. The status line reads **Start-up: settling — do not touch the sensors**.
2. **Baseline.** Per route, `V_inf` is the clipped mean (3.5) of the baseline window, in fractional LSB. It is frozen for this check's charge calculation. V1 records its stable level the same way.
3. **Fit.** Per route, compute the charge stream with the frozen baseline and fit its drift rate over the fit window, using the `analyse_linear` sampling: cumulative charge interpolated at 0.5 s blocks, then a least-squares line. `analyse_linear` now splits its window into equal halves; it is extended to take explicit fit and check boundaries (`fit_start`, `fit_end`, `check_end`), keeping its interpolation, block grid, `polyfit` and half-window comparisons unchanged. With equal, contiguous windows it reproduces the current function bit for bit.
4. **Verify.** Apply the frozen rate to the later, independent check window, and compare the two halves of each window, as `analyse_linear` does now (each window halved on its own boundaries).
5. **Qualify** with the statistical criterion of 3.3.
6. **Freeze and start.** On the first check that qualifies, freeze `V_inf` (V1: stable levels) and the drift rates, set `t0` (2.4), and begin force. With the gate on, the applied correction is the gated fit of 6.4 on the same windows, which may be `insufficient_evidence` and off; qualification itself always uses the ungated stream.

**Adaptive extension and timeout.** If no check qualifies, the windows slide with the data, as now, and the fit window may grow. At `T_startup_max` = 120 s the run stops: **Start-up did not qualify within 120 s: route ADC:ch drift changed / package resolution not reached / package precision not reached.** The state is `timed_out`, or `insufficient_evidence` when only R was failing at the end. The raw capture and the start-up record are saved, with no force. Cancelling parks the board and saves the same record with state `cancelled`. Touching a sensor makes the next checks fail stationarity, so qualification moves later.

**Prompts.** During the procedure, the tab shows per route: the baseline, the fitted and check rates in mN/s with their uncertainties, and the change-test result. It also shows the package resolution `R` and precision `U_corr` against their limits, the fit- and check-window lengths in use, and the elapsed time against 120 s. Then **Start-up complete after 47 s: force from t0**.

### 3.3 Qualification: statistical, budgeted over routes

All quantities are charge rates (C/s) unless stated, with `s_i` the route sign from 2.2.

**Uncertainties.** For each route and window, the rate's standard error comes from a moving-block bootstrap of the 0.5 s block increments of cumulative charge: blocks of four increments (2 s), 200 resamples, fixed seed, refitting the same line each time. This keeps the existing sampling and accounts for correlation in time. The same is done on the **package stream** `Q_pkg = Σ Q_i`, which carries every cross-route covariance directly instead of assuming independent routes. The route streams `Q_i` are already signed: `s_i` is applied once, in each increment (2.2; V1's `fm.accumulate` applies `route_polarity`, and `GroupCharge.per_route_q` holds signed charge). The package sum must not multiply by `s_i` again. The test includes the centre route of opposite polarity.

**Budget.** The package budget `B` = 0.02 N over `T_ref` = 60 s (L3) is split into a systematic part and a statistical part. Neither part is given whole to any one route:

- `B_sys` = 0.01 N, for real non-stationarity. Per route, `A_i = abs(d33_eff) * (B_sys/5) / T_ref`. Five linear shares cannot exceed `B_sys` whatever the correlation between routes.
- `B_stat` = 0.01 N, for the uncertainty of the frozen correction, assessed on the package stream.

**Confidence.** Two-sided. `z_p` = 1.96 (95 %) for package quantities. `z_r` = 2.58 (99 %) per route, so the five route tests of one check hold together with at least 95 % confidence (Bonferroni). These levels are **per check**. The procedure looks again every second and stops at the first check that passes, so no overall confidence level is claimed for the qualification; the number of checks made is recorded, and slice 3 measures the pass rate of a known drift change by simulation.

**What the tests show, and what they do not.** S1 and S2 accept a rate difference up to the allowance plus a statistical margin, so a larger uncertainty lets a larger change pass. They are **change-detection tests**: a pass means *no significant drift change detected*, not that the true change is within `B_sys`. For example, package uncertainties equivalent to 4.7 mN (fit) and 13.4 mN (check) over 60 s let a 30 mN change pass S2, and P passes too (third review). Two further items close this gap honestly:

- **R, resolution.** The tests must be able to see a change of a stated size: `R = z_p * σ_δ,pkg * T_ref / abs(d33_eff) ≤ R_max`. Until R passes, the check is not qualified; at the timeout the result is `insufficient_evidence`, with no force, saved like a timeout.
- **D, demonstrated bound.** Every check records `D_pkg = (abs(δ_pkg) + z_p*σ_δ,pkg) * T_ref / abs(d33_eff)`, the 95 % upper bound of the true package drift change over `T_ref` on that check. A qualified check has `D_pkg ≤ B_sys + 2*R_max`. The status says `within_B_sys` only when `D_pkg ≤ B_sys`; otherwise `change_not_detected`.

`R_max` defaults to 30 mN. Scaled from the simulation below (package `σ` about 14 mN for a 10 s window, falling as the inverse square root of window length), `z_p*σ_δ,pkg` is about 29 mN with a 70 s fit and a 10 s check, falling to about 22 mN with a 20 s check, so 10 mN is not reachable within 120 s at gate 0. A qualified start-up therefore guarantees a demonstrated bound of at most 70 mN, and usually reports less. This is the honest limit at gate 0; Q18 revisits it.

**Criterion.** A check qualifies when all four hold:

- **S1, route change test.** For every route: `abs(δ_i) ≤ A_i + z_r*σ_δ,i`. Here `δ_i` is the check rate minus the fitted rate, and `σ_δ,i = sqrt(σ_fit,i² + σ_check,i²)`, since the windows are independent. The same test applies to the early-versus-late halves of each window.
- **S2, package change test.** `abs(δ_pkg) ≤ 5*A_i + z_p*σ_δ,pkg` on the package stream.
- **R, package resolution.** As above.
- **P, package precision.** `U_corr = z_p * σ_fit,pkg * T_ref / abs(d33_eff) ≤ B_stat`: the 95 % error that the frozen correction alone adds over `T_ref`.

When R fails, the check window grows as well (10, 20, 40 s), within the data available; when P fails, the fit window grows (3.2).

Before `d33_eff` is calibrated, the initial d33 is used and labelled.

**Integrated measurement noise is outside the budget.** `B` limits the error of the **drift correction** only. It does not limit the total force seen at rest. Even with no drift, per-visit noise integrates as a random walk, about `c*(1 - a)*σ_v` per visit. The procedure reports `σ_walk,pkg(T_ref)`, extrapolated from the package stream's check window (random-walk assumption, recorded). At gate 0 it is about 16 mN (1 SD) for the package over 60 s, so the total rest force is expected to exceed 0.02 N often.

The H3 rest test is a **consistency check**, not a 0.02 N limit: `abs(F_pkg(T_ref)) ≤ D_pkg + z_p*sqrt(σ_corr,pkg² + σ_walk,pkg²)`, where `σ_corr,pkg = U_corr/z_p`. With `σ_walk` = 16 mN, `U_corr` = 10 mN and `D_pkg` = 10 mN, it allows about 43 mN.

**Feasibility (simulation, 2026-12-04; pending hardware validation).** Simulated with A1:0 values, gate 0, white 0.5 LSB noise and quantization, five independent identical routes, a 10 s fit window and 60 seeds:

- The fitted-versus-check rate difference, extrapolated over 60 s, had an RMS of 8.7 mN per route. A single frozen correction's error is about 6 mN per route, and about 14 mN for the package, so `U_corr` ≈ 27 mN.
- Because `σ_fit` falls as `L_f^(-1/2)` for a random walk, meeting `B_stat` = 10 mN needs `L_f` ≈ 70 s, so start-up takes about 95 s of the 120 s allowed.
- The integrated noise alone gave 7.3 mN RMS per route and 16 mN RMS for the package over 60 s.

These figures apply to the Force Calibration procedure. Force Display no longer waits for them: its drift fit reports `U_corr` for the duration the user chose (3.7).

Routes with larger `C_pz` (`c` about twice as large for 236 pF) or real low-frequency noise will take longer or time out. L2 and L3 are therefore to be revisited after the first hardware tests (Q14). The structure of the criterion stays the same.

### 3.4 Settings (all recorded in the start-up record)

| Setting | Default | Notes |
| --- | --- | --- |
| `t_settle` | 10 s | as `force_zero.UNLOADED_SETTLE_S` |
| baseline window | 2 s | before the fit window; clipped mean (3.5) |
| fit window `L_f` | 10 s, ladder 10/20/40/80 s | grows only when P fails |
| minimum duration | 30 s | as `force_zero.UNLOADED_MIN_DURATION_S`; follows from the windows (3.2) |
| check interval | 1 s | as now |
| `T_startup_max` | 120 s | as `force_session.LINEAR_SETTLE_TIMEOUT_S` |
| block / bootstrap block | 0.5 s / 2 s, 200 resamples, fixed seed | 3.3 |
| `z_r`, `z_p` | 2.58, 1.96 | 3.3 |
| `B`, `B_sys`, `B_stat`, `T_ref` | 0.02 N, 0.01 N, 0.01 N, 60 s | L3; drift-correction error only |
| `R_max` | 30 mN over `T_ref` | 3.3 R; Q18 |
| check window `L_c` | 10 s, ladder 10/20/40 s | grows only when R fails |
| clipped mean | `k` = 5, MAD floor 0.5 LSB, maximum 2 % dropped | 3.5 |

The previous settings `T_min`, `W`, `S`, `k*SE_diff`, `d_min`, `slope_max` and `se_max` are removed.

### 3.5 Baseline estimator: clipped mean

Neither the plain median nor the plain mean is accurate enough:

- The **median** of quantized codes is itself an integer code, or a half code. When the true level lies between codes, the median is wrong by up to 0.5 LSB, every time. With codes spread over 2000–2002 and a true level of 2001.3, it returns 2001.
- The **plain mean** resolves fractions of a code but is pulled by outliers: 1 % of samples at +20 LSB moves it by 0.2 LSB.

Simulation (2026-12-04, A1:0 values, 0.5 LSB noise, true level 0.3 LSB above a code, 1 s window, 1 % of samples raised by 20 LSB, three seeds): median −0.30 LSB in every seed; mean +0.16 to +0.18 LSB; clipped mean −0.03 to −0.004 LSB.

Per route and window:

1. `m` = median of the codes, `s` = max(1.4826 × MAD, 0.5 LSB), where MAD is the median absolute deviation from `m`. The 0.5 LSB floor stops a window that sits on one code from rejecting its neighbours.
2. Drop the samples with `abs(code - m) > 5*s`.
3. The estimate is the mean of the samples kept.
4. If more than 2 % of the window is dropped, that check fails for the route ("spiky signal"). The dropped count is recorded.

The same engine function replaces the medians in the V2 Fit baselines and settling windows (v2 plan, revision 3 proposal 1). An offline refit of five hardware sessions changed the fitted values by at most 0.17 % (v2 plan).

### 3.6 Start-up record

Format `captest-startup-drift-1` (8.5), for V1 and V2, replacing `captest-unloaded-drift-1`. It contains:

- the mode (`display_start` or `drift_fit` (3.7), `polarity` (4.4), `unloaded_only` or `continuous_to_weight`) and the settings (3.4, 3.7);
- per check: the windows, per-route `V_inf` (V1: level), rates, uncertainties, `δ` values, the S1/S2/R/P results and `D_pkg`;
- the number of checks made;
- at qualification: the frozen `V_inf`, rates, the gated fit (6.4) and its evidence status, `U_corr`, `σ_walk,pkg`, `t0` and the seeds (2.4);
- the state: `completed`, `timed_out`, `insufficient_evidence` or `cancelled`;
- the duration, the scan signature, the array labels, and the raw capture reference and hash.

The two Force Display modes record only what they do: `display_start` has the settle, the frozen baseline, the baseline warnings, `t0` and the seeds; `drift_fit` has the items listed in 3.7.

### 3.7 Force Display: quick start and the Fit drift button

Decided by the user on 2026-12-04 (Q21): the graphs must not wait for a drift test.

**Start.**

1. V2 only: timing (2.3).
2. **Settle** for `t_settle_display` = 3 s. The status line reads **Settling — do not touch the sensors**.
3. **Baseline.** Per route, `V_inf` (V1: the stable level) is the clipped mean (3.5) of the last 2 s of the settle. More than 2 % of samples dropped gives the warning "spiky baseline on ADC:ch" and does not stop the start.
4. **Freeze** the baselines, set `t0` at the sweep that ends the settle (2.4), and show force from `t0`.

There is no qualification. If a valid drift fit exists, it is attached to the run and the **Drift correction** check box (7.4) is enabled; otherwise the graphs show the force without drift correction.

**Fit drift.** A **Fit drift** button, with a **Fit duration** spin box: 10–600 s, default 30 s. It is enabled when a package is selected and the display is stopped.

1. V2 only: timing (2.3).
2. Settle and baseline as for Start (3 s, last 2 s).
3. Fit over the chosen duration, which starts at the end of the settle (total time: 3 s + the duration). Per route, the charge drift rate is the least-squares slope of the cumulative charge, against the frozen fit baseline `V_inf,fit`, sampled at 0.5 s blocks as in `analyse_linear`. With the gate on, the gated fit of 6.4 is used, which may give `insufficient_evidence`.
4. **Report, without blocking.** Per route: the rate in mN/s with its bootstrap uncertainty (3.3), and the first-half versus second-half rate difference with the S1 test result (*no significant change detected* or *drift changed*). For the package: `U_corr` and `R` over 60 s, the halves bound `D_pkg` with its status (3.3), and `σ_walk,pkg`. A large `R` is shown as *too noisy to judge drift change*. The user decides whether to use the fit, so different durations can be tried and compared.
5. Each fit is saved as a start-up record in mode `drift_fit` (3.6), with its raw capture, so fits of different durations can be compared afterwards. Cancel stops it and saves nothing as a correction.

The latest session fit replaces the previous session fit in the tab. **Updated by the user, 2026-12-08:** saved matching fits may also be rediscovered after restart/reconnect, with age/source shown and an opt-out control; see section 1.6 of the sampling-rate plan. A fit is **valid** for a later Start only when all of these still match:

- the **basis hash** (4.2) of the method's backend, which covers the electrical fingerprint, the model revisions, the board polarity and each route's relative polarity, and, in V1, the off-state leakage models applied and whether they are applied;
- the gain `d33_eff` and its source;
- the gate threshold;
- the scan configuration and timing (2.3);
- the array labels (8.4).

Changing a sign, or switching the V1 off-state correction or its model, therefore invalidates the session's drift fit.

Otherwise the check box is disabled, with the reason. Its age is always shown: "drift fitted 12 min ago (30 s fit)".

**Rebasing to the new baseline (V2).** Start measures a new `V_inf,start`, while the fitted rate belongs to `V_inf,fit`. In V2 the residual depends on the baseline: changing it by `δ = V_inf,start - V_inf,fit` changes every visit's charge by exactly `-s*c_t*(1 - a_t)*δ` (3.1). The applied drift increment per visit is therefore

```text
dQ_drift_t = gate_t * ( rate_fit * Delta_t  -  s * c_t * (1 - a_t) * δ )
```

The second term varies with voltage and timing: with the stated parameters, `c_t*(1 - a_t)` changes by more than a factor of two between 0.5 and 2 V. It is therefore computed per visit, at every threshold including 0, and `F_drift` is not a straight line in V2. This removes the error of the new 2 s baseline as well as the fitted physical drift. What remains is any change in the physical drift between the fit and the Start. `δ` per route is shown and recorded. V1 has no `V_inf` term, so its rate applies unchanged.

**Without a drift fit (V2).** The 2 s baseline has its own error. With 0.5 LSB white noise at about 3.9 kHz it is about 0.006 LSB (1 SD), which integrates as a straight line of about 0.2 mN/s per route: about 11 mN per route and 25 mN for the package over 60 s (1 SD; estimate, pending hardware). Physical drift adds to this. With the gate on, steps at rest add nothing, so most of it disappears.

**Settings** (recorded): `t_settle_display` 3 s (1–30 s); baseline window 2 s (no longer than the settle); fit duration 30 s (10–600 s); block 0.5 s; bootstrap as in 3.4; `z_r`, `z_p` as in 3.4.

## 4. Calibration identity, per-run baseline, and polarity

### 4.1 d33_eff

`d33_eff` (the original request called it `dk`) is the package charge sensitivity in C/N. Both methods calibrate it with the same Force Calibration procedure: known-mass trials, `fit_d33`, validation and gain status. The fitted value is stored **per method**. A value fitted for one method is never applied silently to the other. Without a fit, the method uses the **initial d33** field, labelled as such. Positive limits use `abs(d33_eff)`.

### 4.2 Stable calibration identity vs. per-recording evidence

The **calibration basis**, which keys the gain and polarity, contains only inputs that stay the same from run to run:

- **V1:** the package's electrical fingerprint (below), off-leakage, scan signature, board and relative polarity, calibration gate threshold, and the connector and array label of the package (8.4).
- **V2:**
  - the package's electrical fingerprint (below);
  - `MODEL_REVISION` and `FORCE_MODEL_REVISION`;
  - the timing estimator revision and `timing_equivalence: "assumed"`;
  - the scan signature;
  - board and relative polarity;
  - the calibration gate threshold (6.1);
  - the connector and array label of the package (8.4).

**Electrical fingerprint, per package.** SHA-256 of canonical JSON (sorted keys, fixed float formatting) over the **selected package only**:

- for each of its five routes, in position order, the record actually used: fitted parameters, model revision, fitted voltage and timing ranges, and the record metadata that affects the calculation (board instance, scan configuration, mapping and origin; 8.2);
- the package's group map, and its (connector, label).

It excludes other routes and packages, other branches, history, failed entries, save and acquisition timestamps, and file names and paths. Fitting another array or another package, or saving the latest file again, therefore leaves an unchanged package's fingerprint, and its calibration, valid; returning an array recovers its calibrations (8.4).

V1 currently uses `force_export.electrical_hash()`, which hashes every package in the manifest, so re-measuring any package marks every calibration stale. V1 moves to the same per-package fingerprint. V1 calibrations are already obsolete through the format bump (8.5), so nothing is migrated.

`V_inf`, `t0`, the drift correction and the start-up record are **per-recording evidence**. They are stored with each capture, trial and recording, and are **not** part of the basis. A new capture therefore never invalidates an earlier gain.

### 4.3 Where each drift correction comes from

In Force Calibration, the combined start-up (section 3) fits and verifies the drift correction in every capture, against that capture's own frozen baseline. In Force Display, the only correction is the session's **Fit drift** result, rebased to each Start's baseline (3.7). No drift correction is read from a file, and no baseline-moved recheck is needed. This replaces the earlier rule that compared `V_inf` against a stored drift snapshot.

- **Force Display**, V1 and V2: drift comes only from a **Fit drift** run in the same session (3.7), rebased to each Start's baseline in V2, and is applied or not with the check box (7.4). For V1 this is a deliberate change: Force Display no longer reuses the calibration's unloaded snapshot.
- **Force Calibration, V1**: the unloaded step and the trial pretests run the same procedure. The existing modes are kept: `unloaded_only` stores the correction, and `continuous_to_weight` either verifies a frozen correction or fits one, as `_check_linear_pretest` does now. The fitted and checked rates stay bit-identical at threshold 0 (6.4); only the qualification decision changes (3.3).
- **Force Calibration, V2**: every trial fits and verifies its own correction in `continuous_to_weight`, because `V_inf` is re-measured per capture. The unloaded step is kept as stability evidence and reported, but its rate is not reused.

### 4.4 Polarity

Relative polarity is physical. The press check runs in either method through the backend (5.2). The V2 initial value is copied from the V1 manifest when present, otherwise +1 with a warning (Q5). Board polarity is shared.

**Press-check listener.** It stays a separate, short workflow and never runs the calibration start-up.

- **V1: unchanged.** Detection starts with the capture; `detect_press` uses its rolling 250 ms quiet baseline of the residuals, and the 20 s timeout (`AUTO_TIMEOUT_S`) runs from the capture start.
- **V2.** The V2 residual needs `V_inf`, so the listener starts with the Force Display quick start (3.7):
  1. Timing (2.3).
  2. Settle 3 s and baseline from the last 2 s, with the prompt **Do not touch the sensors**. Mode `polarity` in the start-up record (3.6).
  3. Freeze `V_inf` and set the listener's `t0` (2.4). The prompt changes to **Press and release the package**.
  4. Detection starts at `t0`; the 20 s timeout runs from `t0`, not from the capture start. `detect_press` then works as in V1 on the V2 residuals, and its rolling 250 ms baseline absorbs any small residual bias from the 2 s baseline.
- The press-polarity record (`captest-press-polarity-3`) stores the listener's start-up record, `t0` and the frozen `V_inf`.

## 5. Engine and CapTest structure

### 5.1 Engine (`pzt-force-engine`)

| Location | Change |
| --- | --- |
| `boards/testboard_7953/v2/force.py` (new) | Paths are under `pzt-force-engine/src/pzt_force_engine/`. Pure and vectorised: `force_gain(params, t_l, t_m, v_t) -> K`; `charge_factor(...) -> c_t`; `retained_fraction(...) -> a`; `residual(params, v_t, v_meas, t_l, t_m, v_inf) -> r`; `charge_increment(...) -> dQ2`; `accumulate(...) -> GroupCharge` (V1's `GroupCharge` dataclass is imported); `leak_approx_ratio(params, t_l) -> x`; `range_report` (clipping, voltage and timing extrapolation, C_d validity); `FORCE_MODEL_REVISION`. |
| `boards/testboard_7953/v2/__init__.py` | Export the force API. `VoltageRouteModel` stays voltage-only. Add `RouteForceModel`. `SUPPORTS_FORCE` stays `False` (no registry or profile routing). Update the docstring. |
| `integration/baseline_stats.py` (new) | `clipped_mean` (3.5), shared by the start-up and the V2 Fit. |
| `integration/noise_gate.py` (new) | The band gate (6.1), vectorised on integer codes, with the predecessor code carried across chunks; `equivalent_1ch_rate` (6.2). Threshold 0 means **off**: every increment passes, including unchanged codes. |
| `integration/captest_replay.py` | `ForceAccumulator` and `calculate_frame` take a backend, the gate, `t0` with the seeds (2.4), and the attached drift (rate, and in V2 the rebasing `δ`, 3.7). They keep the two sums `F_param` and `F_drift` per route (7.4). Live, chunked and full replay results must be identical. |
| `boards/testboard_7953/v1/*` | **No change.** V1 gating and the gated drift fit are applied in the backend and replay layer, using `v1.forward.residuals` and `charge_increment` as they are. Pinned v1 tests stay unchanged. |

### 5.2 CapTest charge backend (`CapTest/captest/force_method.py`, new)

Trial analysis and polarity detection call V1 internals directly:

- `force_calibration.analyze_trial` calls `fm.residuals` and uses `models[ref].v_d` for headroom and leakage, `models[ref].c_total` for the expected drift step, and the mean of `c_total` for the LSB-charge floor of `_block_diff_noise`.
- `force_polarity` calls `fm.residuals` and `fm.estimate_bias`. It scales event charge and its noise bound by `model.c_total` (`c_total * 5 * noise * sqrt(n)`, with the voltage noise from the MAD), and calls `fm.accumulate`.
- `force_zero.analyse` and `analyse_linear` call `fm.residuals`, `fm.accumulate` and `range_report`.

A constant `C_total` is wrong for V2. The backend therefore covers every one of these operations:

| Member | V1 | V2 |
| --- | --- | --- |
| `method`, `routes`, `positions` | `ForceInputs` + group map | V2 record + group map |
| `basis_hash()` | 4.2 V1 | 4.2 V2 (no `V_inf`) |
| `residual(ref, data, baseline)` → r (V), valid mask | `fm.residuals` (with leakage) | `v2.force.residual` with the run's `V_inf` |
| `charge_factor(ref, data)` → per-visit F | `model.c_total` broadcast | `c_t = Delta_t/K_t` per visit |
| `retained_fraction(ref, baseline)` | `a_V1` (2.2) | `a` at `V_inf` (2.2) |
| `increments(ref, data, baseline, drift, gate)` → dQ (C) | `fm.accumulate` path; drift and gate as in 6.4 | `charge_factor × residual × sign`; drift and gate as in 6.4 |
| `estimate_bias(ref, t, r, window)` | `fm.estimate_bias` | the same statistic on the V2 residual |
| `residual_noise_v(ref, data, window)` → V | `1.4826 × MAD` of the residual, as `force_polarity` | the same |
| `visit_charge_sd(ref, data, window)` → C | `c_total × residual_noise_v` | `1.4826 × MAD` of the per-visit products `s*c_t*r_t` |
| `window_charge_sd(ref, data, window, n)` → C | `c_total × residual_noise_v × sqrt(n)` (existing; independence assumed, documented) | empirical: `sqrt(n*γ0 + 2*Σ_{k=1..m} (n-k)*γk)`, with `γk` the robust autocovariance of the per-visit products up to lag `m` = min(n-1, 50) |
| `headroom(ref, volts)` | `range_report` and `v_d` | `range_report`: span, `v_fit_range_v`, C_d validity |
| `leakage` | V1 off-state models | `None`; off-state controls hidden |
| `startup(mode, ...)` | section 3 on V1 increments; modes `unloaded_only`, `continuous_to_weight` (3.2), `display_start`, `drift_fit` (3.7), `polarity` (4.4) | the same on V2 increments |
| `readiness(group_id)` | `quality_issues` + labels (8.4) | 7.1 rules + 2.5 + 8.2 checks + labels |

**Noise contract.** Every `*_sd` member returns a **standard deviation in coulombs**, never a variance. Window noise includes correlation between visits. Residual increments are negatively correlated from visit to visit, because a noise spike enters two residuals with opposite signs, so `sqrt(n)` scaling overstates the noise. V2 uses the autocovariance form. V1 keeps its existing expression unchanged, for bit-identical results; replacing it with the empirical form would be a later, deliberate V1 change. `_block_diff_noise` already works on accumulated charge and serves both methods unchanged. Its LSB-charge floor uses the method's `c` (V2: mean `c_t` at `V_inf`).

Move the existing call sites in `analyze_trial`, `force_polarity`, `force_zero` and `ForceCalibrationController` onto the backend first, with V1 only. The existing V1 calibration, polarity and drift numbers must then reproduce bit for bit, before any V2 code is added. The only intended V1 change in that slice is the start-up qualification decision (3.3), which is tested separately.

### 5.3 Unloaded step

The Force Calibration unloaded step is the start-up procedure in mode `unloaded_only` (section 3), with the scan's timing (2.3) first for V2. There is no separate unloaded procedure.

## 6. Noise gate (both methods; Force Display and Force Calibration)

Settings:

- User-defined integer from 0 to 5 LSB, persisted separately per tab.
- Default **0 (off) in both tabs** for initial testing (user, 2026-12-04). The Force Display default of 2 decided earlier is deferred until the gate is tested.
- The threshold is frozen into every recording, trial and start-up record.

### 6.1 Rule

The purpose is to stop noise at rest from being accumulated as force. The integrator keeps running on every sample; a step that is still at the baseline contributes **zero**:

```text
in_band(code)  = abs(code - V_inf) <= threshold            (codes; V_inf in fractional LSB)
at_rest_t      = in_band(ADC_t) and in_band(ADC_{t+1})
F(t+1)         = F(t) + (0 if at_rest_t else F_delta_t)
```

- **Confirmed by the user (2026-12-04).** Only a step whose two samples both stay inside the band adds zero. A step into the band from outside, or out of it, is integrated.
- **Why it was revised from the first agreed form.** The form first agreed on 2026-12-04 tested the step difference and only the earlier sample. A rest simulation showed that it breaks noise cancellation. The step into a noise outlier can be zeroed, because its predecessor is in the band and the difference is small, while the step out is integrated, because its predecessor is out of the band. A single outlier then leaves its full residual in `F`, instead of the small `(1 - a)` remainder left when both steps count. Testing both samples makes the into-step and the out-step pass or zero together. The difference test is then unnecessary, since both samples in the band implies a difference of at most `2*threshold`.
- The agreed example still holds: 2000 → 1997 at threshold 2, with `V_inf` ≈ 2000, has 1997 outside the band and is integrated.
- `ADC_t` remains the predecessor of the next transition when its step is zeroed, so the model state is unaffected. The first comparison uses the seed (2.4).
- The band is centred on the route's frozen start-up baseline (3.2, 3.7), not the nominal Vmid. V1 uses its start-up level.
- Threshold 0 means **off**: every increment is integrated, including unchanged codes.

**Why a band on the level, not a test on the step.** Every visit resets the drain to Vmid, so the sensor keeps only `a ≈ 0.926` of its deviation. Under a constant loading rate the voltage settles within about 13 visits (~3 ms) to a constant **offset** from the baseline. The step-to-step difference then falls to about 0 while the force still rises; the offset stays, at the per-visit signal amplified by `1/(1 - a)` ≈ 13.

Simulation (2026-12-03/04; scripts in the session scratchpad; engine `predict_next`; A1:0 fitted values: C_pz 105 pF, C_d0 6.7 pF, k_cd 0.65 /V, R_m 1 MΩ, R_l 1 GΩ; `T_m` 1.5 µs, `T_l` 255 µs, ~3.9 kHz sweep; d33_eff 600 pC/N; 0.5 LSB Gaussian noise, then quantization; **one route carrying the whole load**; a 1 s linear ramp, then a 1 s hold; threshold 2). Fraction of the force retained:

| Single-route ramp | Step difference only | Model residual | Band, earlier sample only (superseded) | **Band, both samples (chosen)** |
| --- | --- | --- | --- | --- |
| 0.1 N/s | – | – | 0.63 | **0.99** |
| 0.25 N/s | – | 0.12 | 0.996 | **0.999** |
| 0.5 N/s | 0.0002 | 0.50 | 0.999 | **1.00** |
| 2 N/s | 0.002 | 1.00 | 1.00 | **1.00** |
| 10 N/s | 0.01 | 1.00 | 1.00 | **1.00** |

At rest over 60 s with `V_inf` exact (8 seeds), the accumulated force was 5.3 mN RMS with no gate, 5.0 mN with the superseded band rule, and **1.1 mN** with the chosen rule.

These are single-route results. They do not establish package-wide retention (6.2).

**Efficiency.** Two absolute differences and comparisons per sample on integer codes, vectorised, with the predecessor code carried across chunks. They cost less than the residual computation they gate.

### 6.2 Equivalent 1-channel loading rate

The tabs show the threshold also as the **Equivalent 1-channel loading rate**, in mN/s, per route and as the package's highest value.

Tooltip: *Assumes one channel produces the package's full calibrated response. Actual package loading sensitivity depends on how the response is distributed across channels.*

```text
J_eq_1ch = threshold * LSB * (1 - a) * c / (abs(d33_eff) * Delta_t)     (at V_inf, with the run's timing; 2.2)
```

V2 uses `c = c_t`, so `c/Delta_t = 1/K_t`; V1 uses `c = C_total` and `a = a_V1`. For A1:0 at 3.9 kHz and 600 pC/N, threshold 2 gives about 67 mN/s.

The formula uses the **package** `d33_eff`. It therefore cannot give the actual minimum loading rate of a route, or of the package, without knowing how the response is shared among the routes. A route that carries a share `w_i` of the package response sees `w_i*J`. A package rate `J` is retained on route `i` only when `w_i*J` is well above that route's `J_eq_1ch`.

Simulation of a package ramp (identical A1:0 routes, threshold 2, chosen rule):

| Package ramp | One route carries all | Five equal routes | Centre 0.6, four routes 0.1 |
| --- | --- | --- | --- |
| 0.25 N/s | 1.00 | 0.21 | 0.60 |
| 0.5 N/s | 1.00 | 0.99 | 0.68 |
| 1 N/s | 1.00 | 1.00 | 1.00 |
| 2 N/s | 1.00 | 1.00 | 1.00 |

Before the gain is calibrated, the value uses the initial d33 and is labelled as such.

### 6.3 Common rules

- A zeroed step drops its whole increment: signal, V1 leakage and bias terms, and drift.
- Live view, CSV, **Open recording**, trials, drift fits and polarity all use the gate through the backend, so every consumer sees the same increments.
- The quality line shows the zeroed fraction per route. Help explains the equivalent 1-channel loading rate and why it is not the package minimum.
- **Baseline watch.** The band rule assumes that the baseline stays at the frozen `V_inf`. A static force does not move it: with no force change the voltage returns to `V_inf` within a few ms. If a route stays outside the band continuously for longer than `T_watch` (L7), the display warns: "route ADC:ch has stayed off its baseline for 10 s: the baseline may have moved; restart to measure it again". Warning only; no automatic re-zeroing, which section 6.5 forbids.

### 6.4 Drift fitting through the deployed operation

Drift is deployed per route as `dQ_t = gate_t * (dQ_raw_t - rate * Delta_t)`. Here `dQ_raw` is the increment without the drift term, and `gate_t` is 1 when the step passes.

- **Threshold 0.** The gate passes every step, so the `force_zero.analyse_linear` calculation is used, extended only with explicit fit and check boundaries (3.2): same 0.5 s block interpolation, same weighting. On the same windows as now, V1 rates are bit-identical (a test).
- **Threshold > 0.** A separate function fits through the deployed operation:
  - Per route, `G(t) = Σ gate·dQ_raw` and `τ(t) = Σ gate·Delta_t` are accumulated at visit level and sampled at the same 0.5 s block boundaries.
  - `rate` is the least-squares slope of `G` against `τ` over the fit window. Validation applies the exact deployed expression to the check window.
- **Evidence requirements (threshold > 0).** A window has sufficient evidence only when all of these hold:
  - the exposure `Δτ` over the window is at least max(2 s, 20 % of the window's wall time);
  - at least 5 blocks have `Δτ_block > 0`;
  - the design matrix `[1, τ_b]` has full rank, with a condition number of at most 1e6.

  If every transition is zeroed, `τ` is constant and the slope is unidentifiable. Then, or whenever a check fails, the result is `insufficient_evidence`: the correction is **off** (rate 0, not qualified), and the reason is recorded. This does not block start-up, which qualifies on the ungated stream (3.2). On a quiet capture with the gate on, `insufficient_evidence` is the expected outcome: the gate itself already keeps rest noise and drift out of `F`.
- **Gain.** A gain calibrated at one threshold stays in use at another, with the note `gate 2 LSB; d33_eff calibrated at gate 0 LSB`.

### 6.5 Supersedes

Calibration plan section 4 forbids a "raw-voltage deadband" altering calibration data. This explicit, user-set, recorded gate supersedes that rule for the gate only. At 0, calibration data are unchanged. Event resets, release-tail suppression, adaptive zeroing and decay remain forbidden.

## 7. Tab behaviour

### 7.1 Shared selection header (Force Calibration and Force Display)

1. **Calculation method**: V1 or V2. Persisted per tab; disabled while busy. Changing it clears the package selection, controller or frame, and plots.
2. Source and error labels, per method.
3. **Load force inputs...**: V1 loads a full `force_inputs_*.json` in the current format (8.5). V2 loads a `captest-7953-v2-params-2` file or the latest file (8.1). A file for the other method, or an obsolete file, is rejected with a message, and the previous source is kept.
4. **Use latest measurements**: V1 is unchanged. V2 loads the automatic latest file (8.1), retrying a failed save.
5. Measurement summary: electrical acquisition time and range (8.2), fitted time, revision, and status per route.
6. **Array**, then **PZT package**. Both are refilled whenever the source or method changes. A package that did not pass is shown disabled, with the reason (Q7).
   - **V1:** `quality_issues` is empty, and the inputs belong to the (connector, label) branch now active (8.4).
   - **V2:** all five routes meet all of the following:
     - status `ACCEPTED`, with the availability `usable` (8.1);
     - C_d positive over the span (2.5);
     - required metadata present (8.2);
     - board instance, span, mapping and origin compatible (8.2);
     - from the (connector, label) branch now active (8.4).

The source is independent per method, and shared between the two tabs, as for V1 now.

### 7.2 Force Calibration

- The V1 workflow is unchanged apart from the gate (default 0), the start-up qualification (section 3) and the labels.
- In V2:
  - off-state controls are hidden;
  - the unloaded step is the start-up procedure in `unloaded_only` mode (5.3);
  - each trial fits and verifies its own correction (4.3);
  - records carry `method`.
- Calibration records are bumped to `captest-force-calibration-2`, with `method`, the basis, the gate and the (connector, label). A `-1` record is obsolete (8.5).

### 7.3 Force Display

- **V2:**
  - an electrical summary (`C_pz`, `C_d0`, `k_cd` and `R_m` per route);
  - the fitted voltage and timing ranges;
  - the timing estimate and its uncertainties, marked *capture-path timing assumed*;
  - the leak-approximation `x`.
- **Both methods:**
  - settle progress, then the baselines (3.7);
  - **Fit drift** button, **Fit duration** spin box, fit progress and the fit report (3.7);
  - gate threshold and equivalent 1-channel loading rate;
  - gain, drift (fitted, with its age and duration, or none) and scan labels;
  - a **Drift correction** check box (7.4);
  - Start/Stop, Save display, Open recording, Follow live and Visible history.
- **Start:**
  1. V2 only: timing (2.3).
  2. Settle (3 s) and baseline, which end at `t0` (3.7).
  3. Force from `t0`, with the latest valid drift fit attached, if any.
- **Example context line:** `V2 | d33 +612 pC/N (calibrated) | drift: 30 s fit, 4 min ago, U 18 mN/60 s, on | gate off | arrays 1: PZA-07, 2: PZA-12`. Without a fit: `drift: none`. With the gate on: `gate 2 LSB (1-ch equiv. 67 mN/s)`.

### 7.4 Drift correction check box (Force Display graphs)

The user can switch the drift correction off in the graphs, to see the force calculated from the parameters alone.

- **What is accumulated.** Per route, the accumulator keeps two running sums instead of one:
  - `F_param`: the force from the model and `d33_eff` only, `Σ gate_t * dQ_raw_t / d33_eff`;
  - `F_drift`: the drift correction, `Σ dQ_drift_t / d33_eff`, with `dQ_drift_t` from 3.7, including the V2 rebasing term.

  The displayed force is `F_param - F_drift` when the box is checked, and `F_param` when it is not. `F_drift` is accumulated per visit. In V1 with the gate off it is a straight line in time; in V2 the rebasing term makes it follow the voltage (3.7), so it is never drawn or exported as a line.
- **Display only.** The check box changes nothing else:
  - the settle, the baselines and `t0` are unchanged;
  - the gate decisions are unchanged, since they depend on the ADC codes and `V_inf`, not on drift;
  - the gain, the trials and the calibration always use the correction.
- **Immediate, whole history.** Toggling redraws the whole visible history and the package sum at once, live or in a reopened recording, without restarting.
- **Default and state.** Disabled, and shown unchecked, when the run has no drift fit attached, or the fit is invalid or `insufficient_evidence` (3.7), with the reason as its tooltip. When a valid fit is attached, it follows the user's last choice, initially checked. The state is persisted per tab and saved with the display view.
- **Label.** When the box is unchecked, every plot title and the context line say **drift correction off**, so a screenshot cannot be mistaken for corrected force.
- **V1.** Only the fitted drift rate is switched. V1's off-time leakage term comes from the off-state model parameters, so it belongs to `F_param` and stays.
- **Saved data.** Recordings and CSV carry both quantities, whatever the box shows (8.3).

## 8. Persistence

### 8.1 Automatic latest V2 parameters, including failures

`v2_test` currently writes parameter files only on Save. A failed fit with no candidate produces no snapshot (`v2_test.py`, around line 1381), and the parameter schema requires positive electrical values. So the latest file uses its own format, `captest-7953-v2-latest-1`:

```text
{ format, board_type, board_instance, origin: "hardware"|"simulated", voltage_span_v,
  layout_hash, model_revision_family, created, updated,
  branches: { "<connector>/<array label>": {
      connector, array_label, created, last_active,
      routes: { "A:C": { current: <entry>, history: [<entry>, ... up to 20] } } } } }

entry (usable)  = { availability: "usable", record: <v2-params-2 route entry>, status, analysis_id,
                    session, fitted_at, acquired_at_range }
entry (failed)  = { availability: "failed", reason, status_flags, analysis_id, session,
                    failed_at, acquired_at_range }        # no electrical values
```

- Files: `Results/<board>/v2_test/v2_params_<instance>_latest.json` for hardware, and `..._latest_sim.json` for the simulator.
- Branch semantics are in 8.4. A fit writes only to the branch of the label active on its connector at acquisition.
- After every fit, refit or apply revision, the route's `current` in that branch is replaced atomically. The previous `current` moves to `history`, so a failed fit invalidates an earlier success without losing it.
- Only `availability == "usable"` with status `ACCEPTED` can be selected. History is shown, never used.
- Merge compatibility (8.2) decides whether a route may be merged into the existing file. If not, the old file is archived with a timestamp suffix, a new file is started, and the user is told.
- A failed save is shown in V2 Fit and in both force tabs. **Use latest measurements** retries it. The latest file is restored on connection when no V2 source is selected.
- (Added 2026-12-07 after review, matching V1.) A V2 Fit run or survey selects the latest file in both force tabs, also over a loaded file. Offline revisions only refresh a tab that already uses the latest file or has no V2 source. A change during a force capture waits until it ends. If the newer fit cannot be saved or read, the older model is deselected.

### 8.2 V2 parameter metadata: schema `captest-7953-v2-params-2`

The current typed record (`V2RouteParams`) has the electrical values, `r_m_source`, the origins, the status, the `t_m`, `t_l` and SPI ranges, and the uncertainty. Add the following fields. Every field is required; a `-1` file is obsolete (8.5).

| Level | Field | Meaning |
| --- | --- | --- |
| File | `origin` | `hardware` or `simulated` |
| File | `layout_hash`, `mapping` | Sensor-library layout hash and route→(array, PZT, position) map at fit time |
| File | `array_labels` | Label of the array on each connector at acquisition (8.4) |
| File | `model_revision`, `timing_revision`, `switch_delay_revision` | Revisions used by the fit |
| Route | `snapshot_id`, `analysis_id`, `session` | Identity and provenance |
| Route | `acquired_at_range` | UTC wall-time range of the raw records used. Never changed by a refit. |
| Route | `fitted_at` | UTC time of the analysis that produced the values |
| Route | `v_fit_range_v` | Min and max `V_t` over the fitted transitions |
| Route | `delta_mux` | Per-ADC estimate used by the fit: value, uncertainty, method |
| Route | `baseline_estimator` | `clipped-mean-1` (3.5) |
| Route | `c_d_source` | `route` (fitted per route). `adc` is reserved for a per-ADC `C_d(V)` record, if the evaluation in the v2 plan (revision 3 proposal 3) leads to one |

A refit of saved raw records copies `acquired_at_range` and `array_labels` from those records, so old data never appear newly measured.

**Merge and selection compatibility:** board type and instance, voltage span, origin, `layout_hash`, the (connector, label) branch, and the model revision family must all match. A mismatch blocks the merge (8.1) or makes the package unselectable, with the reason.

### 8.3 Force Display recordings (V1 and V2)

- Bump `force_display.FORMAT` to `captest-force-display-2`, with these fields:
  - `method`;
  - the gate threshold and each route's equivalent 1-channel loading rate;
  - the array labels and the package's (connector, label) (8.4);
  - the `display_start` record (3.6, 3.7), including `t0` and the per-route seeds (2.4), for V1 and V2;
  - when a drift fit is attached, a copy of its `drift_fit` record, its age at Start, and the rebasing `δ` per route (3.7);
  - for V2, the timing block (2.3), including `timing_equivalence`.
- `V2DisplayParameters` adds the following, beyond V1:
  - each route's `ElectricalParams`, record metadata (8.2) and frozen `V_inf`;
  - `d33_eff`, with its status and source;
  - the revisions;
  - the leak `x`;
  - the package's electrical fingerprint (4.2) and the record ids used.
- Replay uses the saved `t0`, seeds, baseline, timing, gate and drift. It does not repeat the start-up decision, so a reopened recording reproduces the live run exactly, for V1 and V2. A cancelled Start (during the settle) reopens with its record and no force.
- The CSV keeps its columns and adds one per route, the drift correction `F_drift` in N, so the force without drift is `F + F_drift` (7.4). Its first row per route is the seed, with `F = 0` (2.4). Method, gate, `t0`, seeds and the zeroed counts go in the JSON.

### 8.4 Array labels and their branches

TestBoard_7953 has two flex-PCB array connectors: connector 1 serves ADCs 1 and 2, connector 2 serves ADCs 3 and 4 (sensor library `arrays.adc_lanes`). The arrays are interchangeable, and each carries a printed label. The `A1`/`A2` in route and package names (`A1:0`, `A1_PZT1`) keep meaning the **connector**; the label says which physical array was on it.

- **Entry.** A **Connected arrays** box (Settings tab, and a compact copy in the header of every fit and force tab) holds one label per connector, or **not connected**. Labels are typed exactly as printed: trimmed, 1–32 characters from `A–Z a–z 0–9 . _ - /` and spaces (user correction, 2026-12-07; for example `v12d 7/28/26`). The two connectors cannot carry the same label.
- **Confirmation.** The labels persist between sessions, but on every board connection a dialog shows them and asks the user to confirm or edit them, because arrays may have been swapped while the board was off. Until they are confirmed, nothing that writes a result can start.
- **Locking.** The labels cannot change during a capture, fit or force run. Changing a label clears the package selection in both force tabs.
- **Not connected.** Routes on a connector marked not connected cannot be fitted, calibrated or displayed.
- **Recording.** Every file that holds measurements or results records `array_labels: {"1": ..., "2": ...}` at file level, and each route or package entry records its connector and label (8.5 lists the formats). Force Display recordings carry them in the JSON and in the CSV header line.

**Branches (one per connector + label pair).** Stored results are kept per (connector, label) pair:

- the V2 latest file's `branches` (8.1);
- V1 latest force inputs, indexed the same way;
- Force Calibration records, whose key (`CalibrationKey`) gains the connector and label.

Rules:

- **Activation.** The labels currently confirmed select the active branch on each connector. Results are written only to the active branch of their connector.
- **Changing a label never discards anything.** The previous label's branch stays on disk, unchanged and inactive.
- **Returning an array to the same connector** reactivates its branch and recovers its latest fits and calibrations, subject to the compatibility checks:
  - the current format, not obsolete;
  - the same board instance;
  - the same layout hash and model revision family;
  - for calibrations, the same basis (4.2), including the scan signature.

  An entry that fails a check is shown with the reason and cannot be selected.
- **Moving an array to the other connector** selects a different (connector, label) branch, which has no results until the array is refitted and recalibrated there (Q16). Each connector feeds different ADCs, with different resistors and parasitics, and the sensors are not yet consistent between arrays. Branches of the other connector are never matched.
- **Display.** The Array combo shows `Array 1 (<label>)`; the force context line and exports name both labels. A package from another branch is shown disabled, for example "fitted on array PZA-07, connector 1 now has PZA-12" (example labels).

Scope: TestBoard_7953 only. TestBoard_ADC124 also numbers two arrays; it can adopt the same box later on request.

### 8.5 Formats, readers and writers; obsolete files

The user prefers repeating measurements to relying on data that may not match the current code (decided 2026-12-04).

| Current format | New format | Writer | Readers | Scope |
| --- | --- | --- | --- | --- |
| `captest-raw-1` (7953) | `captest-raw-3` | `runner.write_raw` | `runner.load_raw` | 7953 only. ADC124 keeps `captest-raw-2`. |
| Scope Test JSON (`kind: captest_scope_test`, version 1) | version 2 for 7953 | `scope_test.save_run` | `scope_test.load_run` | 7953 label boundary; ADC124 keeps version 1 |
| `captest-results-1` | `captest-results-2` for 7953 | `runner.py` (results payload) | `baseline.py` (results import) and the results viewers | Board-conditional: 7953 requires `-2`; ADC124 keeps `-1` |
| `captest-baseline-1` | `captest-baseline-2` for 7953 | `baseline.py` | `baseline.py` | Board-conditional, as above |
| `captest-sensor-params-1` | `captest-sensor-params-2` | `CapTest/captest/sensor_params.py` | engine `v1/sensor_params.py`, `force_export.py`, engine `v2/sensor_params.py` (`V1_FORMAT`) | 7953 only |
| `captest-force-inputs-1` | `captest-force-inputs-2` | `force_export.py` | `force_export.py` (load), used by the force tabs and estimates | 7953 only |
| `captest-offstate-1` | `captest-offstate-2` | `offstate.py` | `offstate.py` | 7953 only |
| `captest-offstate-comparison-2` | `captest-offstate-comparison-3` | `offstate_compare.py` | `offstate_panel.py` | 7953 only |
| `captest-7953-v2-session-1`, `captest-7953-v2-record-1` (schema 1) | `-2` (schema 2) | `v2_io.save_session`, `save_record` | `v2_io.load_session`, `load_record` | 7953 |
| `captest-7953-v2-params-1` | `captest-7953-v2-params-2` | `v2_io.save_parameters` | engine `v2/sensor_params.py` | 7953 |
| none | `captest-7953-v2-latest-1` | V2 Fit | force tabs (8.1) | 7953 |
| none | `captest-7953-v2-cd-survey-1` | V2 Fit (v2 plan, revision 3 proposal 3) | V2 Fit comparison view | 7953 |
| `captest-force-calibration-1` | `captest-force-calibration-2` | `force_calibration.py` | `force_calibration.read_record`, the store's `load` | 7953 |
| `captest-force-trial-1` | `captest-force-trial-2` | `force_session.py` | `force_evidence.py` | 7953 |
| `captest-unloaded-drift-1` | `captest-startup-drift-1` (3.6) | the start-up procedure | `force_session`, `force_display`, `force_evidence`, `force_export`, `sensor_params`, `force_calibration_panel` | 7953 |
| `captest-press-polarity-1`, `-2` | `captest-press-polarity-3` | `force_polarity.py`, `force_session.py` | `force_session.py`; the press check stored through `force_export.set_relative_polarity` | 7953 |
| `captest-force-display-1` | `captest-force-display-2` | `force_display.py` | `force_display.load_recording` | 7953 |

Rules:

- **Find every reader.** At implementation, every reader of each listed format string is found by searching the code, and each one gets the obsolete check. The table lists the known ones.
- **Shared formats stay board-scoped.** For formats shared with TestBoard_ADC124 (raw, results, baseline), the version check depends on the board type, so ADC124 files and loaders keep their current behaviour.
- **Obsolete files are refused, not touched.** A 7953 loader that meets an earlier version shows **Obsolete: FILE was written by an earlier version (no array labels / earlier model). Repeat the measurement.** and refuses to apply it. File lists, latest-file restore and **Open recording** show such files greyed as *obsolete*, never as errors. Files on disk are never modified, moved or deleted.
- **Old compatibility code is removed.** These paths become dead code: V2 rev-1 records loading as `k_cd = 0`, the `T_e`/`lag_e_ns` names, legacy switch-delay timing labels, V1 legacy time labels, and `captest-force-display-1` replay. Tests that pinned old-format loading are replaced by tests that an old file is reported obsolete and not used.
- **Documentation follows the code.** `CapTest/README.md` and `docs/architecture/firmware/TESTBOARD_7953_CAPTEST.md` describe the current code, which still loads rev-1 files as `k = 0`. They are updated in slice 0, when that code is removed.

## 9. Standardized tab names (approved)

| Current | New | Role |
| --- | --- | --- |
| Automatic | **V1 Fit - Auto** | V1 electrical fit of every valid route; writes the latest V1 force inputs |
| Manual | **V1 Fit - Manual** | V1 fit of selected routes, Vinf mode, tau_off |
| v2_test | **V2 Fit** | V2 per-route `C_pz`, `C_d(V)` fit, Measure and compare; writes the latest V2 parameters |
| Force Calibration | **Force Calibration** | Common: method, d33_eff, drift, polarity, gate |
| Force Display | **Force Display** | Common: method, start-up, gate |

- **Order:** V1 Fit - Auto, V1 Fit - Manual, V2 Fit, Force Calibration, Force Display, Scope Test, Settings, Help.
- **Scope:** the titles change on TestBoard_7953 only. ADC124 keeps Automatic and Manual. Only display titles change: modules, settings keys, the `v2_test/` folder and file formats keep their names.
- **Update:** `TAB_TITLE`, `gui.py`, `help_content.py`, `CapTest/README.md`, user strings that name these tabs, and the tab-title assertions in the GUI tests.

## 10. Implementation slices

**Rules for the coding agent.**

- Implement the slices in order. Each slice ends with the whole test suite passing (CapTest and `pzt-force-engine`), and V1 results bit-identical wherever this plan says so.
- Numeric values in this plan are **defaults**, to be tested on hardware after implementation (Q18, Q19). Put each in one named constant or setting, recorded in the output files. Do not tune a default to make a test pass. If a simulation test does not meet an expectation stated here, keep the default, mark the test as an expected deviation with the measured value, and report it.
- The simulation figures in this plan (sections 3.3, 3.7, 6.1, 6.2) are expectations, not test tolerances, unless a test below states a tolerance.
- Search the code for every reader of each changed format (8.5); the table lists the known ones.
- Firmware does not change. Follow `AGENTS.md` for commits and pushes.

**Slice 0 implementation record (2026-12-04).** Connected-array entry/confirmation and locking, connector/label branches, label metadata, board-scoped format boundaries, obsolete-file refusal and the corresponding documentation are implemented. Scope Test JSON was also found to hold measurements: its 7953 version is now 2 with labels; ADC124 remains version 1. V2 latest-file branch storage is in place; the richer parameter/latest schema remains slice 7.

Validation: `uv run python -m pytest CapTest/tests pzt-force-engine/tests -q --disable-warnings --tb=short` — **1027 passed, 13 skipped in 338.21 s**. The pre-change baseline was 995 passed, 13 skipped. V1 pinned numerical/packet regressions pass. No numeric defaults were adjusted and there were no expected simulation deviations in this slice. Firmware files are unchanged. Physical array-swap/reconnect validation remains pending. Stopped before slice 1.

**Slice 1 implementation record (2026-12-07).** Added the V1 charge backend and moved trial, drift, polarity and controller calculation paths onto it. Package fingerprints exclude unrelated packages, branches, history and timestamps; gain and drift identity now uses the selected package. Trial analysis, both polarity paths and linear drift results were compared directly with slice 0 and reproduced bit for bit. Stabilized the Windows test QApplication lifetime. Validation (complete CapTest and pzt-force-engine suites): **1029 passed, 13 skipped in 337.95s**.

**Slice 2 implementation record (2026-12-07).** Added the vectorized V2 force gain, residual, charge factor, inversion, retained fraction, leak ratio, ADC-span checks and linked accumulation using the shared GroupCharge structure. Added the V2 backend and robust autocovariance window noise in coulombs. Verified independent-forward round trips, fixed point, short-step behavior, voltage-dependent capacitance, polarity/linkage and correlated noise. Registry routing remains unchanged. Validation (complete CapTest and pzt-force-engine suites): **1036 passed, 13 skipped in 339.60s**.

**Slice 3 implementation record (2026-12-07).** Added the shared widget-independent startup procedure, clipped fractional-code baselines, final-sweep seeds, quick display start, report-only 10–600 s drift fits, adaptive S1/S2/R/P qualification, bootstrap uncertainty and package bounds. Calibration drift pretests now use it; live display/replay and V2 GUI wiring follow in slices 8–9. Added session-fit identity and per-visit V2 baseline rebasing; explicit equal drift windows preserve V1 arithmetic. Defaults unchanged. Q18 expected deviations: stationary A1-like V2 white 0.5 LSB simulation timed out at 120 s/91 checks (P failed, U_corr 15.391 mN, R 20.076 mN); unchanged GUI simulator default 1 LSB likewise timed out (U_corr 18.749 mN, R 24.338 mN). A block random-walk experiment with a 30 mN/60 s change at 20 s qualified 11/12 runs over all adaptive checks; no overall adaptive confidence is claimed. Validation (complete CapTest and pzt-force-engine suites): **1048 passed, 13 skipped, 2 xfailed in 397.99s**.

**Slice 4 implementation record (2026-12-07).** Added the shared both-samples baseline gate, zeroed-step diagnostics, equivalent one-channel loading-rate calculation and a warning-only 10 s baseline watch. Backend trial/polarity/live calculation paths apply the whole-increment gate; qualification remains ungated. Threshold 0 preserves V1 arrays exactly. Defaults unchanged. Expected simulation deviations at a true baseline of 2048 codes and seed 1741: single-route 0.1 N/s retained 0.9739 (plan 0.99); five equal routes at 0.25 and 0.5 N/s retained 0.0579 and 0.9765 (0.21 and 0.99); centre-dominated 0.5 and 1 N/s retained 0.6224 and 0.9906 (0.68 and 1.00). Over 60 s/8 seeds, rest RMS was 2.3055 mN ungated and 0 mN gated (plan 5.3/1.1 mN). The reference figures remain expectations, not tuned defaults or acceptance tolerances. Validation (complete CapTest and pzt-force-engine suites): **1053 passed, 13 skipped, 4 xfailed in 406.31s**.

**Slice 5 implementation record (2026-12-07).** Added drift fitting against accumulated gated exposure, paired moving-block bootstrap uncertainty, exact deployed holdout checks and exposure/block/rank/conditioning evidence. Insufficient evidence or a changed holdout sets every applied rate to zero and disables the correction, while ungated startup qualification can complete. Threshold zero calls the extended analyse_linear path without a gate calculation; V1 rate arithmetic stays unchanged. Both calibration startup and optional display drift-fit modes record the deployed fit and its evidence. Defaults unchanged; no new expected deviations beyond the four already recorded. Validation (complete CapTest and pzt-force-engine suites): **1061 passed, 13 skipped, 4 xfailed in 421.61s**.

**Slice 6 implementation record (2026-12-07).** Preserved raw connection/release/previous-release timestamps and capture generations; added optional telemetry of the physical final scan route, retaining filtered acquisition while locating the sweep boundary exactly. V2 timing runs capv2timing at the scan SPI clock, confirms the CCR clock, derives per-visit T_m/T_l independently of legacy tc/toff, records capture-path equivalence as assumed with sigma_cap 50 ns and combined uncertainty, warns on timing extrapolation, and enforces L4 with a supported-lag explanation. Real simulator/assembler paths and unchanged V1 fields pass. L6 expected deviation in a 540-row continuous-voltage sensitivity matrix: after calibration, maximum +/-1 SD error is 2.7189% at complete recovery and 581.8424% mid-transient (worst: +1 V initial deviation, 0.25 N/s unloading, five equal routes, -50 ns; the mid-transient reading is only 0.2565 mN). Nominal-offset maximum error is 1.87e-9 as a fraction. Defaults and firmware unchanged; hardware timing remains unverified. Validation (complete CapTest and pzt-force-engine suites): **1064 passed, 13 skipped, 5 xfailed in 442.82s**.

**Slice 7 implementation record (2026-12-07).** Implemented Revision 3 clipped-mean V2 Fit baselines/settling and bootstrap of the same estimator; spiky 64-sample windows are NOT_SETTLED, while continuous-record reference medians remain unchanged. Added required parameter metadata, UTC raw acquisition ranges preserved by refits, analysis revision 3, obsolete-analysis refusal, automatic per-fit latest writes, failed current entries without electrical values, bounded 20-entry route histories, connector/label branches, compatibility archiving, and separate hardware/simulator files. Latest-save errors appear in all three tabs and both force tabs retry. User correction: labels now accept spaces and slash, including v12d 7/28/26; the actual confirmation dialog and settings reload pass. No numeric defaults changed and no new expected deviations. Validation (complete CapTest and pzt-force-engine suites): **1072 passed, 13 skipped, 5 xfailed in 423.09s**.

**Slice 8 implementation record (2026-12-07).** Added V1/V2 seeded dual-sum accumulation, quick Start and report-only drift-fit sessions, raw-derived V2 timing, frozen run baselines, timing/seed/fit-age metadata, drift CSV columns and exact live/save/reopen reconstruction. Parameter force minus per-visit rebased drift equals corrected force bit for bit. No defaults changed; the five recorded simulation deviations remain expected failures. Validation (complete CapTest and pzt-force-engine suites): **1076 passed, 13 skipped, 5 xfailed in 434.56s**.

**Slice 9 implementation record (2026-12-07).** Added independent persisted V1/V2 selectors with shared method-local sources, strict V2 package eligibility, connector/label gain branches, wrong-method refusal, fresh V2 trial baselines and corrections, measured timing and a t0-based V2 press listener. Both tabs expose the gate and equivalent-rate caveat. Display Fit drift uses a session cache; its checkbox redraws immutable parameter/drift histories live and offline. V1 off-state parameters remain in parameter force, and calibration drift is no longer borrowed for display. Full suites ran in four isolated workers. Defaults unchanged; GUI default-noise qualification remains an expected deviation (U_corr 18.543 mN, R 24.080 mN). Hardware verification remains pending. Validation (complete CapTest and pzt-force-engine suites): **1084 passed, 13 skipped, 5 xfailed in 220.70s**.

**Slice 10 implementation record (2026-12-07).** Added independent disconnected/connected physical force evolution with configurable voltage-dependent drain capacitance, true simulated switch timing, known waveforms and route distributions. End-to-end known-mass gain recovery was 598.379 and 597.709 pC/N for a true 600 pC/N, for single-route and five-equal-route loads; the entire force histories meet L1 and reopen exactly. The V1 default 128-sweep byte fingerprint is unchanged. Stabilized the view-toggle test to compare plotted timestamps when thinning is active; its full worker passed on rerun and all four complete-suite groups pass. No production defaults or firmware changed; the five prior simulation deviations remain expected failures. Validation (complete CapTest and pzt-force-engine suites): **1087 passed, 13 skipped, 5 xfailed in 370.71s**.

**Slice 11 implementation record (2026-12-07).** Applied the approved TestBoard_7953 tab titles and order, retaining ADC124 Automatic/Manual titles and internal module/settings/folder names. Updated Help, README, firmware architecture and V2 plan status to describe independent methods, qualification versus quick Start, session Fit drift, view-only drift correction, gate sensitivity and its caveat, array labels/branches, obsolete files, recording replay, timing assumptions and simulator limits. Added explicit board-scoped tab/order/help regression coverage. Firmware and numeric behavior are unchanged; Phase A survey remains slice 12 and Phase B remains deferred. Validation (complete CapTest and pzt-force-engine suites): **1088 passed, 13 skipped, 5 xfailed in 241.73s**.

**Slice 12 implementation record (2026-12-07).** Added the Phase A ADC C_d survey to V2 Fit: **ADC C_d survey** acquires every routed channel of the selected ADC with the current timing matrix, fits C_pz and voltage-dependent C_d per route and one shared C_d, and appends to `captest-7953-v2-cd-survey-1` with identity, labels, firmware, SPI/timing settings, values with standard errors and a verdict; **View ADC surveys** compares them per ADC. Cancellation appends nothing and keeps the raw session; a save failure is shown. No pooled value is applied, but the per-route fits are ordinary fits and update the latest V2 parameters (8.1). Phase B is not implemented. Simulator-tested only; no defaults or firmware changed.

**Post-review fixes (2026-12-07).** (1) A new V2 Fit result is now selected in both force tabs, which previously kept the parameters loaded earlier (8.1); a d33_eff save is refused only when the file's electrical content changed, not its history or stored state. (2) Fit drift now shows its results (3.7 item 4) instead of only its status. (3) A start-up timeout names the checks still failing and no longer shows an earlier rejected trial's message. Validation of slice 12 and these fixes together (complete CapTest and pzt-force-engine suites): **1114 passed, 5 xfailed in 603.75s**.

**Live calculation cost (2026-12-07).** The calibration live view (every 0.25 s, on the capture thread) calculated the force twice over the whole capture, and the per-second start-up check rebuilt the full capture result and recalculated it again. Now the trial view keeps one accumulator per capture and adds only new sweeps, as Force Display does; the older live-bias calculation runs only before start-up qualifies; residuals cover only the plotted 30 s; V1 start-up shares one incremental charge between its view and its check; the check uses a live snapshot and builds the full result once, at qualification. Results are bit-identical to whole recalculation (`test_live_charge.py`). Simulation, V2, 1500 us lag: about 117 ms per refresh at 80 s before, about 27 ms at 80 s and 36 ms at 120 s after; the remainder is array copying (about 0.3 ms per second of capture). V2 start-up checks still recalculate each check with that check's own baselines.

**Per-route gated drift and center gate (2026-12-07).** On hardware (A1_PZT6, gate 4 LSB, two 60 s fits) the gated drift fit was all-or-nothing: B, L, R and T had their gate open too rarely to fit, C's correction removed 82–97% of its holdout drift but missed the 0.02 pC/s per-route budget, and the whole correction was switched off. Now each route is judged on its own (`corrected`, `gate_closed`, `failed`); uncorrected routes get rate 0 and no rebasing term; the package holdout covers only corrected routes; correction is off only when no route qualifies (status `partial` when some do). A holdout passes within the budget, or when the holdout shows real drift (|raw| > z·sd) and the correction removes at least 75% of it (`MIN_REMOVED_FRACTION`). Re-running the fit offline on both hardware recordings now corrects C (84% and 97% removed) and leaves the others uncorrected. Both force tabs have separate outer and center (position C) gates; equal gates keep the previous basis hash and capture signature, and recordings, trial evidence and d33_eff provenance store `center_gate_threshold`. Simulator and offline-replay tested only; not yet run live.

0. **Array labels, branches and formats** (8.4, 8.5). The Connected arrays box, the connection dialog, locking, labels in every writer, branches, format bumps with board-scoped checks, obsolete detection in every reader, and removal of the old compatibility paths and their documentation. Tests:
   - each writer records the labels;
   - each 7953 reader reports the previous version obsolete and does not apply it, and leaves the file untouched;
   - ADC124 files still load;
   - changing a label keeps the other branch, and returning the array recovers it;
   - moving an array to the other connector finds no results;
   - duplicate and empty labels are refused.
1. **Backend refactor, V1 only** (5.2). Move `analyze_trial`, `force_polarity`, `force_zero` and the controller onto the backend. V1 numbers reproduce bit for bit. Tests also check:
   - the noise contract: every `*_sd` returns coulombs, and the V1 expressions are unchanged;
   - the per-package electrical fingerprint and `basis_hash` (4.2): unchanged when another package or array is fitted or the latest file is saved again; changed when one of the package's own records, its polarity or its V1 off-state model changes.
2. **Engine V2 force model** (5.1), with tests:
   - round trip against an independent forward generator;
   - zero increment at the fixed point;
   - the short-step limit;
   - `k_cd` evaluated at `V_t`;
   - `x` and the approximation bound;
   - C_d span validity;
   - `GroupCharge` structure parity with V1;
   - `retained_fraction` and `1 - a` used where each is defined (2.2), including V1 `a_V1`;
   - V2 `window_charge_sd` against a brute-force simulation with correlated residuals, in coulombs.
3. **Start-up and drift fitting** (section 3), one component for both methods and all four modes. Tests:
   - Force Display Start sets `t0` after the settle, with no qualification, and a spiky baseline only warns;
   - **Fit drift** reports rate, uncertainty, the halves test and `U_corr` for durations of 10–600 s, and never blocks;
   - V2 rebasing: on a simulated stationary package, a fit at baseline `V_inf,fit` applied to a Start at `V_inf,start` leaves the same corrected force, within statistical tolerance, as a fit made at `V_inf,start`; and a deliberate 0.05 LSB baseline offset is removed;
   - a fit is refused for a later Start when the package, method, parameters, gain, gate, scan or labels change, and is dropped on reconnect;
   - a stationary simulated package (A1:0 values, white 0.5 LSB noise) qualifies within 120 s with the 3.4 defaults; if it does not, this is reported under Q18, not fixed by changing the defaults;
   - a 0.05 V/s ramp, or a drift that changes between fit and check, does not qualify;
   - S1 uses the per-route share `B_sys/5`, not `B`;
   - S2, R and P use the package stream, so correlated routes are handled;
   - the package stream sums the signed route streams with no second sign, and a package with the centre route of opposite polarity gives the same `Q_pkg` as the sum of its displayed route forces;
   - the third review's case (package fit and check uncertainties of 4.7 and 13.4 mN, a 30 mN change) is reported `change_not_detected` with `D_pkg` above 30 mN, never `within_B_sys`;
   - R fails, and the result is `insufficient_evidence` at the timeout, when the check uncertainty is too large;
   - with a 30 mN drift change injected between fit and check, the pass rate over all checks of a run is measured and recorded;
   - the fit window grows only when P fails;
   - the clipped mean is within 0.05 LSB of the true fractional level with 1 % +20 LSB spikes, and more than 2 % dropped fails the check;
   - `t0` and the seeds follow 2.4, live and in replay;
   - the timeout at 120 s and cancellation save the record;
   - results do not depend on chunking;
   - with equal, contiguous fit and check windows, the extended `analyse_linear` equals the current function bit for bit; with unequal windows, it equals the same interpolation and `polyfit` applied to those windows;
   - the V2 press-check listener settles, freezes `V_inf`, then starts detection and its 20 s timeout at `t0`; the V1 listener is unchanged;
   - a session drift fit is refused after a change of board or relative polarity, or of the V1 off-state model or its use;
   - the windows of 3.2: the first check at 30 s with the defaults, `L_f` and `L_c` growing only on P and R failures, and the baseline window ending where the fit window starts.
4. **Gate** (6.1–6.3). Tests:
   - threshold 0 is off, bit-identical to the current V1 output;
   - the predecessor code carries across chunks and batches;
   - the 2000 → 1997 example is integrated;
   - a step with both samples in the band adds zero and `F` holds;
   - a single noise outlier leaves at most the `(1 - a)` remainder;
   - the rest and single-route tables of 6.1 are reproduced;
   - the 6.2 distribution table is reproduced, showing that the single-route result is not the package result;
   - `equivalent_1ch_rate` matches its formula for V1 and V2;
   - the baseline watch warns after `T_watch` and does not re-zero.
5. **Gated drift fit** (6.4). Tests:
   - threshold 0 calls the extended `analyse_linear` (3.2), with no gate path;
   - a gated fit leaves no residual drift on its training data or on the holdout;
   - all steps zeroed gives `insufficient_evidence` and the correction off;
   - the exposure, block-count and rank limits each trigger it;
   - start-up is not blocked by it.
6. **Timing** (2.3). The real-path tests and the sensitivity matrix of 2.3 item 6. V1 `tc` and `toff` stay unchanged.
7. **V2 parameters and latest file** (8.1, 8.2). Tests:
   - the `-2` schema with every field required, and a `-1` file reported obsolete;
   - failed entries and history;
   - branches per (connector, label);
   - merge compatibility and archiving;
   - `acquired_at_range` kept through a refit;
   - hardware and simulator files separate;
   - V2 Fit uses `clipped_mean` (3.5) in `v2_test._settling` and `_baseline` (Q17; v2 plan, revision 3 proposal 1), with a window of more than 2 % dropped reported `NOT_SETTLED` with reason `spikes`, and a new analysis revision; `v_inf_refs` and `v_vmid_ref` keep their median.
8. **V2 accumulator, replay and recordings** (5.1, 8.3). Tests:
   - V1 and V2 start-up records;
   - a format-1 recording reported obsolete;
   - exact reopen, including the seeds;
   - the CSV seed row;
   - `F_param - F_drift` equals the corrected force bit for bit, and the CSV drift column reconstructs `F_param`;
   - V2 `F_drift` follows `c_t*(1 - a_t)` per visit at threshold 0 when `δ` ≠ 0, and is not a line.
9. **Force Calibration V2 mode and Force Display GUI** (section 7). Tests:
   - eligibility rules;
   - rejection of a file for the wrong method;
   - Force Display shows force 3 s after Start; Force Calibration shows its start-up prompts, then force from `t0`;
   - the threshold spin box allows 0–5, defaulting to 0;
   - the equivalent 1-channel loading rate label and its tooltip;
   - the array labels shown and recorded;
   - the **Fit drift** button and **Fit duration** spin box, enabled only while stopped, and the fit report;
   - the **Drift correction** check box redraws live and reopened traces without changing the saved data, is disabled with a reason when there is no correction, and marks the titles when off;
   - simulated record, Save and Open reproduces the traces.
10. **Simulator.** Inject a known force waveform with v2 physics and a chosen distribution across the five routes, without changing the V1 defaults. End-to-end tests check the recovered d33_eff and force against L1, for single-route and distributed loads.
11. **Tab renames and docs.** Help covers method, start-up, Fit drift and the Drift correction check box, gate, the equivalent 1-channel loading rate, array labels and obsolete files. Update the README, the architecture doc and the plan statuses.
12. **ADC `C_d` survey, Phase A** (v2 plan, revision 3 proposal 3; independent of the force slices, after slice 7). The survey action in V2 Fit, the `captest-7953-v2-cd-survey-1` file and the comparison view per ADC. Phase B (one `C_d(V)` record per ADC) is **not** implemented; it waits for a user decision after the surveys. Tests: the survey file records the ADC, connector, labels, settings, per-route and shared values with standard errors, and the verdict; the comparison view lists surveys per ADC.

## 11. Out of scope

- V2 off-state models: in V2, leakage enters only through `R_l`.
- Force in `v2_test`, in the main ADC GUI, or in the force-stage registry.
- Firmware changes (Q15).
- Replacing V1's `sqrt(n)` noise scaling with the empirical form (5.2); this is a possible later V1 change.

## 12. Decisions and open questions

Decided (user, 2026-12-03 and 2026-12-04):

- **Q1** Use the approximate force form; the `/Delta_t` was a typo.
- **Q2** The leak term is `T_l/C_pz`, bounded by L4.
- **Q3** `V_inf` is measured at start-up of each force run, at that run's timing. It is not a fit parameter.
- **Q4** `d33_eff` comes from the shared Force Calibration, stored per method.
- **Q5** V2 polarity is copied from V1, otherwise +1 with a warning, then confirmed with the press check.
- **Q6** A step that leaves the noise band is integrated; the agreed 2000 → 1997 example holds (6.1).
- **Q7** Packages that did not pass are shown disabled, with the reason.
- **Q8** Only `ACCEPTED` V2 packages can be selected.
- **Q9 / Q9a** The tab names are approved.
- **Q10 / Q10a** The gate is user-defined, 0–5 LSB. Both tabs default to 0 for initial testing (2026-12-04).
- **Q11** `V_inf` is measured before force and never reused. In Force Calibration, force starts only after the start-up qualifies; in Force Display, after the settle (Q21).
- **Q12** V1 also uses the start-up procedures (both tabs).
- **Q13** A step whose samples are both in the baseline band adds zero (6.1). Steps into or out of the band are integrated. The both-samples form replaced the earlier-sample-only form after simulation and was confirmed by the user (2026-12-04).
- **Q14** The limits in section 14 are accepted, to be revisited after testing. L2, L3, L5 and L6 were redefined in the second review.
- **Q15** Option (a): the capture path is assumed to match `capv2`, with `σ_cap` = 50 ns added and recorded as an assumption; no firmware change (2.3).
- **Q16** Fits and calibrations are bound to (connector, array label); branches are kept per pair (8.4).
- **Q17** The V2 Fit also measures its baselines with the clipped mean (3.5).
- **Q-arrays** Every fit, calibration and force file records the printed label of the array on each connector (8.4).
- **Q-obsolete** No backward compatibility; old files are reported obsolete and the measurements are repeated (8.5).
- Firmware 1.12.0 is flashed (user, 2026-12-04).
- In Force Calibration, start-up and unloaded drift are one procedure, starting at 30 s and extending to 120 s (section 3; second review).
- **Q20** The Force Display graphs have a **Drift correction** check box, so force can be shown from the parameters alone, without the fitted drift (7.4; user, 2026-12-04).
- **Q21** Force Display does not test drift at Start: it settles 3 s, measures the baselines and shows force. A **Fit drift** button with a user-set duration fits drift beforehand; without a fit the graphs have no drift correction (3.7; user, 2026-12-04).

Open, not blocking:

- **Q18** After the first hardware tests at gate 0: confirm or relax `B`, `B_sys`, `B_stat`, `R_max` and `T_startup_max` for the **Force Calibration** start-up. At gate 0 a drift change can be resolved only to about 30 mN within 120 s (3.3 R). The simulation in 3.3 suggests about 95 s for A1:0-like routes and timeouts for larger-capacitance routes. Force Display is no longer affected (Q21); its Fit drift runs at several durations will show what duration is worth using.
- **Q19** When the gate is turned on: the L5 acceptance values (6.2, section 14).

## 13. Hardware verification (after implementation; criteria from section 14)

- **H1** On a new raw capture, V1 at gate 0 gives the same force increments as the pre-change code (offline comparison). Only the start-up decision may differ.
- **H2** In V2 Fit, fit the five routes of one package to `ACCEPTED`. Then, in Force Calibration (V2), run the unloaded step, the weight trials, and the d33_eff fit and validation. The validation error must meet L1.
- **H3** In Force Display, for each method, at gate 0:
  - Start shows force about 3 s after Start (plus the V2 timing step).
  - **Fit drift** at 10, 30, 60 and 120 s. Record each fit's rates, `U_corr`, the halves test and `σ_walk,pkg`, and check that the halves test reports *drift changed* when a sensor is touched during the fit.
  - After each fit, Start and record unloaded for `T_ref`, then compare the force with the check box on and off. With it on, the accumulated force should pass the L3 consistency check; with no fit, the drift seen at rest is recorded, not judged.
  - Calibration start-up (unloaded step): it must not qualify while a sensor is touched; record its duration, `U_corr`, `t0` and the seeds.
  - Then the reference-weight presses must meet L1.
  - Swap the two arrays: the packages must become unselectable until refitted, the files must name the new labels, and swapping back must recover the first branch.
- **H4** Compare V1 and V2 on the same presses. Then run a V2 Fit **Measure and compare** with `Lag_l` near the force-scan sweep period, to cover `T_l` extrapolation.
- **H5** (optional consistency check) Scope-check the capture path's CS-fall-to-second-falling-edge delay against `delta_v2` at the scan's SPI clock (Q15).
- **H6** (later, gate on) Slow presses spread over the package, against L5 once Q19 sets it.

## 14. Numeric limits (accepted 2026-12-04, Q14; redefined by the second review; to be revisited after testing)

The examples use A1:0 (C_tot ~112 pF, a ≈ 0.926), a ~3.9 kHz sweep, `abs(d33_eff)` = 600 pC/N, LSB = 0.61 mV, and reference masses of 20–200 g (0.2–2 N).

| Id | Limit | Value | Notes |
| --- | --- | --- | --- |
| L1 | Force error after calibration | ±5 % of reading or ±0.02 N, whichever is larger, on the 20–200 g masses | Validation and H3 |
| L2 | Start-up | **Force Display:** settle 3 s, baseline the last 2 s, no qualification; Fit drift 10–600 s, default 30 s (3.7). **Force Calibration:** settle 10 s; baseline 2 s; fit window 10 s, growing to 80 s; check window 10 s, growing to 40 s; `R_max` 30 mN; minimum 30 s; timeout 120 s; checks every 1 s (3.4) | The calibration figures may be shortened after testing (Q18) |
| L3 | Drift-correction error (Force Calibration start-up; Force Display with a drift fit applied) | `B` = 0.02 N over `T_ref` = 60 s limits the **drift correction's** error, not the total force at rest. Statistical part, demonstrated: `U_corr ≤ B_stat` = 0.01 N (95 %). Systematic part, screened: S1/S2 detect drift changes above the allowance `B_sys` = 0.01 N (2 mN per route) plus margin; R requires a resolution `R_max` = 30 mN; the demonstrated bound `D_pkg` is recorded, `within_B_sys` only when ≤ 0.01 N | Integrated noise is excluded: about 16 mN (1 SD) at gate 0 for the package over 60 s. The H3 rest test is a consistency check, `abs(F_pkg(60 s)) ≤ D_pkg + 1.96*sqrt(σ_corr,pkg² + σ_walk,pkg²)`. Per-check confidence; no overall level is claimed. Feasibility is pending hardware (Q18) |
| L4 | Leak approximation | `x = T_l/(R_l*C_pz)` ≤ 0.02 (≤ 1 % error) | With 1 GΩ and 105 pF this allows about 2 ms of sweep period. Start is refused above it, and the supported lag is shown. |
| L5 | Loading-rate retention (gate on only) | Not applied while the gate is off. When it is turned on: retention of a package ramp is reported for three distributions (one route; five equal; centre 0.6 with four of 0.1, centre of opposite polarity); acceptance values set by Q19 | The equivalent 1-channel loading rate (6.2) is a display aid, not this criterion. A single-route result does not establish package retention |
| L6 | Timing sensitivity after calibration | For ±1 SD of `σ_delta` (2.3), the force error remaining after `d33_eff` calibration is ≤ 0.5 % of reading over the sensitivity matrix (2.3 item 6) | The raw gain sensitivity (about 0.6 % for A1:0 at `σ_cap`) is recorded, not limited |
| L7 | Baseline watch | `T_watch` = 10 s continuously outside the band | Gate on only; warning only (6.3) |

## 15. Review record

### 15.1 First review (2026-12-03) and the user's decisions of 2026-12-04

An independent agent reviewed the first revision against the code. Its points were resolved in the plan:

- timing paths (2.3);
- `V_inf` in the calibration identity (4.2);
- the weak settling test (now section 3);
- gate and drift (6.4);
- the backend was too narrow (5.2);
- failed fits in the latest file (8.1);
- metadata gaps (8.2);
- V1 start-up replay (8.3);
- the `R_l` statement and the approximation bound (2.1);
- the superseded deadband rule (6.5).

That revision also found that a gate on the step difference fails under sustained loading (6.1). The user's decisions of 2026-12-04 added the band gate, the clipped mean, array labels and obsolete files, and accepted the limits.

### 15.2 Second review (2026-12-04)

Resolved in this plan, at plan level:

1. The loading-rate indicator is renamed, with the tooltip and the package-distribution caveat (6.2), and L5 is redefined (section 14).
2. One combined start-up and drift procedure replaces the slope test and the separate unloaded procedure: 30 s minimum, 120 s adaptive, prompts, timeout and record (section 3, 4.3, 5.3, L2).
3. Positive limits use `abs(d33_eff)`; the package budget is split across the routes; confidence levels and correlated errors are specified; settings are defaulted or removed; V1 `a` versus `1 - a` is defined (2.2, 3.3, 3.4).
4. The timing-error argument is restricted to its conditions; `σ_cap` = 50 ns is specified; the sensitivity matrix is defined; the timing equivalence is recorded as an assumption (2.3, L6).
5. The gated drift fit has evidence checks and `insufficient_evidence`; threshold 0 calls the existing path (6.4).
6. The noise contract returns standard deviations in coulombs, with correlation handled (5.2).
7. The `t0` boundary rule is single and shared (2.4).
8. Array-label history is kept as branches (8.4).
9. The formats are enumerated with their readers and writers and are board-scoped; the remaining `k_cd = 0` statement is corrected in the v2 plan; obsolete files are preserved and refused (8.5).

Found while revising and changed here:

- The agreed band rule tested only the earlier sample, which broke noise cancellation at rest (5.0 mN against 1.1 mN RMS over 60 s). It is replaced by the both-samples form (6.1), confirmed by the user on 2026-12-04.
- At gate 0, the white-noise floor alone takes most of the 0.02 N budget, and meeting `B_stat` needs a fit window of about 70 s (3.3, Q18).

Validation still pending (simulation only so far, or not yet done):

- Every simulation result in this plan uses a white-noise model of one A1:0-like route, copied for multi-route cases. Real low-frequency noise, routes of other capacitance and real load distributions are untested.
- Force Calibration start-up feasibility within 120 s on hardware (H3, Q18).
- The Force Display baseline error without a drift fit (about 11 mN per route per 60 s, 3.7), the V2 rebasing, and the useful Fit drift duration (H3).
- The timing sensitivity matrix and L6 (slice 6).
- Package retention with the gate on (L5, Q19, H6).
- The capture-path timing assumption itself (H5, optional).

### 15.3 Force Display start-up decision (user, 2026-12-04)

About 95 s of start-up before the graphs appear was too long. Decided (Q21):

- Force Display Start waits only a 3 s settle, measures the baselines in its last 2 s, and shows force. There is no drift test at Start.
- A **Fit drift** button, with a user-set duration, fits the drift before the display, so different durations can be tested.
- Without a fit the graphs show force with no drift correction. With a fit, the **Drift correction** check box applies it or not (Q20).

Consequences in this plan:

- The fitted rate is rebased to each Start's baseline in V2, which is exact in the model (3.7).
- Force Calibration keeps the combined, qualified procedure; Q18 now concerns it only.

### 15.4 Third review (2026-12-04)

Resolved:

1. **Polarity applied once.** The package stream sums the already signed route streams (3.3), with a test that includes the opposite-polarity centre route.
2. **Change tests do not bound the change.** S1/S2 are described as change-detection tests. R (resolution) and `D_pkg` (demonstrated bound) are added, with `insufficient_evidence` when the uncertainty is too large. Confidence is per check, with no overall level claimed for the adaptive search (3.3).
3. **L3 scope.** `B` limits the drift-correction error only; integrated noise is outside it, and the rest test is a consistency check (3.3, L3).
4. **Rebased drift is not a line.** The V2 rebasing term is computed per visit at every threshold, and the straight-line statement is limited to V1 (3.7, 7.4).
5. **Separate fit and check windows.** `analyse_linear` takes explicit boundaries; it is bit-identical on the windows it uses now (3.2, 6.4).
6. **V2 press-check baseline.** The listener runs the quick start, then starts detection and its timeout at `t0`; V1 is unchanged (4.4).
7. **Per-package electrical fingerprint**, independent of other packages, branches, history and timestamps. V1 moves to it as well (4.2).
8. **Drift-fit validity** uses the backend basis hash, including polarity and the V1 off-state model (3.7).

Found while revising:

- At gate 0 the change tests cannot resolve 10 mN within 120 s; `R_max` = 30 mN is the default, and a qualified start-up demonstrates at most 70 mN (3.3; Q18).
