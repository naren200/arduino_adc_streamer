# CapTest

The forward force model and replay calculation are supplied by the local
`pzt-force-engine` package. Install the root requirements or run
`python -m pip install -e ../pzt-force-engine` from this directory before launch.

One PC application for the capacitance-test firmware of every board of the TestBoard family. It measures, per PZT sensor channel, the total capacitance `C_total` at the channel node and the ratio `C_D / C_total` (`C_D` = the shared mux-output node) from the charge-up curve after a sensor is connected to a parked mux-output node, either **automatically on all channels** or **manually on chosen channels**. Moved here from `Arduino_Sketches/TestBoard_7953_CapTest/`, which now holds the TestBoard_7953 firmware only.

| Board id | Hardware | Firmware project (test / production) | Channels | Protocol, guide |
| --- | --- | --- | --- | --- |
| `TestBoard_7953` | 4 x ADS7953, mux switched by the ADC's own command word | `Arduino_Sketches/TestBoard_7953_CapTest` / `Arduino_Sketches/TestBoard_7953` | 50 as `adc:channel` | [protocol](../docs/architecture/firmware/TESTBOARD_7953_CAPTEST.md), [guide](../docs/guides/TESTBOARD_7953_CAPTEST_USER_GUIDE.md) |
| `TestBoard_ADC124` | 2 x ADC124S101 behind 8 GPIO-switched external muxes | `Arduino_Sketches/TestBoard_ADC124_CapTest` / `Arduino_Sketches/TestBoard_ADC124` | 50 as `array:mux:input` | [protocol](../docs/architecture/firmware/TESTBOARD_ADC124_CAPTEST.md), [guide](../docs/guides/TESTBOARD_ADC124_CAPTEST_USER_GUIDE.md) |

General guide (board selection, both run modes, results, files): [`docs/guides/CAPTEST_USER_GUIDE.md`](../docs/guides/CAPTEST_USER_GUIDE.md). The list above is generated from [`boards.json`](boards.json) (`python -m captest --list-boards`).

## Start

From PowerShell, launch the GUI with the repository's `uv` environment:

```powershell
cd C:\Code\arduino_adc_streamer\CapTest
uv run captest --gui --board TestBoard_ADC124 --port COM4
```

Click **Connect**, then use **V1 Fit - Auto** (7953) or **Automatic** (ADC124), and **Run automatic** to measure the
selected arrays. Python source files are in `CapTest/captest/`; measurement files
are in `CapTest/Results/<board id>/`.

The results grid stays sorted by Array, MUX, Input (ADC124) or ADC, Ch (7953),
including during acquisition and re-analysis. The **Help** tab explains every
result column, the calculations, quality flags and the selected board's settings.

On TestBoard_7953 the **Scope Test** tab (CapTest firmware 1.10.0, `capscope`) runs one channel in
three patterns: Vmid only, channel held, and channel with Vmid between samples. It measures `V_inf`, the
settled baseline (median and standard deviation of a sample group after the pattern has run for the
chosen time), guides the scope setup and overlays an imported Rigol CSV on the ADC samples. Runs are saved
in `Results/<board id>/GUI_Scope_Tests/<date>/`. Guide:
[CAPTEST_USER_GUIDE.md, "Scope Test"](../docs/guides/CAPTEST_USER_GUIDE.md#scope-test-testboard_7953).

```text
cd CapTest
python -m captest                          # GUI (also: uv run captest, or python captest)
python -m captest --simulate --gui         # GUI on the emulated board, no hardware
python -m captest --list-boards
python -m captest --board TestBoard_ADC124 --simulate --auto --array 1 --out run.json
python -m captest --board TestBoard_ADC124 --port COM4 --channels 1:1:0,1:4:6,2:2:0
python -m captest --board TestBoard_7953 --simulate --auto --adc 1,2
python -m captest --detect --port COM4     # which firmware / board is attached
python -m pytest tests                     # QT_QPA_PLATFORM=offscreen is set by the GUI tests
```

Needs Python 3.10+, `PyQt6`, `pyqtgraph`, `numpy`, `pyserial` (project dependencies; `scipy` is optional and only polishes the fits). Without `--board` the GUI opens on the last used board (its settings are in `settings/<board id>.json`), the CLI on the first board of `boards.json` (or the board of `--settings`). New results go to `results/<board id>/` when only a file name is given. Both folders are ignored by git.

## Connected arrays (TestBoard_7953)

Enter the printed label for each flex connector in **Settings → Connected arrays**,
or mark it **Not connected**. Labels are trimmed, 1–32 letters/digits, spaces or `.`, `_`, `-`, `/` (for example `v12d 7/28/26`),
and must differ. Confirm them on every connection. The box also appears in fit and
force tabs; editing locks during acquisition, fitting and force runs. Changing labels
clears both force package selections. Select the package again before starting.

`A1`/`A2` identify connectors, while labels identify physical arrays. ADCs 1/2 serve
connector 1; ADCs 3/4 serve connector 2. New files record `array_labels`, and each
route/package records `connector` and `array_label`. Fits and calibrations are kept
per connector and label. Returning an array restores its compatible branch; moving
it to the other connector requires fresh measurements there. Board, layout, model
and capture compatibility checks still apply. Disconnected routes cannot be fitted
or used for force.

For CLI hardware runs pass `--array-labels PZA-07 PZA-12` (use `none` for a disconnected
connector), or supply labels in settings. Simulation uses `SIM-1`/`SIM-2` if unspecified.

Earlier 7953 result formats are **obsolete**: they are refused and preserved unchanged.
Repeat those measurements. Result browsers show obsolete files disabled in grey.
ADC124 keeps its existing raw/results/baseline formats. Current 7953 formats are raw
`-3`; results/baseline/SensorParams/force-inputs/offstate/calibration/trial/display `-2`;
offstate-comparison/press-polarity `-3`; V2 session/record/params format 2, schema 2.
Scope Test JSON uses version 2 for 7953 (ADC124 remains version 1).
Automatic V1 snapshots now use `force_inputs_*_v2_latest.json`, preserving old latest
files. Force Display CSV begins with a `# array_labels:` JSON metadata line.

## Force export and Force Calibration

TestBoard_7953 only (`supports_force_calibration` in its driver; other boards do not show the tab):

Completed V1 Fit - Auto / V1 Fit - Manual / package measurements are saved automatically to
`Results/TestBoard_7953/force_inputs_<board-instance-or-board>_v2_latest.json` (simulation
uses a separate `_simulated_v2_latest.json`). The compact SensorParams companion updates
with it. Both force tabs immediately use this fresh electrical snapshot; Export is no
longer required to make a measurement active. Manual remeasurement replaces only the
measured channels and retains the acquisition times of the others. Failed new fits
replace old successes and remain visibly unusable. Changed acquisition settings start
a new snapshot rather than mixing incompatible measurements.

**Load file** explicitly chooses another source. That choice remains active until the
next electrical acquisition or **Use latest measurements**. Both tabs show the selected
source, electrical acquisition time/range in UTC and revision; channel times are in
the tooltip. Export/save time does not replace acquisition time, and records without packet times show acquisition time as unavailable. New electrical inputs invalidate old
drift/gain fits; repeat those calibrations before using corrections. If automatic
saving fails, force calculation is blocked with an error; Use latest measurements
retries the save. Saved recordings retain their original parameters and time labels.

The Load controls require the **full `force_inputs_*.json`**, not the compact
`*_SensorParams_*.json` export. The compact file is for downstream force consumers;
CapTest's calibration/electrical qualification path still needs the full fit evidence.
Selecting a compact file now shows the reason and its source filename directly in
both force tabs. Simulated exports are identified in that message. A rejected load
keeps any previously selected source and says so; loading a valid file clears the error.

- `captest/sensor_groups.py` resolves the PZT packages from the sensor library.
- `captest/force_export.py` writes/updates `captest-force-inputs-2` files (partial files allowed).
- `captest/capture.py` + `client.py` + `simscan.py` implement the continuous-capture protocol
  (firmware 1.4.0, off-state `capoff` in 1.5.0; documented in `docs/architecture/firmware/TESTBOARD_7953_CAPTEST.md`).
- `captest/force_model.py` (residuals, charge proxy, bias, event step, d33_eff fit, leakage),
  `captest/force_calibration.py` (trial analysis, wizard, per-group records) and
  `captest/force_session.py` (controller) are widget-independent; `force_calibration_panel.py` is
  the Qt tab.
- `captest/force_estimates.py` and `force_estimation_panel.py` provide explicit recovery of a
  failed electrical route. They estimate median donor loaded-minus-blank capacitance plus
  the target's own measured blank, then refit the target transitions. Borrowing switching
  coefficients is a separate experimental option. Originals and donor provenance are kept.
- `captest/force_evidence.py` saves atomic trial sidecars and replays saved raw recordings
  with their marks, frozen bias, models and applied corrections. Reset and restart create
  unique files; rejected and cancelled captures remain available for review.
- Saving a full force-input JSON also creates a compact
  `<Board>_SensorParams_<UTC date_time>.json` beside it. The same companion updates
  with phase outcomes, applied polarity, unloaded drift, leakage and force validation.
  It includes all channel statuses and calculation coefficients, with no raw packets
  or histories. Unvalidated/stale gains remain JSON null. See the
  [consumer format](../docs/guides/CAPTEST_SENSOR_PARAMS_FORMAT.md) for fields,
  correction scope and conversion of existing full files. ADC_Gui loading is separate work.

### Method, start-up and Force Display

On TestBoard_7953 the tab order is **V1 Fit - Auto**, **V1 Fit - Manual**, **V2 Fit**,
**Force Calibration**, **Force Display**, **Scope Test**, **Settings**, **Help**.
ADC124 keeps **Automatic** and **Manual**. Module names, settings keys and the
`v2_test/` folder retain their names.

Both force tabs have independent, persisted **Calculation method** and **Gate threshold**
controls, with separate outer and center gates (the center gate applies to position C).
Equal gates keep the single-gate basis and signature; different gates change both. Sources are shared within each method. V1 loads the full force-input file;
V2 loads `captest-7953-v2-params-2` or its automatic latest file. Only five current,
usable `ACCEPTED` V2 routes with matching board instance, origin, span, layout,
model revision and connector/printed label enable a package. Failed fits replace
older successes in latest; history remains available. Wrong-method or obsolete
files are refused and the previous source stays selected. V2 electrical summaries
show each route's capacitances, slope, resistor, fitted ranges and record times.
Gains and calibration state are stored per method and connector/label branch.

**Latest V2 parameters.** V2 Fit keeps them in
`Results/TestBoard_7953/v2_test/v2_params_<board-instance-or-board>_latest.json`
(simulation `_latest_sim.json`, format `captest-7953-v2-latest-1`): one branch per
connector/printed label and, per route, the `current` entry plus up to 20 earlier ones.
A new fit that is not `ACCEPTED` becomes a failed entry without electrical values and
replaces the older success. A file with another board instance, origin, layout, span,
model family or mapping is renamed `..._<timestamp>_archived.json` and a new one started.
As with V1, a V2 Fit run or survey selects the latest file in both force tabs, replacing
a file chosen with **Load file**. An offline refit, applied revision or loaded parameter
set only refreshes the tabs when they already use the latest file or have no V2 source.
A change made during a force capture is applied after it ends. Selecting changed
electrical values starts a new calibration: the in-memory trials are cleared (saved
evidence stays). If the newer fit cannot be saved or read, the older model is deselected
until **Use latest measurements** succeeds or another file is loaded.

**Force Calibration** qualifies unloaded start-up before force. Defaults are 10 s
settling, a 2 s clipped-mean baseline, a 10 s fit window and an independent 10 s
check window: the first check is at 30 s. Windows grow only for their failed
precision/resolution checks, with a 120 s timeout. Reports name route and signed
package stationarity, resolution `R`, precision `U_corr`, the demonstrated bound
`D` and the random-walk assumption. Confidence is per check. The 10 mN systematic
and 10 mN statistical correction budgets over 60 s do not bound total force noise;
the resolution default is 30 mN. On success the final physical sweep defines `t0`,
with a saved zero seed per route. The first seed-to-after-`t0` interval counts in full.
V2 trials fit and verify their own corrections; later fits never rewrite older trials.
V1 standalone/frozen-correction verification remains available. V2 copies V1
polarity when available, otherwise warns about its initial +1 signs; its press
listener settles 3 s and starts detection and the 20 s timeout at `t0`. V1's listener
is unchanged. V2 has no V1 off-state controls: leakage uses `R_l`.

**Force Display Start** requires saved settled V_inf for the current acquisition.
Use **Calc V_inf** unloaded first; Start hides a new transient and checks the stored
reference before defining `t0`. It does not fit drift. No force appears before `t0`. The six plots show
the package sum and B/L/C/R/T contributions, using the same package gain. Gain
status is calibrated, provisional or initial. Parameters stay frozen for the run.

**Force Display sampling (slice 1a).** V1 and V2 now scan only the selected
PZT's five routes on one ADC; Force Calibration still scans all 50. The display
has its own **Sampling rate per route**, 0.5–20 kHz (default 0.6), and **SPI clock**
(default 20 MHz), with the actual Teensy divider clock alongside it. **Advanced**
contains gap (200 ns) and first-clock delay (25 ns). V1 shows those three timing
values read-only from its capacitance-fit acquisition signature. V2 allows its
own SPI and visibly warns per sensor outside the fit's `spi_hz_range`.
**Per-tab acquisition timing (slice 1b).** The 7953 Settings tab no longer has
SPI, gap, first-clock delay or park time. V1 Fit Auto and Manual, their tau_off
controls, and Force Calibration each remember independent timing. Capacitance
and off-state jobs send their selected SPI before measuring; the force-input
signature comes from the capacitance measurement snapshot, including park time.
Mixed timing in existing channel results is refused at force export; remeasure
those channels with the same timing. Force Calibration keeps its 50-route scan;
its package-measurement shortcut uses V1 Fit Manual timing and park time.
Scope Test remembers its own SPI, gap, park and first-clock delay. V2 Fit remembers
its SPI/lag matrix, first-clock delay and park frames; capv2 uses its mandatory
guard and independent lags, with no separate gap or park-us command field. Scope
and V2 Fit park on completion/cancellation and leave their clock in place; the
next acquisition sets its own clock. Existing settings load, with legacy timing
seeding the capacitance tabs. ADC124 Settings are unchanged. Calibration lag no
longer sets the display rate.

The rate maps to whole-microsecond lag using the calibration frame model with
five routes and the actual SPI clock: `lag_us = round((1/rate - base_sweep_s)*1e6)`,
clipped to 0–1,000,000 us. Limits apply to the requested rate; whole-us quantisation
can put the achieved estimate slightly outside an endpoint (500 Hz requests give
499.89 Hz at default timing). The timing panel shows requested
and estimated achieved rate, sweep period, lag, predicted `T_l`/`T_m`, and each
limit's reason. It refuses a request above the zero-lag sweep limit at the chosen
SPI. Before Start, V2 checks each sensor's model `R_l` against the engine's
`MAX_LEAK_RATIO = 0.02`; refusal names the sensor and its lowest valid rate. Start
also checks again using the measured `capv2timing` delta, before `capstart`.
The fit's `R_l` is an assumption, not a measured resistance.

**Hardware verification is pending.** The 20 kHz ceiling is unverified for sustained
streaming (about 200,000 sensor/Vmid samples/s); `OVERRUN`/`GAP` stops the run and
appears explicitly in the status and saved error. The prescribed frame model
predicts a 28.44 us zero-lag sweep at 20 MHz. The independent simulator measures
13.2 us with its default overhead, because it uses 12 frames and 100 ns overhead
rather than the rate label's 18 frames and 580 ns overhead. Neither number verifies
the hardware sweep or throughput. After stopping, the timing panel and recording
show per-route measured median `T_l` and `T_m` from timestamps beside predictions.
Force Display processes queued hardware packets in bounded batches (up to 64)
so one-packet-per-sweep streams can keep up with high visit rates. Every original
packet is CRC-checked and recorded unchanged; suspicious batches fall back to
individual validation with the same fault boundaries. Force Calibration retains
its original assembly path. Live graphs refresh up to 20 times/s, independently
of sampling rate; all samples still contribute to force and saved recordings.
Frozen loading-rate indicators are computed once per run. This reduces software
latency; live hardware press-to-display latency still needs verification.
V1 and V2 display captures and exact saved replay were tested at 0.6 and 3 kHz.
The same known weight at about 0.6, 3 and 10 kHz must still be checked on hardware
to verify transfer of d33 from the 50-route calibration. Long unloaded recordings
are still needed to validate the provisional settling defaults.

**Fit drift** is optional. While stopped, select **Fit duration** 10–600 s
(default 30 s). It first settles and averages V_inf, then fits drift for that
duration; a successful fit also saves V_inf. At its end, the
stream is stopped and its final packet and acknowledgement are drained before
calculating the drift statistics. Acquisition keeps one history in the capture
assembler instead of repeatedly copying the growing drift window. Stop drains
raw packets to a temporary disk spool first, then decodes and validates them;
CPU time spent decoding cannot consume the four-second acknowledgement deadline.
Missing/rejected acknowledgements, missing final packets, CRC errors and gaps
still invalidate the capture. The recording's `capture_stop` block reports queue
sizes, drained packets/bytes and acknowledgement/decode timings. A failed fit is
explicitly reported as discarded; its correction is not attached. The report under the
button gives each route's force rate ± 1 SD and second-half minus first-half change,
the package rate, `U_corr` and `R` over 60 s, the halves bound `D_pkg`, the noise walk
and any gate note or warning. It reports and does not gate. Opening a saved drift-fit
recording shows the same report. Calibration drift is never
borrowed by display. Basis, gain, polarity, scan or gate changes invalidate an
attachment. **Use saved drift fit** is checked by default: after restart or
reconnect, the latest valid matching drift-fit recording is rediscovered. The
label shows its age and source filename. A fresh session fit takes priority;
unchecking saved reuse prevents disk attachment and does not discard a fresh
session fit. Fit drift remains available to measure again. Physical drift may
change even with matching parameters; there is no automatic expiry threshold.
Only current-format, intact, completed successful fits with usable corrections
are reused; skipped invalid/obsolete candidates are reported in the label tooltip.
Applying saved statistics needs only the self-contained JSON; reopening full
recordings still needs their raw companions. Source files are never rewritten.
New recordings save fit source, content identity and age at Start. V2 rebases the
fit to the new baseline. Reopened recordings keep their own saved correction.
A cancelled fit keeps the previous fit. With a gate on, each route is judged on its own: a route whose gate is rarely
open, or whose fit fails, is left uncorrected (rate 0, no rebasing term) and the
other routes keep their correction. A correction passes its held-out second half
when the leftover drift is within the error budget, or when that half shows real
drift and the correction removes at least 75% of it. The package check covers only
the corrected routes. The report gives each route's result and its leftover drift;
the status line and drift label name the corrected positions. Correction is off
only when no route qualifies.

**Drift correction** redraws the entire live or reopened history immediately.
Checked shows `F_param - F_drift`; unchecked shows `F_param` and every plot title
and context says **drift correction off**. It is disabled with a reason without a
usable fit. V1 off-state leakage stays in `F_param`. V2 drift is accumulated per
visit with the baseline-rebasing term and is generally not a straight line.
The checkbox changes the view, never the saved data, gate decisions or calibration.

The gate is an integer 0–5 LSB, default 0 (off). Only a transition with **both**
samples in the frozen baseline band is zeroed; entry/exit steps count in full.
Zeroed fractions are reported. **Equivalent 1-channel loading rate** is shown per
route and as its maximum, using the package gain (labelled initial if applicable):
`threshold * LSB * (1-a) * c / (abs(d33_eff) * Delta_t)`.
It assumes one channel produces the package's full calibrated response. Actual
package loading sensitivity depends on its distribution across routes; this is
not the package's minimum loading rate. Ten seconds continuously outside the
band produces a warning, without re-zeroing. With the gate on, insufficient
passed exposure/blocks/rank leaves that route's drift uncorrected; start-up still
qualifies on the ungated stream.

V2 measures `capv2timing` at each Start (firmware 1.12.0 or newer). `T_m` and `T_l`
come from raw connection/release timestamps and that estimate. **Capture-path
timing assumed** is recorded with an additional 50 ns uncertainty. A leak ratio
`T_l/(R_l*C_pz) > 0.02` blocks capture with a supported-lag explanation. Timing
and voltage extrapolation warn; nonpositive `C_d` over the ADC span disables a
source. V1 `Tc`/`Toff` arithmetic stays unchanged.

Stop automatically saves raw `.cap`/`.npz`, force/drift `.csv` and
`captest-force-display-3` `.force.json` under `Results/TestBoard_7953/force_display/`.
The JSON freezes method, gate, labels, timing, baseline, `t0`, seeds, fit age,
rebasing delta and zeroed counts. Its `sampling` block records requested/estimated
achieved rate, per-route predicted timing and measured medians. Earlier display
recording formats are obsolete and are refused without migration. CSV preserves force columns and adds drift
columns; the seed rows are zero and `F + F_drift` reconstructs parameter force.
**Open recording** uses those saved decisions exactly. **Save display** adds a PNG
and graph view. Keep companion files together. Follow live and Visible history
only affect the view. Faults retain the last intact prefix and the faulty raw data.
Force Display scans and streams just the five package routes. Force Calibration
retains the 50-route scan and streams the package plus its final sweep-boundary
route when filtering is available; older firmware streams its whole scan.
Hardware validation of timing equivalence, array swaps and the statistical defaults
remains pending. The five recorded simulation deviations in the force plan remain
expected failures; no defaults were tuned to hide them.

The opt-in V2 simulator uses independent physical leakage, sharing and connected
response equations, known force waveforms and route distributions. Single-route
and distributed known-mass calibration/display meet L1 (5% or 0.02 N). V1 defaults
and the pinned 128-sweep capture bytes are unchanged. See the force plan's slice
records for full-suite results and the timing/noise/gate deviations.

### Off-state leakage (tau_off)

**Force capture traffic (test firmware 1.7.0).** Force Calibration automatically streams only the
selected package plus the final physical scan route when the firmware advertises `route_filter=1`, while still scanning all
50 routes with the same ADC frame/reset sequence and requested lag. Measured Tc/Toff drive the
calculation. The rate label shows scanned/streamed counts; raw recordings save both mappings and
replay correctly. A six-route one-sweep packet is 110 bytes instead of 638. Older firmware keeps full-stream
capture; recurring gaps recommend **Flash test firmware**. Restart CapTest before flashing the
new build, then remeasure unloaded drift and retry the workflow. Gap/CRC/overrun checks remain
strict. This reduces transport load; the reported 1.6.0 hardware failures still need a 1.7.0 retest.

**Force Calibration: t_off leakage [pC/s].** The editable default is **150 pC/s per channel**,
saved per PZT package. Set it to **0** to disable it. Positive current means sensor charge loss while
disconnected. The predictor subtracts `I_off * actual_Toff / capacitance` before the connected read
map, using extracted Cs where available or an explicitly labelled loaded C_total approximation.
This is an assumed constant-current model, separate from the measured tau_off test below.
It is an alternative to tau_off/fixed-lambda compensation; zero it before applying those corrections.
Changing it replays existing trials and clears the old unloaded correction and force fit: remeasure
drift, refit and validate. Live force, residual plots, evidence replay, full manifests and compact
SensorParams carry the same rate and capacitance basis. No initial d33 is exported as calibrated.

Use **Measure tau_off — selected ADCs** in **V1 Fit - Auto** for all valid inputs on the checked ADCs,
or **Measure tau_off — selected channels** in **V1 Fit - Manual** for the checked inputs. First measure electrical
parameters with **Vmid between samples**, or load a full force-input JSON. **Adaptive** is the default:
start with 0.1–300 ms, then choose each longer wait from compensated median voltage decay, increasing
by at most 2x. Stop at 40% decay, insufficient valid repeats/electrical coverage, or 10 s. Each repeat
recharges the sensor first. The initial short waits remain randomized with interleaved controls;
added wait stages also include short controls. Fixed short (0.1–30 ms) and extended (0.1–300 ms)
sets remain available. Keep sensors unloaded and hands away. **Stop** cancels the batch
and preserves completed measurements. A package-only measurement remains available in Force Calibration.
The **tau_off results** tab shows each channel's time constant in ms, 95% interval or lower bound,
acquisition/qualification/application status, failure reason and evidence filename. A channel without
usable electrical inputs is explicitly reported as failed; missing tau_off never means zero leakage.
`Acquired` and `rejected` can appear together: packets arrived, but the model did not pass its checks.
Short waits may be too brief to identify slow decay; `not_identified` with “extend the wait range”
means use Extended waits. A timeout or malformed reply stops the batch immediately, aborts an outstanding
wait on timeout, and leaves a **Stopped** progress label with the attempted/requested channel count and
the actual error. A stopped 10/50-channel batch is not still measuring at 20%. Partial/failed/cancelled
acquisitions cannot qualify, be applied or export a usable tau, including when loading older files.

**Longer preparation / median fit (11 November 2026):** **Extra preparation** defaults to **100 ms**
before every repeat; try **500 ms** or **1000 ms** on one channel to check history dependence. It needs
test firmware **1.6.0** (use **Flash test firmware**); **0 ms** keeps the legacy short sequence on 1.5.x.
The extra charging runs sensor/Vmid cycles in short cancellable batches, followed by a recorded final
preparation. Its automatic frame count now uses the measured C_total. Actual extra preparation time is
saved separately from Toff. The starting voltage is the median of the final nine preparation readings;
VD is also a median, both remeasured every condition. A change above 4 LSB between the first/last three
medians excludes the condition as `PREP_NOT_SETTLED`. The fit uses **median readings/times/references per
requested wait**, weighted by replicate count. Every raw repeat remains saved and used for noise,
stability and model validation; RMS/variance diagnostics retain their mathematical definitions. The
profile interval is approximate and conditional on that read model; 95% refers to parameter uncertainty,
not the time for 95% decay. Extended waits are selected by default.

**Compare linear and exponential decay across sensors (11 November 2026):** Extended mode adds only
100 and 300 ms to the short waits; 1 s and 3 s are no longer mandatory conditions. Adaptive mode adds
longer waits only where the preceding measurement shows insufficient decay. Its stop reason and largest
measured wait appear in results/CSV; the JSON retains each decision and complete extended plan.
Longer waits do not bypass model qualification or apply a correction automatically. Every attempted channel gets
two diagnostic fits directly to median **compensated sensor voltages before reconnection**: exponential
`V=A*exp(-Toff/tau_off)` and linear `V=a+b*Toff`. Both fit two parameters to the same valid points with
the same replicate weights. The results table shows exponential tau even when qualification rejects the
model, both RMS residuals in mV, the lower-RMS model (within 1% is "similar"), and the directly fitted
linear **V/s** slope. When a sensor-capacitance estimate is available, also show Cs and derived sensor
charge loss in **C/s**, `-Cs*b` (positive loss, negative charging). Cs is the extracted
`C_net = C_total - C_board` from an unflagged, matching-method measured board baseline; its provenance
is saved. Otherwise Cs and C/s stay blank, with no fallback to loaded C_total. C/s is a rate, not
charge: for approximately constant capacitance, `dQ/dt=Cs*dV/dt`, and `deltaQ=Cs*deltaV`. This sensor
capacitance estimate need not equal every parasitic remaining on the disconnected node. The selected
row also shows pC/s when available. Click a row for both fitted curves and residual plots.
Out-of-domain/invalid estimates are preserved in evidence and excluded from both fits equally.

V1 Fit - Auto measures all valid channels on the checked ADCs; V1 Fit - Manual uses checked channels. A per-channel
comparison CSV (`tau_off_comparison_<UTC>_<id>.csv`) is saved in the force_calibration results folder after
each batch, including a stopped batch's completed/partial records. Raw JSON and full input files retain
the candidate parameters, residual vectors, points and qualification separately. Loading older full files
can rebuild the comparison from their saved condition summaries/read map. Comparison candidates are not
automatically used for force; rejected fits do not become usable runtime parameters, and compact exports
retain only the qualified runtime model. No new firmware beyond 1.6.0 is needed for this comparison view.
Older comparison blocks using the loaded-C_total proxy are rebuilt for display from the saved conditions
and read map; a usable matching sensor-capacitance context is required for the new C/s value.

The measurement (TestBoard_7953 firmware 1.5.0 or later; **1.6.0 for longer preparation**) charges each channel
near VD, disconnects it for several measured times (`capoff`, no reads or recharge during the
wait), then probes once with the same read sequence; every repeat re-prepares. Conditions are interleaved in a
seeded random order with short-wait controls. `captest/offstate.py` fits `V_off(T) = V0 * exp(-T/tau_off)`
through the electrical read map, so a read floor above 0 V is not mistaken for a leakage target, and
qualifies it with held-out waits, residual structure, a free-target check, VD/control stability and a bounded
interval. The result is `qualified`, `bounded_negligible` (only a lower bound), `not_identified` or `rejected`;
a failed measurement keeps its raw evidence and any earlier qualified model. Nothing is applied by the
measurement: **Apply tau_off** replays the trials with the per-visit `lam = exp(-Toff/tau_off)`, clears the
unloaded correction and invalidates the gain and validation (it refuses while a fixed-lambda correction is
applied). tau_off is a combined off-state time constant of the tested wiring, it needs no Coff and no Roff is
reported. Scope is `parked` (the other channels do not scan during the wait). The electrical capalt fit applies
an applied model to its measured off times (`Settings.off_states`), and marks a long-off-time fit without a
model or bound `OFFSTATE_UNQUALIFIED`. Results are included on first full/compact export and update a
loaded bundle automatically; loading restores candidates for review and explicit application.
Firmware 1.5.1 fixes a three-cycle gap-count error seen in the first hardware run. The host recognizes
only that exact legacy discrepancy, records `GAP_COUNTER_ADJUSTED`, and derives corrected timing from
the frame timestamps without changing raw packets. Other timing discrepancies remain invalid. The corrected
build needs hardware validation (see the Force Calibration plan, section 6.4).

Electrical coverage and electrical quality are separate: a completed pass with
`HIGH_RESIDUAL` is not force-ready. Above-VD signals are recorded as provisional
extrapolation without a default 0.25 V ceiling. ADC headroom and below-fit coverage have
separate rejection reasons.

Use real known weights for gain fitting; choose **Workflow test only** for finger tests.
Enter calibration masses in grams (default `20, 50, 100, 200`; two weights are allowed).
The trial table also shows reference force in newtons. Mounting/contact text is optional
annotation; editing it preserves the session and each earlier trial's original notes.
Specify the maximum force error in newtons before a held-out validation can pass. Records
distinguish not fitted, fitted/provisional, validated and stale; only validated gains are
embedded in the force-input bundle. Force errors use the deployed endpoint accumulator
without subtracting a fitted event intercept.

The force plot has a dashed red zero reference. Force and raw residual plots share
one time axis and pan/zoom together, with independent vertical scales. Live plots
use the same last 30 seconds; completed trials and saved evidence show the full
selected interval in both plots. Residual peak downsampling preserves brief press
and release spikes when viewing a long recording.

**Relative polarity** provides fixed +1/-1 controls for B/L/C/R/T, saved per Array/PZT
group in the force-input file. Reverse an opposite channel before summing charge; unloading
remains signed (no rectification). Raw ADC/residual diagnostics keep their original signs.
Sign changes replay saved captures and invalidate drift/leakage corrections and force fits.
Remeasure drift and refit/validate d33_eff afterwards. Legacy files default to +1 for every
channel; the existing common output polarity is still applied once.

Before measuring drift or weights, use **Record press test** for the selected package.
After a brief noise sample, gently press and release the intended load-spreading
plate once. Both actions are detected automatically and recording stops shortly
after release: no stage buttons, minimum hold, or weight-trial baseline/drift wait.
The test does not change workflow-only mode or consume weight trials.
**Review press signs…** compares each channel's press/release charge separately,
ignoring the current sign map and the group sum. It proposes signs relative to the
majority press direction, with no assumption about C. Weak, invalid or conflicting
responses remain unclear and block Apply. Clipping/headroom is allowed for this
direction-only test and appears in Notes / reason, with the clipped sample count;
charge magnitudes from clipped signals are unreliable. Force calibration retains
its clipping checks. A steady group hold is not required for
this diagnostic. If no clear pair is detected, it stops after 20 seconds and you
can try again. Repeat at another contact position because mounting/bending can
change response directions. **Apply signs to
this package** explicitly saves the reviewed evidence with its recording hash in
the force-input file. Changing signs requires a new drift measurement and force fit.
Unknown finger force does not calibrate gain or establish physical electrode polarity.

**Evaluate leakage** proposes a correction; **Apply correction** replays original captures
and freezes a newly estimated unloaded bias. Apply, rollback, window edits and changed
acceptance limits invalidate the previous gain/validation. Refit and validate afterwards.

Before the weights, **Measure unloaded drift** records the same full scan with no added
load. **Minimum unloaded time** defaults to 30 s: exclude the first 10 s, fit each
channel's charge drift over 10-20 s and independently check 20-30 s. If any slope
changes, both windows slide later, up to a 120 s timeout. Longer minimum times split
the post-startup data equally between fit and check. Acceptance compares subhalves
of both windows and the sum of absolute channel changes against a force-equivalent
budget, so opposite signs cannot cancel. A qualified correction is frozen and used
before charge integration in both live and offline calculations. It never adapts
during a weight hold. Older saved residual-bias corrections remain replayable.
**Clear unloaded correction** returns to each trial's own baseline bias and replays earlier
trials. Changing the leakage predictor clears the separate unloaded correction. Raw
recordings and correction provenance are retained; this is not a measurement of Roff.

If Start trial is still checking a frozen linear drift correction, the prompt now
shows the current slope-change budget and mismatch from the saved drift. A fresh
unloaded measurement is needed if that correction no longer matches; waiting does
not automatically refit it. Capture gaps/CRC errors remain separate failures.
Live drift checks omit final timing statistics to reduce pauses in serial reading.
On drivers that support it, CapTest requests a 1 MiB receive buffer for the stream;
the driver may ignore that request. Final recordings still include full statistics.
Hardware force captures also use a dedicated serial receiver with a bounded 16 MiB
queue, so drift fitting, prefix hashing, replay and plot preparation do not pause
serial reception. Decoding and raw recording retain one consumer. Queue exhaustion
is an explicit capture failure; CRC, gap, clipping and other quality checks remain
in force. Simulated captures retain deterministic polling. This host change needs
no firmware update. A 500 us lag still needs a hardware retry to establish sustained
reliability; faster acquisition does not guarantee an unclipped press.
Without a prior unloaded correction, the initial baseline plot waits for its bias estimate
instead of showing uncorrected integration as force.

For a settling transient followed by linear drift, use **Drift test → first weight trial**
before collecting weights. It searches recent windows for a stable nonzero raw-charge slope,
fits and checks separate halves, then proceeds to the first weight prompt without stopping
acquisition. The correction is `dQ_corrected = dQ_raw - drift_rate * actual_visit_interval`.
It is frozen during the weight test. Subsequent Start trial runs recheck the same frozen
rate after settling before arming placement; they never refit it automatically. The
selected minimum time includes the 10 s startup exclusion and separate fit/check
windows; default 30 s. Settling may take longer, with a 120 s timeout. Failed settling never
falls back to fitting the startup transient. Reset trials to start a new combined run.
The [7953 user guide](../docs/guides/TESTBOARD_7953_CAPTEST_USER_GUIDE.md#force-export-and-force-calibration-testboard_7953)
describes the workflow and its physical limits.

Tests: `tests/test_sensor_groups.py`, `test_force_model.py`, `test_force_export.py`,
`test_capture.py`, `test_force_calibration.py`, `test_force_session.py`, `test_gui_force.py`,
`test_force_hardening.py`, `test_force_zero.py`.

## V2 Fit (TestBoard_7953, firmware 1.11.0 / 1.12.0)

The **V2 Fit** tab measures, per sensor, the sensor-side capacitance `C_pz` and the MUX drain
capacitance `C_d` of the v2 voltage model (plan:
[`plan-captest-testboard7953-v2.md`](../docs/plans/features/plan-captest-testboard7953-v2.md)):

```text
C_d(V) = C_d0 (1 + k (V_ref - V_t)),  C_tot = C_pz + C_d(V_t),  V_ref = Vref/2 = 1.25 V
a = (C_pz / C_tot) * exp(-T_l / (R_l C_pz)) * exp(-T_m / (R_eff C_tot)),  V_next = V_inf - a (V_inf - V_t)
```

`C_d` depends on the sensor voltage just before each reconnection (model revision
`testboard7953-v2-redistribution-rc-2`, 2026-11-24). With a constant `C_d` the board's transients
(about 0.1 V up to Vmid) left residuals of 7 to 24 LSB that grew with `|V - V_inf|`: early steps
settled faster and late steps slower than one constant gamma allows. A linear `C_d(V)` brought A1:0
and A1:2 of the 2026-11-24 session to 1.5 and 1.0 LSB (noise expectation 1.2 and 0.8 LSB), with
the same slope on both channels (k about 0.66 /V, `C_d0` about 6.5 pF), which points to the MUX/ADC
input rather than the sensors. `k = 0` is the constant-`C_d` model. Earlier parameter files and
sessions are obsolete and must be measured again. The data so far cannot tell a dependence on `V_t` from one on
`V_inf - V_t` (all transients start near 0 V and `V_inf` barely moves); records started from other
voltages would.

`R_l` is applied (default 10 GOhm), `R_m` comes from the CapTest R_bias table (shown read-only with
its source). The model lives in the shared engine (`pzt_force_engine.boards.testboard_7953.v2`,
voltage only; it is not registered as a force stage and v1 is unchanged). `T_l`, `Lag_l` and
`T_CS,l` (disconnected, leakage interval) were called `T_e`, `Lag_e` and `T_CS,e` before
2026-11-24. Files and firmware replies with the old names are refused; use firmware 1.12.0.

* **Acquisition** (`capv2`, see the firmware document): one sensor alternating with Vmid, an
  independent connected wait `T_m_lag` (`Lag_m`) and disconnected wait `T_l_lag` (`Lag_l`), both
  added to the firmware's mandatory guard. Every frame from a recorded pre-switch Vmid group
  through the settled tail is recorded, so the plot has no unrecorded gap. Each transition's two
  CS periods are measured separately from the frame timestamps (overhead, lags and interrupt pauses
  stay in the phase where they happened; nothing is averaged or scaled across phases), then
  `T_m = T_CS,m - delta_mux` and `T_l = T_CS,l + delta_mux`.
* **Switch delay** (`delta_mux`, CS fall to the second falling SCLK edge): a configuration-specific
  estimate. With firmware 1.12.0 the tab runs `capv2timing` once per ADC and SPI setting (software
  CS store and SPI launch, counter overhead removed) and combines it with the LPSPI CCR (PCS-to-SCK
  delay about half an SCLK period, so 100 ns rather than 25 ns at 5 MHz). With 1.11.0 the PCS-to-SCK
  delay comes from the divider formula and the software part is assumed. GPIO pin latency, LPSPI
  internal latency and the ADS7953 switching time stay unverified, so the timing report never
  calls the physical connection time verified.
* **Batch check** (1.12.0): the firmware's independent pattern duration against the same span rebuilt
  from the recorded periods (`BATCH_TIMING_MISMATCH` excludes the record). It checks period
  bookkeeping only; `delta_mux` cancels in `T_m + T_l`.
* **Order**: every timing cell and repeat of one sensor, its fit and its saved result, before the
  next sensor. Each transient follows a configurable sensor rest; a too-small startup span repeats
  after a longer rest, a record that does not settle is repeated with twice the frames.
* **Baselines**: clipped means, which keep the fraction of an LSB that a median loses: samples
  further than 5 x max(1.4826 MAD, 0.5 LSB) from the median are dropped and the rest averaged.
  `V_vmid` comes from the pre-switch group, `V_inf` from two settled tail windows (settling test:
  the two means within max(3 LSB, 3 SE) and drift within the same bound, SEs from a block
  bootstrap). Not settled is `NOT_SETTLED`, never a baseline, with the reason `spikes` (more than
  2 % of a window dropped), `baseline_step` or `drift`. This is analysis revision
  `testboard7953-v2-analysis-3`; sessions and records of earlier revisions are obsolete.
* **Fit window**: consecutive sensor samples from the first valid one (`V_0`) until 95 % of the
  transition is complete, `|V_i - V_inf| <= 0.05 |V_0 - V_inf|` held for 3 consecutive samples (one
  noisy sample does not end it). Later near-baseline samples are not fitted; the full trace is still
  recorded and plotted, the settled tail gives `V_inf`, and the fitted samples are circled.
* **Fit** (`captest/v2_fit.py`): one positive `C_pz`, `C_d0` and a slope `k` per sensor over all
  valid conditions, minimising the RMS of one-step errors in the transient windows; NumPy
  Levenberg-Marquardt (log capacitances, linear `k`, active-set bounds) from fixed starts. Either
  capacitance can be fitted, entered or loaded; `k` goes with `C_d` (fitted with it, entered next to
  it, or loaded from the file), and unchecking "C_d depends on V" fits the constant-`C_d` model. A
  fitted `k` with a standard error above 0.25 /V is `UNDERDETERMINED`. "Use loaded value"
  takes each channel's own loaded parameters (a file entry for that channel, or one mapped to it
  explicitly); a channel without them is refused, in single- and multi-channel runs and in
  reanalysis. Identifiability is judged on the complete model (Jacobian over `T_m` and `T_l`,
  condition number, covariance, record bootstrap with baseline perturbation): variation in `T_m` or
  in `T_l` can separate the capacitances. Also `R_l` sensitivity, hold-out repeat,
  `UNDERDETERMINED` and `MODEL_MISFIT` (noise-relative RMS or residual trend). Records flagged
  `VMID_UNSTABLE` or `VMID_RESET_OFFSET` are kept with their flags but never fitted, and a fit that
  contains one is `VMID_INVALID`, never `ACCEPTED`.
* **Shared C_d** ("Test shared C_d (ADC)"): one `C_d0` and `k` for every channel of the selected
  sensor's ADC in the session, one `C_pz` per channel, against each channel's individual fit of the
  same records. `SHARED_CONSISTENT` when every channel's RMS stays within 5 % + 0.1 LSB of its
  individual fit, else `SHARED_REJECTED`; the F statistic and individual-vs-shared z values are
  reported but do not decide (structured residuals make them over-sensitive). The test is a
  `shared_cd` analysis revision with one parameter snapshot per channel; the individual fits stay.
* **ADC C_d survey** ("ADC C_d survey", "View ADC surveys"): measures every routed channel of the
  selected ADC with the current timing matrix, fits `C_pz` and a voltage-dependent `C_d` per route
  (whatever the fit-mode controls say), then fits one shared `C_d0` and `k`. Each completed survey
  is appended to `v2_test/v2_cd_survey_<board-instance-or-board>.json`
  (`captest-7953-v2-cd-survey-1`) with ADC, connector, printed label, date, firmware, SPI and timing
  settings, per-route and shared `C_d0`/`k` with standard errors, RMS and a verdict:
  `SHARED_CONSISTENT`, `SHARED_REJECTED`, `INDIVIDUAL_FIT_REJECTED`, `INCOMPLETE_COVERAGE`,
  `SHARED_FIT_FAILED` or `INSUFFICIENT_EVIDENCE`. **View ADC surveys** compares them per ADC. A
  cancelled survey appends nothing and keeps the raw session. The survey is evidence only: no
  pooled value is applied. Its per-route fits are ordinary V2 fits, so they do update the latest
  V2 parameters, including replacing an earlier `ACCEPTED` fit when a route fails. Using one `C_d`
  record per ADC (Phase B) is not implemented; the plan asks first for surveys of all four ADCs,
  at least two arrays per connector, on more than one day.
* **Plots**: measured samples, one-step and recursive predictions, `V_vmid` and `V_inf` as labelled
  horizontal lines, residuals, **C_d vs V** and per-condition RMS versus `T_m` (or `T_l`). The C_d
  plot shows, per condition, the C_d that reproduces each measured step exactly (fitted `C_pz`,
  steps at least 20 LSB from `V_inf`, binned by 50 mV), the fitted `C_d(V)` line and, after a shared
  test, the ADC's shared line (dashed).
* **Measure and compare**: any supported SPI rate, `T_l_lag` and `T_m_lag`; a fresh unloaded
  measurement predicted with a frozen parameter snapshot and its own new baselines, saved as a new
  record linked to the snapshot (extrapolation and baseline shifts are flagged; nothing is refitted
  unless you press Refit).
* **Timing report** (per record, in the results text and in the record file): requested and actual
  SPI rate, both lags and the guard, measured phase periods with their spread, the calculated
  `delta_mux` with method, parts and uncertainty, the resulting `T_m` and `T_l`, the batch check and
  the firmware version, each marked measured, configured, calculated or assumed.
* **Files**: `Results/<board>/v2_test/<date>/<time>_session/` with `session.json`
  (`captest-7953-v2-session-2`), raw records (`captest-7953-v2-record-2`, the exact CV chunks plus
  the `capv2timing` reply, firmware version and timing method), append-only analysis revisions and
  parameter files (`captest-7953-v2-params-2`). Saved sessions open and refit offline with the same
  timing information. Earlier formats or model/timing revisions are reported obsolete, preserved
  unchanged and refused. Repeat those measurements.

Status: simulator-verified, then hardware-checked on A1:0 and A1:2 (2026-11-24). The board runs firmware
1.12.0 (timing additions; confirmed 2026-12-04). Simulator tests check arithmetic and bookkeeping, not the physical MUX
switching instant. Tests: `tests/test_v2_timing.py`, `test_v2_timing_improvements.py`,
`test_v2_session.py`, `test_v2_fit.py`, `test_v2_io.py`, `test_gui_v2_test.py`,
`test_v2_cd_survey.py`, `test_gui_v2_cd_survey.py`, `test_gui_force_v2_latest.py` and
`pzt-force-engine/tests/test_testboard_7953_v2.py`. The survey is simulator-tested only.

## Folders

Measurement-specific analysis reports belong beside their recordings in the
appropriate `Results/<board>/.../analysis/<run>/` folder. Project-wide reports
belong in `docs/reports/`; do not create a separate root `output/` folder for them.

```text
boards.json         the board registry (see below)
boards/<id>.json    descriptor of a board: data (channels, VREF, VMID, SPI range, defaults, bias sources)
captest/            package: protocol, capfit (numerics), runner (sessions), client, link, simbase,
                    settings, cli, gui, flasher, boards/ (registry + one driver module per board)
scripts/            flash_firmware.ps1 / .sh: build + upload the test or production firmware of any board
tests/              pytest suite: offline, simulated boards (parametrised over boards.json), headless Qt
tools/              validate_qspice.py (optional, needs QSPICE64.exe)
Results/, settings/ local output and per-board saved settings (not committed)
```

Common code stays common (framing/CRC, serial link, client, fit, runner, results/exports, settings, plots, flasher); everything that differs between boards is in the descriptor (data) and the driver (code).

## The registry

`boards.json` lists the boards. `descriptor` is relative to this folder, every other path to the repository root. The loader validates every entry (required keys, unique ids, descriptor and driver load, the firmware projects exist and contain the named PlatformIO environment, flash scripts and documents exist); a broken entry stays in the list **disabled with the reason** (greyed out in the board selector, shown by `--list-boards`) and never breaks the others.

## Firmware switching

The Teensy runs one image at a time. `scripts/flash_firmware.ps1 -Board <id> -Firmware test|production [-Port COMx] [-DryRun] [-Yes]` (bash: `flash_firmware.sh --board <id> --firmware test|production [--port P] [--dry-run] [--yes]`) reads the projects and environments from `boards.json`, shows what it will flash and only uploads an image (nothing else is erased; neither firmware keeps EEPROM/flash state). It refuses the `teensy41_profile` and `teensy41_pcbdiag` environments. Every firmware project has `flash_test.*` / `flash_production.*` wrappers. The GUI buttons **Flash test firmware** and **Restore production firmware** call the same script (confirmation dialog, log, reconnect).

## Adding a board

1. **Firmware project** with the CapTest firmware, answering `capstatus*` with the keys `firmware=`, `board=`, `protocol=` and `mcu*` with its firmware name (see the two existing protocol documents; reuse the production sources read-only).
2. **Descriptor** `boards/<id>.json`: copy a neighbour; keys `id, name, adc{bits,vref_volts}, vmid_volts, spi{min_hz,max_hz,default_hz}, channels{syntax, example, id_columns, display, group_title, ...board specific layout}, connection_model, touches, defaults, settings_fields, discharge_check, vmid_read, bias, simulator`. `defaults` are the initial `Settings` values; `settings_fields` selects which settings the GUI shows (names from `captest/gui.py FIELD_SPECS`).
3. **Driver** `captest/boards/<module>.py` with `create_driver(descriptor, entry)` returning a `BoardDriver` (see `captest/boards/base.py`): channel model (`groups`, `parse_spec`, `key`, `display`, `identity`), default bias table, planning (`single`, `plan`: which channels one burst reads and which sensors it touches), `measure` (build the burst command, return the raw packet and its decoding), `decode`, `analyze` (turn the burst into `capfit.BurstRecord` and `capfit.analyze_record`), `vmid`, and the simulator (`sim_config`, `create_simulator`).
4. **Entry** in `boards.json` (firmware block, docs block, flash script stems).
5. **Simulator profile**: the emulated device behind `create_simulator`; it must also answer as the production firmware (`kind="production"`) so the switching UI can be tested.
6. **Tests**: the registry test and the board-parametrised end-to-end and GUI tests pick the new board up without edits; `tests/test_registry.py::test_adding_a_board_is_one_entry_a_descriptor_and_a_driver` builds a throw-away board from scratch to prove it.

Keep `capfit` board-neutral: it takes times + voltages (+ baseline) + R_bias and returns tau / C_total / ratio / flags.


### Settled display V_inf and sensor R_l (slices 2–4)

**Calc V_inf** measures unloaded per-sensor baselines. Provisional defaults are
5 s adjacent windows, mean change below max(0.1 LSB, 3 SE), slope below 0.02 LSB/s,
no clipped-mean spike flag, then 10 s averaging; timeout 180 s. Controls are in the
display and remain provisional until hardware recordings validate them. Seconds,
visits, clipped mean/SE, windows, slope and reference are recorded. Optional slow
simulator voltage uses `display_slow_settling_lsb` and `display_slow_tau_s` in both
continuous display and capv2; zero amplitude preserves existing output.

`force_display/vinf_latest.json` stores latest and history per board instance/origin,
connector/label/route, actual SPI, gap, first-clock delay, lag and ADC span. V1/V2
share it; gain, gates, R_l and electrical refits are excluded from the key. A fresh
completed not-settled result supersedes the old value. Cancelled/failed captures
retain it. Invalid catalogues are reported and preserved under an `_invalid_`
filename before a fresh acquisition creates a replacement, without format migration.
New measurements report old/new LSB and mV, age and model/gain-based apparent drift;
the recording retains that comparison.

**Start** requires a saved matching value, hides the new transient until the measured
settle time plus 20%, and checks another window within 0.3 LSB of the reference.
Mismatch keeps force hidden and offers **Recalc V_inf**. Stored V_inf is used;
`t0` and predecessors come from the final check sweep and the first transition
counts in full. The GUI uses the settled workflow for both methods; shared
calibration and low-level diagnostic helpers retain their existing startup policy.

A package is displayable with at least one usable sensor. **Include sensors** can
exclude routes. Missing/not-settled sensors have grey legend entries and plot
labels; the total is explicitly partial/lower bound, with unchanged d33 and no
rescaling. Missing CSV cells are empty, never zero; the total header says partial.
Electrical calibration keeps its complete-package requirements.

V2 has one **R_l** field per B/L/C/R/T, with source, fitted SE when applicable,
minimum rate, **From fit**, and **All from fit**. Overrides copy the display model,
invalidate its drift key and preserve its V_inf key. Preferences belong to the
physical board/connector/label/package. V1 shows leakage sources instead. Open
recordings recompute R_l; **Save display** exports a new replay variant with changed
values and source identity, leaving the original JSON/raw companions unchanged.

**R_l fit** in V2 Fit fixes current accepted C_pz, C_d0, k and R_m. It acquires at
20 MHz, Lag_m=0 and Lag_l=0, 0.25, 0.5, 1, 2, 5, 10, 20 ms: three repeats through
2 ms, one above, under the existing 32768-frame/600 s caps. Used records need settled
V_inf and 1000 settled visits. The shortest records cannot span the default seconds
windows within that cap: they report NOT_SETTLED and are excluded; thresholds
are not silently reduced. The voltage fitter uses the exact exponential without
the force inversion leak-approximation limit.

Reports include all/short/per-lag estimates, RMS and residual trend (limit 0.3),
a fit excluding the first second, and V_inf against measured T_l. Inconsistent
long lags are MODEL_MISFIT and use an acceptable short-lag fit. Unresolved R_l gets
an informative 95% profile lower bound, plus its estimated 500 Hz drift effect per
LSB at the stated gain. Profile uncertainty assumes Gaussian weighted independent
residuals, with variance inflation and local-Jacobian SE. Search-bound,
uninformative or failed fits do not become defaults. Raw records and R_l analyses
survive save/reopen. Latest entries carry R_l, origin, SE, lag range, status and
hash-checked fixed-electrical evidence. A matching valid value/bound becomes the
display default; invalid/mismatched evidence falls back to the assumption.
Capacitances and saved d33 are preserved; drift depends on effective R_l.

Hardware still needs sustained-rate/timing checks, known weight at several rates,
long unloaded recordings to tune settling, and R_l identifiability/slow-process
checks. Firmware stays frozen at 1.12.0.
