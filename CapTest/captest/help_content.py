"""In-app reference for the measurements, result columns and controls."""

from html import escape

from . import capfit


COLUMN_HELP = {
    "array": "Physical sensor array, numbered 1 and 2 on TestBoard_ADC124.",
    "mux": "Multiplexer within the array, numbered 1 through 4. Each MUX has its own shared output node and bias resistor.",
    "input": "External MUX input address. Inputs 0 through 5 are routed on every MUX; input 6 is routed only on MUX4. Address 7 is VMID, not a sensor result.",
    "adc": "Physical ADS7953 converter, numbered 1 through 4.",
    "channel": "Routed sensor input of the selected ADS7953 converter, numbered from 0.",
    "fit_model": "Model actually used for the accepted bursts: 1exp, 2exp, or mixed when different bursts used different models. Requesting two exponentials can still select one when the second component is not justified.",
    "tau_us": "Fitted RC time constant in microseconds. A single exponential completes about 63% of its recovery after one tau. For two exponentials this is tau_slow. It is fitted to the voltage-versus-time samples, not measured by a threshold crossing.",
    "tau_fast_us": "Fast time constant of the selected two-exponential fit, in microseconds. A dash means that component was not used.",
    "fast_pct": "100 * A_fast / (A_fast + A_slow): the fraction of the fitted voltage step assigned to the fast component. This is an amplitude fraction, not a capacitance fraction.",
    "c_total_pf": "C_total = tau / R_bias, converted from farads to pF by multiplying by 10^12. Includes the shared MUX output node and the connected sensor side. With two exponentials this uses the slow time constant and is an effective model-dependent capacitance.",
    "c_total_tol_pf": "C_total * R_bias tolerance (entered percent / 100). This is only the uncertainty contribution from the assumed resistor tolerance; it excludes fitting, timing, calibration and model errors. It is not the standard deviation across bursts.",
    "c_total_shift_pct": "100 * (C_total / C_total_1exp - 1). Compares the selected model with the single-exponential result. It is zero when the single exponential is used.",
    "c_total_1exp_pf": "tau_1exp / R_bias in pF, from the single-exponential fit to the same retained samples.",
    "c_total_2exp_pf": "tau_slow / R_bias in pF, from the valid two-exponential fit to the same retained samples, even if that fit was not selected. A dash means no valid two-exponential fit.",
    "c_total_method": "How C_total was obtained. tau_over_r: tau / R_bias of one connection. On the TestBoard_7953 this reads low, because a charge moves into the node every frame (FRAME_DEPENDENT), so use it to compare channels, not as a capacitance. vmid_cycles: the 7953 fit of the cycle-to-cycle approach to VMID, which does not depend on the frame period.",
    "c_board_pf": "Board baseline: the C_total this input read with no sensor connected (PCB routing, the MXO path to the op-amp and the mux and op-amp inputs), from the saved baseline. Empty unless 'Subtract board baseline' is on and the baseline has this input.",
    "c_net_pf": "C_net = C_total - board baseline of the same input, in pF: the capacitance the sensor and its strip add. It assumes the board and sensor capacitances add (checked on small sensors; on the large ones about 4 pF is left over). Empty without a baseline for this input, or when the baseline was taken by another C_total method (hover the cell for the reason). C_total itself is not changed. The tolerance and standard deviation columns belong to C_total.",
    "ratio": "C_D / C_total = (V0 - V_s0) / (V_D - V_s0). V0 is extrapolated from the selected fit; V_D is the measured pre-connect baseline; V_s0 is the assumed sensor start voltage in Settings. Undefined when the baseline is missing or the denominator is effectively zero. Only physically meaningful when V_s0 and the charge-sharing model are valid. Empty for one connection per burst on the 7953 (FRAME_DEPENDENT) and for Vmid between samples, which reports C_share instead.",
    "ratio_1exp": "(V0_1exp - V_s0) / (V_D - V_s0), using the single-exponential fit. Uses the same baseline and start-voltage assumption as the selected ratio.",
    "ratio_2exp": "(V0_2exp - V_s0) / (V_D - V_s0), using the valid two-exponential fit. A dash means that value is unavailable.",
    "c_d_pf": "C_D = ratio * C_total. Estimates capacitance of the shared MUX output node. It inherits the start-voltage and model assumptions of the ratio. Empty for Vmid between samples: its C_share is not this node capacitance (see C_share [pF]).",
    "c_share_ratio": "Vmid between samples only: C_share / C_total at V_D, the fraction of the sensor-side charge taken at each connection. Fitted as c0 + c1 * d, with d the distance below V_D; this is c0. It is an effective connection factor, not C_D / C_total.",
    "c_share_pf": "Vmid between samples only: C_share = c0 * C_total at V_D, an effective connection capacitance. It combines the node capacitance with the charge each connected frame moves (about 6.5-6.8 pF at V_D on the four channels checked), so it is NOT the node capacitance C_D and must not be subtracted from C_total as a parasitic until the node part C_n is measured. C sensor and C_PZT stay empty.",
    "c_sensor_pf": "C sensor = C_total - C_D. This is the sensor-side capacitance, including sensor, traces and MUX input parasitics; it is not the bare PZT capacitance.",
    "c_pzt_pf": "C_PZT = C sensor - C parasitic (the Settings value in pF). This is an estimate after assumed parasitics are removed. Negative or implausible values can indicate invalid assumptions or a poor fit.",
    "leak_na": "Leak = (V_D - Vinf) / R_bias * 10^9 nA. Positive means the fitted final level is below the baseline; negative means above. It is an inferred net current, not a direct leakage-current measurement.",
    "v0_v": "Fitted node voltage at the instant of connection, t = 0. It is extrapolated from retained samples after the discarded points; it is not necessarily the first ADC voltage.",
    "vs0_est_v": "Cross-channel estimate of sensor start voltage. At least five usable channels sharing one output node are needed (ADC124: same array and MUX; 7953: same ADC). K = median(V0 * tau), expected V0 = K / tau, r = clamp(expected V0 / mean V_D, 0, 0.95), then Vs0 est = (V0 - r * mean V_D) / (1 - r). Assumes a common output capacitance, resistor and mostly zero-start sensors. This diagnostic does not replace the V_s0 setting; negative estimates are possible.",
    "vinf_v": "Asymptotic node voltage predicted by the selected fit as time tends to infinity. Compared with the measured V_D baseline to infer leakage.",
    "residual_rms_lsb": "sqrt(mean((measured voltage - fitted voltage)^2)) / LSB over retained samples, with LSB = VREF / 4096. Smaller values mean the selected model follows the recorded curve more closely.",
    "amplitude_lsb": "abs(Vinf - V0) / LSB: the fitted recovery step in ADC counts. A small step makes tau and charge-sharing estimates sensitive to noise.",
    "bursts_used": "Number of usable fitted bursts contributing to this row, which can be less than the requested Bursts per channel. Zero produces a failed/red row.",
    "since_previous_s": "Elapsed seconds since the previous tracked connection before this measurement's first burst. ADC124 also tracks connections caused by reading neighbouring MUXes at the same address. A dash means no earlier connection was tracked.",
    "fresh": "Yes: no earlier connection of this sensor since the board booted. No: it was connected on this boot, in this session or an earlier one (the connected channels are saved per boot in settings/<board>_session.json). A dash: the app has no complete record of this boot, so the board may have been used before (for example by another tool); it becomes known when the app sees the board reboot. It is software history, not proof that the sensor is discharged.",
    "flags": "Quality warnings from the bursts, plus aggregate/start-voltage checks. Amber rows contain flags; red rows have no usable fitted bursts; green rows have none of the implemented warnings. Green is not independent validation of wiring or calibration.",
}


SETTING_HELP = {
    "n_samples": "Post-connect samples requested per channel. Zero/auto sizes the window for about 6 * R_bias * Auto-N guess C. Increase N for SHORT_WINDOW or a slow recovery. ADC124 shares a 4096-frame burst budget across all channels read, including pre-connect frames, so requests are clamped to the available budget.",
    "c_guess_pf": "Capacitance guess in pF used only for automatic sample sizing. It does not constrain the fitted capacitance. Increase it if auto mode records too little of the recovery. Ignored when Samples per burst is explicitly set.",
    "park_us": "Time to hold the MUX output node at VMID before a burst, in microseconds. This establishes the output-node baseline; it does not ground or discharge the disconnected sensor.",
    "pre_samples": "ADC124 frames acquired before switching away from VMID. Rounded up to complete round-robin cycles across the converted inputs. More frames permit more baseline readings but consume part of the 4096-frame budget.",
    "gap_ns": "7953 CS-high interval between conversion frames, in nanoseconds. Changes physical frame period and acquisition time. The firmware checks the minimum 1000 ns frame period and 325 ns acquisition time.",
    "first_clock_delay_ns": "7953 assumed delay from CS falling to the first SCLK edge. The connection-time model adds 1.5 SCLK periods to this delay. This assumption changes the time origin and fitted V0; check it against the hardware timing.",
    "spi_clock_hz": "Requested serial clock frequency in Hz, limited to the selected board's range. The clock that runs is 240 MHz divided by a whole number (Teensy SPI divider, at most 257), shown next to the field: never below 933.85 kHz. It changes the sample spacing and automatic window size. A new burst is needed to measure at a different clock; changing settings cannot alter saved hardware data.",
    "hold_clocks": "ADC124 assumed sample/hold instant in SCLK periods after the start of a 16-clock frame. Sample time = reconstructed frame end - frame stamp latency - (16 - hold instant) / SPI frequency. This is a timing assumption to verify with equipment.",
    "enable_delay_ns": "ADC124 assumed analog MUX turn-on delay after the measured enable edge. Connection time = enable edge + this delay. It shifts t = 0 and the extrapolated V0, and therefore the capacitance ratio.",
    "pop_latency_ns": "ADC124 assumed delay from the real frame end to the firmware's result timestamp. Subtracted from reconstructed frame times when locating the sample/hold instant. This corrects the analysis time model, not the actual hardware latency.",
    "baseline_samples": "ADC124: average up to this many of the last valid pre-connect readings per converted input into V_D. If fewer exist, all available readings are used. No valid baseline produces NO_VMID_READING.",
    "per_address": "ADC124: one burst per array/address converts up to four MUX outputs round-robin. Unchecked means one burst per measured channel. Both choices physically connect the same address on all four MUXes of that array, including neighbours not read. This affects measurement planning, not the results-grid sort order.",
    "bursts": "Requested number of bursts per channel. Automatic acquisition runs passes across the selected channels and waits out the configured discharge interval when necessary. Usable per-burst results are averaged; M in the grid reports how many contributed.",
    "discharge_ms": "Minimum elapsed time between tracked sensor connections in automatic mode, in milliseconds. Manual measurement warns with TOO_SOON instead of blocking. This wait does not prove a zero start voltage: ADC124 sensors can retain charge for minutes. Use the discharge check to investigate drift.",
    "discard_k": "Ignore the first K post-connect samples of each channel before fitting, to reduce sensitivity to switching transients (ADC124 applies this after rejecting invalid codes). Excessive discarding can remove the fast part of the curve or leave FEW_SAMPLES. Re-analysis applies K to saved raw data.",
    "vref": "Voltage scale for the raw 12-bit codes: voltage = code * VREF / 4096. ADC124 has a fixed physical 3.3 V reference; editing this setting changes interpretation, not the board's electrical reference. VREF also sets the LSB used for residual and amplitude values.",
    "v_s0": "Assumed sensor voltage immediately before connection, used in (V0 - V_s0) / (V_D - V_s0). Zero is appropriate only for a known uncharged sensor. A power cycle or discharge wait does not guarantee zero. An incorrect value invalidates C_D and the separated sensor capacitances even when tau fits well.",
    "c_parasitic_pf": "Assumed input-pin/trace parasitic capacitance, subtracted from C sensor to estimate C_PZT. This does not change the fitted tau or C_total. Establish it from appropriate open-input or independent measurements.",
    "bias_tolerance": "Resistor tolerance entered as a percentage; 1% is stored as 0.01. The +/- tol column is C_total times that fraction. This is separate from the per-channel resistor value and does not account for all measurement uncertainties.",
    "method": "TestBoard_7953 acquisition method. Vmid between samples (the default; CapTest firmware 1.3.0, command capalt) connects the sensor for one frame, then returns the shared node to VMID for the set number of frames, repeated, as production does with VMID between channels. Every second cycle the sensor stays connected for the long-cycle gap. Each return to VMID resets the node to V_D, so the sensor's distance below V_D shrinks by a fixed ratio per cycle, which depends on the connected time through tau and not on the sensor's start voltage. Two connected times separate tau from C_share. One connection per burst (capburst) is the earlier exponential-fit method. Saved bursts are re-analysed by the method they were taken with.",
    "vmid_frames": "Vmid between samples: VMID frames after each sensor frame. On the test board one frame returned the node to within 0.6 mV of V_D, the same result as two.",
    "gap_long_ns": "Vmid between samples: CS-high gap of the connected frame in every second cycle, in nanoseconds. tau comes from the difference between the two connected times, so it has to be a fair part of tau; much longer and a few long cycles take the sensor to VMID, leaving few cycles to fit. Automatic (0) uses 0.3 x R_bias x the Auto-N guess C, limited to 4-40 us.",
    "fit_model": "Choose one exponential, or request two with automatic fallback to one. Both models are fitted to the same retained samples; the selected model drives tau, V0, ratio and capacitance columns. Changing this control re-analyses recorded samples without reconnecting a sensor.",
}


FLAG_HELP = {
    capfit.LOW_AMPLITUDE: f"Fitted step is below {capfit.LOW_AMPLITUDE_LSB:g} LSB. Noise can dominate the recovery estimate. Check the start voltage and connection; a larger window alone does not create a larger step.",
    capfit.HIGH_RESIDUAL: f"Selected-fit RMS residual exceeds {capfit.HIGH_RESIDUAL_LSB:g} LSB. Inspect the curve and residuals for noise, drift or an inadequate model; compare one and two exponentials.",
    capfit.PERIODIC_RESIDUAL: f"A residual spectral line has a period of 2 to {capfit.FRAME_PATTERN_MAX_PERIOD:g} retained-sample intervals, at least 1 LSB amplitude and 20 times the local spectral floor (requires at least 64 samples). Investigate repeating interference or conversion/switching effects; the flag alone does not identify the cause.",
    capfit.TOO_SOON: "The previous tracked connection was less than Discharge time ago, allowing 0.01 ms comparison tolerance. Automatic mode waits; manual mode can produce this warning. A neighbouring MUX's connection counts on ADC124.",
    capfit.VS0_SUSPECT: "The assumed sensor start voltage is suspect because the channel was connected too recently or its fitted V0 varies across repeated bursts. Check actual discharge behaviour before trusting the ratio or separated capacitances.",
    capfit.VS0_HIGH: f"Cross-channel Vs0 est is more than {capfit.VS0_THRESHOLD_V:g} V from zero, above or below. The estimate needs at least {capfit.VS0_MIN_CHANNELS} usable channels sharing an output node and assumes mostly zero-start sensors. Treat this as a diagnostic warning, not a direct start-voltage measurement.",
    capfit.FRAME_DEPENDENT: "TestBoard_7953, one connection per burst: tau depends on the frame period, so tau / R_bias reads low (1.7 to 4 times on the sweeps of 2026-10-30) and V0 does not follow the charge-sharing model. V0, C_D/C_total, C_D, C sensor and C_PZT are left empty. Use Vmid between samples for a capacitance.",
    capfit.VINF_NOT_SETTLED: f"Vinf mode: the median of the last quarter of the held burst differs by more than {capfit.VINF_SETTLE_LSB:g} LSB from the quarter before it, so the sensor was still charging when the burst ended. The measured Vinf is not a settling level; use a sensor with less capacitance or a longer frame period, or check the connection.",
    capfit.VINF_ALT_NOT_SETTLED: f"Vinf mode: the median of the sensor samples in the last quarter of the alternating burst differs by more than {capfit.VINF_SETTLE_LSB:g} LSB from the quarter before it, so the sensor was still approaching its settling level. The alternating Vinf is not a settled baseline; the burst was sized from the fitted capacitance, so check that fit and the connection.",
    capfit.OFFSTATE_UNQUALIFIED: "The sensor stayed disconnected for long between connections (the measured off time exceeds "
        "1 ms) but there is neither a qualified tau_off nor an independent bound showing the leakage negligible. The "
        "loss during the off time is absorbed into C_share and the offset q, so this fit is provisional and not "
        "interchangeable with a short-off-time fit. Measure tau_off (Automatic: checked ADCs; Manual: checked channels; "
        "firmware 1.5.1 recommended), review the tau_off results tab, apply it in Force Calibration, "
        "and re-analyse.",
    capfit.UNSTABLE_TAU: f"Across usable repeated bursts of this channel, the sample standard deviation of tau / mean tau exceeds {capfit.UNSTABLE_TAU_FRACTION:.0%}. The channel changes between bursts (history, contact, connection); do not trust its mean until the cause is found.",
    capfit.MIXED_METHODS: "This channel has usable bursts from more than one method (for example Vmid between samples and one connection per burst). They measure different things, so only the preferred method (most bursts, then Vmid between samples) is averaged; the others are listed in the row's message and left out. Re-analyse from the CLI with all methods to get one row per method.",
    capfit.VMID_RESET_FAILED: f"Vmid between samples: the Vmid reading that closes a cycle was not within {capfit.ALT_RESET_TOLERANCE_V * 1000:g} mV of V_D (or not tagged Vmid), so the node did not return to V_D. The model assumes it does; the cycle pair that follows is left out of the fit. Check the Vmid frames setting and the node.",
    capfit.V0_INCONSISTENT: "Across usable repeated bursts, sample standard deviation of V0 / abs(mean V0) exceeds 3%. Also adds VS0_SUSPECT. Investigate changing sensor charge, motion or unstable connection conditions.",
    capfit.VINF_OFFSET: f"The magnitude of the inferred net leakage exceeds {capfit.MAX_LEAK_NA:g} nA: abs((V_D - Vinf) / R_bias). Check the baseline, leakage paths and extrapolated final voltage.",
    capfit.NO_VMID: "No valid pre-connect VMID baseline was available. A recovery time constant may still fit, but ratios and derived C_D/sensor capacitances are unavailable. On ADC124, check Pre-connect frames and baseline data; on 7953, check the VMID-tagged responses.",
    capfit.FEW_SAMPLES: "Fewer than 16 usable samples remain after invalid-data rejection and Discard first K. The burst is excluded from aggregate means. Increase samples, reduce K appropriately, and inspect data errors.",
    capfit.FIT_FAILED: "No valid positive finite single-exponential time constant could be fitted, or acquisition failed before analysis. The burst is excluded from aggregate means. Inspect the Log and raw waveform; fix the acquisition or signal before interpreting capacitance.",
    capfit.INCOMPLETE: "Burst was truncated, aborted, had a transfer error, lacked a measured connection, or did not match the expected channel/data layout. The burst is excluded from aggregate means. Inspect the Log, connection and firmware status before repeating.",
    capfit.PERIOD_SHORT: "Frame timing failed a board-specific check. ADC124: firmware reports a short period, or reconstructed period is below 98% of 16 / SPI frequency. 7953: firmware reports it, or minimum result interval is below 1000 ns. Check clock and timing settings.",
    capfit.SHORT_WINDOW: "ADC124: the last retained sample is earlier than 4 * fitted tau after connection. The asymptote and time constant may be poorly constrained. Increase Samples per burst or Auto-N guess C; fewer inputs per burst allow more samples of one channel within the frame budget.",
    capfit.V0_OUT_OF_RANGE: "ADC124: fitted V0 is at or below -0.05 V, or at or above VREF + 0.05 V. The 50 mV margin allows small extrapolation errors. Check model fit, timing assumptions and reference voltage.",
    capfit.DATA_ERRORS: "ADC124 response contains non-zero bits above the 12-bit conversion code. Invalid readings are rejected. Inspect SPI integrity, clock and firmware; this does not detect swapped physical channels because ADC124 returns no channel tag.",
    capfit.CLOCK_OUT_OF_SPEC: "ADC124 burst clock is outside the board's 8 to 16 MHz specification range. Use a supported SPI clock and acquire again.",
    capfit.SWITCH_JITTER: "ADC124 firmware reports that the GPIO MUX switching sequence took more than 1000 ns. The edge is timestamped, but unusually slow switching warrants investigation of the timing and raw burst.",
    capfit.STAMP_GAP: "ADC124 firmware reports a result interval over three times the mean, or more than 10% of timestamps are rejected while reconstructing frame timing. Interrupts or stalls can disturb the assumed sampling schedule; inspect timing before trusting the fit.",
    capfit.TAG_MISMATCH: "7953 only: a retained response's channel tag differs from the requested input. Wrong-tag responses are rejected. Check channel selection and SPI sequencing; ADC124 has no channel-tag check.",
    capfit.ALT_SMALL_RANGE: f"Vmid between samples: the first sample was less than {capfit.ALT_MIN_START_V:g} V below V_D, so the sensor had not discharged since its last connection. Over so small a range tau cannot be separated from the per-connection charge (on the board such bursts were off by up to 20 %). The burst is excluded from the mean; wait longer between connections of a channel (Discharge time).",
    capfit.ACQUISITION_SHORT: f"7953 only: firmware reports an acquisition interval below {capfit.MIN_ACQUISITION_NS:g} ns. Increase the CS-high frame gap or lower the clock and acquire again.",
}


def _entry(title, text):
    return f"<h3>{escape(title)}</h3><p>{escape(text)}</p>"


def build_help_html(driver, columns, field_specs):
    """Build a board-specific document, using the same labels as the GUI."""
    adc124 = driver.id == "TestBoard_ADC124"
    baseline = (
        "ADC124 averages the last available pre-connect readings for each input into V_D. "
        "It reconstructs frame timing from result timestamps, rejects timestamp outliers from that "
        "timing-line fit, and applies the hold instant and stamp-latency settings. The measured "
        "MUX enable edge plus the turn-on delay defines t = 0. Samples during switching are "
        "excluded; each channel's retained data starts after Discard first K."
        if adc124 else
        "7953 averages the VMID-tagged readings at the end of parking and in the two lead frames "
        "into V_D. It accounts for the two-frame response pipeline, discards the first K sensor "
        "samples and rejects wrong channel tags. Cycle timestamps and the first-clock delay "
        "plus 1.5 SCLK periods define times relative to connection."
    )
    parts = [
        "<html><head><style>body {font-family: sans-serif;} p {line-height: 1.35;} "
        "h2 {color: #3979a8;} h3 {margin-bottom: 3px;}</style></head><body>",
        f'<h1>CapTest Help</h1><p>{escape(driver.entry.name if driver.entry else driver.id)}</p>',
        '<h2><a name="measurement"></a>Measurement and calculations</h2>',
        "<p>The board parks a shared MUX output node at VMID, connects a sensor, and records "
        "the voltage recovery. ADC voltage = code * VREF / 4096; one LSB = VREF / 4096. "
        "Only routed sensor channels produce result rows.</p>",
        f"<p>{escape(baseline)}</p>",
        _entry("Single exponential", "V(t) = Vinf - (Vinf - V0) * exp(-t / tau), where t is seconds "
               "since connection. The fit estimates V0, Vinf and a positive tau by minimising "
               "squared voltage residuals. C_total = tau / R_bias."),
        _entry("Two exponentials", "V(t) = Vinf - A_fast * exp(-t / tau_fast) - A_slow * exp(-t / tau_slow); "
               "V0 = Vinf - A_fast - A_slow. The displayed tau is tau_slow. The mapping of these "
               "components to separate physical capacitances is not established."),
        f"<p>Two exponentials are selected only when requested, the fit is valid, "
        f"tau_slow / tau_fast is at least {capfit.MIN_TAU_RATIO:g}, its RMS is below "
        f"{100 * capfit.MIN_RMS_IMPROVEMENT:g}% of the single-fit RMS, and the improvement exceeds "
        f"{capfit.MIN_RMS_GAIN_LSB:g} LSB. Otherwise the single fit is used.</p>",
        _entry("Vmid between samples (TestBoard_7953 default)", "The sensor is connected for one frame, "
               "then the node returns to VMID; every second cycle the connected frame is longer. With U_k "
               "the sensor sample of cycle k and d_k = V_D - U_k: d_(k+1) = exp(-Tc / tau) * ((1 - c) * d_k + q), "
               "Tc the connected time of the next cycle from the time stamps. For each tau the model is "
               "linear in (1 - c) and q; the tau with the smallest squared error is used. C_total = tau / "
               "R_bias, C_share = c * C_total (the charge taken per connection, as a "
               "capacitance reset to V_D). c is fitted as c0 + c1 * d because the once-per-frame charge "
               "grows with the distance from V_D; the C_share columns give it at V_D (c0). C_share is an effective connection capacitance, not the node capacitance, so C_D, ratio, C sensor and C_PZT are left empty for this method. The fit model column reads 'alt'. "
               "V0 is the first sample; Vinf is the level the sensor settles to after a short cycle, found by iterating the fitted model through the short and long cycles (the level after a long cycle is nearer V_D). Every cycle's closing Vmid reading must be within 5 mV of V_D, otherwise the pair of cycles is left out and VMID_RESET_FAILED is set. The sensor start voltage is "
               "not used, so the Vs0 check is skipped. The ln(d) tab (below the plots) shows ln of the distance d = V_D - sensor at the end of "
               "each cycle against the connected time only, with the fitted model run freely from the first cycle and a dashed line of slope -1/tau; "
               "the burst plot's red line instead predicts each point from the previous measured one."),
        _entry("Vinf mode (TestBoard_7953, V1 Fit - Manual tab)", "A separate process from the capacitance measurement. "
               "Per selected channel and repeat it takes three bursts. (1) A Vmid-between-samples burst: its fit gives the "
               "calculated Vinf. (2) A long burst that alternates the sensor with Vmid, one connected time, the way production "
               "runs the channels; the median of the sensor samples in its last quarter, the quiet period after the sensor has "
               "settled, is the alternating Vinf, the baseline production uses. The burst is sized from the fitted capacitance: "
               "as long again as the sensor needs to settle to within 3 mV of Vmid, at most the firmware's 2048 frames. "
               "(3) A burst that holds the sensor connected for about 12 tau; the median of its last quarter is the held Vinf. "
               "The Vinf tab shows millivolts from Vmid (V_D, the zero line), the three levels and their differences, with the spread over "
               "repeats; nothing is added to the results table. The calculated level belongs to the long and short cycles, the "
               "alternating one to equal short cycles and the held one to a continuous connection, and the node's offset "
               "below V_D depends on the frame period, so differences between them are expected. VINF_ALT_NOT_SETTLED and "
               "VINF_NOT_SETTLED say the sensor was still moving at the end of the alternating or held burst."),
        *([_entry("Scope Test tab (TestBoard_7953, firmware 1.10.0)", "Compares the MUX output on a scope with the "
               "ADC samples of one input. Choose ADC, channel, SPI clock (100 kHz - 20 MHz requested; the clock that runs, "
               "240 MHz / divider and never below 933.85 kHz, is shown next to it and used in the plan, metadata and file "
               "name; the Settings value is restored afterwards), lag between samples (0-1000 us; above 100 us the firmware "
               "enables interrupts during each lag, so no 20 ms limit), burst length in ms or samples, the V_inf time "
               "(default 5 s) and the Vmid warmup (default 20 frames: the minimum number of Vmid frames the park samples "
               "before the channel is selected). Each scenario starts parked on VMID (input 15): 1. VMID only; 2. the channel held every frame; 3. the channel "
               "with one VMID frame between samples. After the burst the same pattern keeps running for the V_inf time "
               "(sensor untouched), then the V_inf samples are recorded: V_inf is their median, the noise level their "
               "standard deviation, and the drift across the group shows whether the input has settled. Start opens "
               "a 3 s countdown before each scenario, to arm the scope (SINGLE); the Scope instructions box gives the probe "
               "point and the recommended timebase, vertical scale, trigger and memory depth per scenario. Plots: samples in "
               "volts with V_inf, and the difference between adjacent samples of the measured input; the metadata includes "
               "the bias resistor R_bias (Settings table), the channel sample rate, test length, number of samples and the recommended scope settings. Every run is "
               "saved in Results/<board>/GUI_Scope_Tests/<date>/ (JSON and CSV, named with time, scenario, channel, SPI clock "
               "and lag); Save image writes the plots. Import scope CSV draws a Rigol CSV export over the samples, aligned in "
               "time automatically (scope time = ADC time + shift; the scope offset is reported, not used for the match); "
               "the shift and offset can be set by hand, and the comparison saved as CSV. Alignment needs a curve: on a flat "
               "trace set the shift by hand.")] if driver.supports_scope_test else []),
        _entry("Board baseline (Settings tab)", "The PCB itself adds capacitance to every reading: routing of the "
               "sensor net, the path from the mux output to the op-amp (longer, and partly through the back "
               "plane, on some ADCs) and the input parts. It differs per ADC and channel (about 13-19 pF on the "
               "TestBoard_7953, roughly 0.12 pF per mm of channel route). To measure it, run every input with no "
               "sensor connected (Auto tab, all channels, a few bursts) and press 'Save current results as "
               "board baseline'; the file is settings/<board>_baseline.json. With 'Subtract board baseline' on, "
               "each result also shows its baseline and C_net = C_total - baseline, and the bar chart shows C_net. "
               "The measured C_total is never changed, and the switch can be turned on or off for results already "
               "on screen. It is only subtracted between values from the same C_total method, so a baseline taken "
               "with Vmid between samples does not apply to one-connection results. Take the baseline with the same "
               "method and frame settings as the measurements (the Settings tab says when they differ). "
               "Command line: --make-baseline RESULTS.json, --save-baseline, --subtract-baseline."),
        _entry("Charge sharing and assumptions","C_D / C_total = (V0 - V_s0) / (V_D - V_s0). "
               "C_D is the shared output-node capacitance; the remaining capacitance belongs "
               "to the sensor side. V_s0 is an assumption, not a voltage measured before each "
               "connection. Stored sensor charge, charge injection and timing errors can make "
               "the ratio unreliable even when the recovery fit looks clean. A power cycle, "
               "Fresh = yes or the configured discharge wait does not prove V_s0 = 0."),
        _entry("Repeated bursts and display", "Each numeric result is the mean of finite values "
               "from usable fitted bursts. FIT_FAILED, INCOMPLETE_BURST and FEW_SAMPLES exclude "
               "a burst; other flagged fits can still contribute. Flags combine warnings from "
               "all bursts and cross-channel checks. CSV/JSON also include burst variation. "
               "A dash means unavailable, not zero. Selecting a row plots its latest burst, "
               "so that plot can differ from the row's multi-burst mean."),
        '<h2><a name="columns"></a>Results columns</h2>',
        "<p>Rows stay in ascending numeric Array, MUX, Input order on ADC124, or ADC, Ch order "
        "on 7953, regardless of acquisition order. Identifiers retain the board's numbering.</p>",
    ]
    parts.extend(_entry(title, COLUMN_HELP.get(key, "Physical channel identifier."))
                 for title, key, _ in columns)
    parts.append('<h2><a name="flags"></a>Quality flags</h2>')
    parts.extend(_entry(flag, description) for flag, description in FLAG_HELP.items())
    parts.extend([
        '<h2><a name="settings"></a>Settings</h2>',
        "<p>These explanations follow the selected board's controls. Acquisition settings "
        "(sample count, clock, parking, burst count and scheduling) require new data. "
        "Re-analyse with current settings applies analysis choices such as R_bias, VREF, "
        "V_s0, parasitics, discarded samples and timing assumptions to saved raw samples. "
        "The fit-model selector re-analyses immediately. Save/load settings preserves these "
        "values per board; save raw bursts to retain the data for later analysis.</p>",
    ])
    for name in driver.settings_fields:
        parts.append(_entry(field_specs[name].label, SETTING_HELP[name]))
    parts.append(_entry("R_bias per channel [ohm]", "Editable bias resistance for each physical "
                        "channel, in ohms. C_total = tau / R_bias, so an incorrect resistor value "
                        "directly changes the capacitance scale. Defaults come from the board "
                        "configuration; verify actual values independently. Changing the table "
                        "and pressing Re-analyse recalculates stored results."))
    if getattr(driver, "supports_force_calibration", False):
        parts.append('<h2><a name="force"></a>Force export and Force Calibration</h2>')
        parts.append(_entry(
            'Force Display', "Force Display scans just the selected PZT's five routes (one ADC), independently of Force Calibration's 50-route scan and lag. Sampling rate per route is 0.5–20 kHz, default 0.6. The display owns SPI clock (default 20 MHz), Advanced gap (200 ns) and first-clock delay (25 ns); actual Teensy SPI is shown. V1 timing is read-only from the capacitance fit. V2 allows other SPI and visibly warns per sensor outside its fitted SPI range. The 7953 Settings timing controls have moved to each acquiring tab. V1 Fit Auto/Manual, their Off-state controls and Force Calibration remember independent SPI, gap and first-clock delay; park time belongs to capacitance and Off-state. Each capacitance/Off-state job sends its SPI, and exports use the capacitance snapshot including park. Mixed-timing channel results must be remeasured before force export. The calibration package-measurement shortcut uses V1 Fit Manual timing. Scope Test remembers its own SPI, gap, first-clock delay and park. V2 Fit remembers its SPI/lag matrix, first-clock delay and park frames; its existing mandatory guard replaces a separate gap. Scope/V2 park and leave their clock in place; the next acquisition sets its own. Legacy settings seed capacitance timing; ADC124 Settings are unchanged. Requested rates are limited to 500 Hz through 20 kHz. Whole-us lag is rounded, so the achieved estimate can fall slightly outside an endpoint; requests above the zero-lag sweep limit at the chosen SPI are refused. The read-only panel shows requested and estimated achieved rate, sweep, lag, predicted T_l/T_m, limit reasons and post-run measured medians from timestamps. V2 checks each model's R_l against MAX_LEAK_RATIO 0.02 before Start; refusal names the sensor and its lowest valid rate. V2 has per-sensor R_l, source, fitted SE, minimum rate and From fit controls. Overrides change the drift key but preserve V_inf. V1 shows its leakage sources. R_l remains assumed unless a matching valid R_l fit or lower bound exists. Open recordings recompute R_l; Save display exports a new replay variant without modifying the source. The 20 kHz streaming ceiling is unverified on hardware (about 200,000 samples/s). OVERRUN/GAP stops the capture and is shown in the status and saved error. At 20 MHz the prescribed frame model predicts 28.44 us for zero lag; the simulator measures 13.2 us using different frame/overhead assumptions. Hardware must measure this and check the same weight at several rates to verify d33 transfer. The sampling block records requested/estimated achieved rate, predictions and per-route measured median T_l/T_m. Earlier display recording formats are obsolete and refused. "
            'Choose Calculation method V1 or V2 independently in each force tab; sources are shared within each method. Select a package with at least one usable fit. Calc V_inf measures unloaded using provisional 5 s adjacent windows, mean change below max(0.1 LSB, 3 SE), slope below 0.02 LSB/s and no spike flag, then 10 s averaging; timeout 180 s. Start requires a saved physical-key match, hides a new transient for the measured settle time plus 20 percent, and checks another window within 0.3 LSB of the reference. A mismatch keeps force hidden and offers Recalc V_inf. Stored V_inf is used, with t0 at the final check sweep. It does not qualify or fit drift. No force is shown before t0. All five route seeds are zero; the whole first transition after t0 is counted. Each route uses the common package d33_eff, labelled calibrated, provisional or initial. Fit drift is optional: while stopped choose 10–600 s, default 30 s; acquisition first settles and averages V_inf, then fits for that duration. Successful fits also save V_inf. The catalogue keeps latest/history per board instance/origin, connector/label/route, actual SPI, gap, first-clock delay, lag and span. Method, gain, gates, electrical refits and R_l are excluded from its key. Cancelled/failed captures retain it. New measurements compare old/new voltage, age and apparent drift. Invalid catalogues are preserved when remeasured. Capture is stopped and its final packet and acknowledgement are drained before calculating drift statistics. Raw stop data is spooled before decoding, so decoding time cannot consume the acknowledgement timeout. Genuine stop or data-integrity failures still discard the fit and show the reason; capture_stop records queue and stop timing diagnostics. The report gives each route rate with 1 SD and its second-half minus first-half change, the package rate, U_corr and R over 60 s, the halves bound D_pkg, the noise walk and gate warnings; it does not gate. With a gate on, each route is judged on its own: a route whose gate is rarely open, or whose fit fails, is left uncorrected while the others keep their correction. A correction is kept when its held-out half leaves drift within the error budget, or when it removes at least 75% of real drift there. The report shows the result and leftover drift of each route; the status line names the corrected positions. Use saved drift fit is checked by default and rediscovers the latest valid matching current-format display fit after restart/reconnect. Age and filename are shown. Fresh session fits take priority independently of saved reuse. Fit drift can measure again; physical drift may change despite matching settings, and there is no automatic expiry. Integrity, completed successful capture and correction, finite values and recomputed identity are required. Invalid/obsolete candidates are reported and skipped. Applying saved statistics requires only the self-contained JSON and never rewrites it. New recordings save fit source, identity and age; V2 rebases to its new baseline. Reopened recordings retain their own saved correction. Calibration drift is never borrowed. Basis, polarity, scan, gate or gain changes prevent reuse. Drift correction redraws the whole live or reopened history immediately, without changing the raw data or saved force. When off, every title and the context say drift correction off. With no usable fit it is disabled with a reason. V1 off-state parameters stay active in parameter force. Stop saves raw cap/npz, force/drift CSV and captest-force-display-3 JSON. Save display adds a PNG and graph view. Keep companion files together; Open recording uses saved timing, baseline, t0, seeds, gate and drift exactly. Live graphs refresh up to 20 times per second, independently of the sampling rate. All visits are integrated and recorded; batching does not average or discard samples. Follow live and Visible history affect only the view. Stream faults retain the last intact prefix; clipping/extrapolation remain warnings.'))
        parts.append(_entry(
            'R_l fit', "In V2 Fit, R_l fit fixes current accepted C_pz, C_d0, k and R_m. It acquires unloaded at 20 MHz, Lag_m zero, Lag_l 0 to 20 ms; three repeats through 2 ms and one above. Used records need settled V_inf and 1000 settled visits within the frozen frame/time caps. Short records that cannot span provisional seconds windows report NOT_SETTLED. The exact voltage exponential is fitted without the force leak-approximation limit. Reports show all/short/per-lag fits, RMS/trend, exclusion of the first second, and V_inf versus measured T_l. Inconsistent long lags are flagged and use a valid short-lag estimate. Informative 95 percent profile lower bounds replace unidentified point values, with estimated 500 Hz drift effect and stated gain. Uncertainty assumes Gaussian weighted independent residuals, with variance inflation and local-Jacobian SE. Raw records/analyses are saved. Matching hash-checked latest-file results become defaults; invalid evidence, changed electrical parameters or failed fits fall back to the assumption. Hardware validation remains pending."))
        parts.append(_entry(
            'Force-input file', 'V1 Fit - Auto, V1 Fit - Manual and package measurements publish full captest-force-inputs-2 files and a compact SensorParams companion. V1 requires the full evidence file. V2 loads captest-7953-v2-params-2 or captest-7953-v2-latest-1; Use latest measurements retries a failed automatic save. V2 calibration needs five current usable ACCEPTED route fits; Force Display needs at least one. Missing/not-settled/excluded sensors are grey and named; partial totals keep d33 without rescaling, and missing CSV cells are empty. Include sensors can explicitly exclude routes. Fits need compatible board instance, origin, mapping, span, model revision and connector/printed label. Failed packages are disabled with reasons. A failed latest fit invalidates an older success; history is retained. Wrong-method and obsolete files are refused while keeping the previous source. Both tabs show acquisition times, fit times, revisions and source. Hardware and simulated latest files are separate. Gain and calibration records are method-specific. Changing a source clears dependent controller/frame selection. As with V1, a V2 Fit run or survey selects the latest V2 parameters in both force tabs, replacing a loaded file; an offline refit only refreshes a tab that already uses the latest file or has none. During a force capture the change waits until it ends. If the newer fit cannot be saved or read, the older V2 model is deselected.'))
        parts.append(_entry(
            'ADC C_d survey', 'In V2 Fit, ADC C_d survey measures every routed channel of the selected ADC with the current timing matrix, fits C_pz and a voltage-dependent C_d per route and then one shared C_d. Completed surveys are appended to v2_test/v2_cd_survey_<instance>.json; View ADC surveys compares them per ADC. A cancelled survey appends nothing and keeps the raw session. No pooled value is applied. The per-route fits are ordinary V2 fits: they update the latest V2 parameters, and a failed route replaces an earlier accepted fit. One C_d record per ADC is not implemented; it needs surveys of all four ADCs, at least two arrays per connector, on more than one day, and a decision.'))
        parts.append(_entry(
            "Estimated electrical recovery", "Select healthy measured donors with explicitly matching "
            "sensor size/type, wiring and strips-off boundary. The estimate is median(loaded minus "
            "each donor's own board blank), plus the target's measured blank. Normally the target's "
            "raw transitions are refitted at this capacitance. Borrowing same-ADC switching coefficients "
            "is a separate experimental option. Review the preview; originals and donor hashes are kept. "
            "Estimated provenance remains visible and requires independent package-force validation."))
        parts.append(_entry(
            "Guided calibration", "The board scans all routes of both arrays while you place and "
            "remove your entered known masses (default 20, 50, 100, 200 g; two weights are allowed). "
            "Use comma-separated gram values; trials run from smallest to largest. The table's Force [N] "
            "column is the expected total force, mass [g] / 1000 times gravity. The unloaded baseline fixes a per-route "
            "bias that is then frozen; each event is a step plus a drift ramp; a common signed "
            "slope gives the effective d33_eff of the package. Clipping, or a voltage that falls "
            "below the range of the electrical fit, rejects a trial and stops the escalation; a "
            "voltage above VD is provisional extrapolation without a default 0.25 V ceiling. "
            "Retry the failed mass before heavier masses. Workflow-only finger tests preserve "
            "evidence but cannot fit known-mass gain. Cancelled/rejected attempts survive reset; "
            "Open saved trial evidence replays their marks and model offline."))
        parts.append(_entry(
            "Comparing force and residuals", "The force plot has a dashed red reference at zero. "
            "Both plots share the same time interval and pan/zoom together, with independent force and voltage axes. "
            "Live plots show the same last 30 seconds; completed trials and saved evidence show their full selected interval. "
            "Brief residual spikes are preserved when viewing long recordings. Residuals keep the original electrical signs."))
        parts.append(_entry(
            'Relative channel polarity', 'Each B/L/C/R/T route has a fixed +1 or -1 sign before package summation, with no second sign on the sum. V2 initially copies V1 signs when available, otherwise uses +1 with a warning. Record press test and Review press signs to confirm them. V1 listens from Start as before; V2 settles for 3 s, freezes its baseline and starts detection and its 20 s timeout at t0. Press and release naturally; no stage buttons or minimum hold are required. Clipping/headroom is reported for this direction-only check; clipped magnitudes are unreliable. Weak or conflicting channels remain unclear. Apply is enabled only when every route is clear. Raw voltages retain their electrical signs. Signs are saved per method/package/connector/label; a change invalidates gain and drift. V2 old trials retain their own baseline and correction and must be repeated after a basis change.'))
        parts.append(_entry(
            "Notes and acceptance controls", "Mounting notes describe the fixture or plate; contact position "
            "describes where the weight touches it. Both are optional annotations, logged and saved with "
            "trial evidence; editing them does not reset the calibration. Max. validation error is the "
            "allowed absolute error against held-out known-weight force, not a limit on the applied load. "
            "Leave it unset for a provisional fit. Hold drift / step limit is the allowed accumulated "
            "change during the hold divided by the loading step: 0.150 means 15%. It checks drift without "
            "correcting it. The optional excursion guard is an experimental above-VD voltage cutoff; "
            "normally leave it Off. Hover the field or its label for more detail."))
        parts.append(_entry(
            'Drift test → first weight trial', 'Force Calibration performs unloaded start-up qualification before force, for V1 and V2. Defaults: settle 10 s, measure the preceding 2 s baseline, fit 10–20 s and check 20–30 s. At each check it reports route and signed-package stationarity, resolution R, precision U_corr and the demonstrated bound D. Fit and check windows grow only on their respective failed tests, up to the 120 s timeout. All confidence claims are per check. The package drift-correction budgets are 10 mN systematic and 10 mN statistical over 60 s; the resolution limit is 30 mN. They do not bound integrated measurement noise. On success the saved final-sweep t0 and seeds define zero and acquisition continues to the weight prompts. V2 fits and verifies a new correction for every trial. V1 standalone and frozen-correction verification remain available. Capture faults retain raw evidence and allow retry; a qualification timeout saves its report with no force.'))
        parts.append(_entry(
            'Measure unloaded drift', 'Keep the same wiring and plate, with no added mass and hands off. This uses the same adaptive calibration qualification, with its recorded baselines, windows and uncertainties. A nonzero stable slope is allowed. Threshold 0 preserves the linear drift calculation; a nonzero gate fits accumulated passed charge against passed exposure. Insufficient gated exposure, blocks or rank disables correction and records the reason without blocking ungated start-up qualification. This calibration correction is not reused by Force Display. Clear unloaded correction and V1 leakage changes invalidate the gain and replay the preserved V1 evidence; V2 trials keep their own correction.'))
        parts.append(_entry(
            'Off-time charge loss', 'V1 only: t_off leakage defaults to an assumed 150 pC/s per channel; set 0 to disable. It uses actual disconnected time and sensor capacitance where available, otherwise a labelled C_total approximation. It is an alternative to tau_off/fixed-lambda correction. Editing it clears drift and replays V1 trials. This parameter term stays active when the display Drift correction box is off. V2 hides these controls and uses only R_l for leakage. V2 measures capv2timing at each Start (firmware 1.12.0 or newer); capture-path timing is assumed equivalent with 50 ns added uncertainty, never substituted by the legacy first-clock delay. T_l/(R_l*C_pz) above 0.02 blocks force with a supported-lag explanation; timing and voltage extrapolation warn.'))
        parts.append(_entry(
            "Leakage and validation", "Evaluate leakage proposes a correction; Apply correction and "
            "Rollback replay the original recordings and re-estimate then freeze unloaded bias. "
            "Refit and validate afterwards. Window and limit changes invalidate the old fit too. "
            "A numeric force-error limit and independent held-out repeat are needed for validated "
            "status. Drift, load/removal disagreement and unstable VD keep a fit provisional. "
            "Deployed force errors do not subtract the fitted event intercept."))
        parts.append(_entry(
            'What the result means', 'd33_eff is an effective system sensitivity for the selected method, package, scan and mounting. V1 converts a capacitance proxy; V2 uses a charge-equivalent force inversion. Neither is a material d33 measurement or a claim of independently calibrated charge. Only validated gains are embedded for downstream use. Simulation verifies mechanics and stated force tolerances; physical timing, array swaps and noise still require hardware validation.'))
    if getattr(driver,'supports_force_calibration',False):
        parts.append(_entry('Gate and equivalent 1-channel loading rate',
            'Gate threshold is an integer 0–5 LSB per tab, default 0 (off), set separately for the outer sensors and the center sensor (position C), which may need a higher gate for noise. A transition is zeroed only when both samples are inside the frozen baseline band. Entry and exit transitions count in full. The quality line reports zeroed fractions. Equivalent 1-channel loading rate uses the package gain and measured run timing, per route and as its maximum. Assumes one channel produces the package full calibrated response. Actual package loading sensitivity depends on how the response is distributed across channels; this is not a package minimum. A route outside its band for 10 s warns without re-zeroing.'))
        parts.append(_entry('Connected arrays and obsolete files',
            'Confirm each printed array label at every connection. Labels allow 1–32 ASCII letters, digits, spaces, . _ - /, for example v12d 7/28/26. Settings and fit/force headers show them. Not connected disables that connector. Labels are locked while busy. Results and gains belong to a connector/label branch; swapping labels never deletes the old branch. Moving an array to the other connector needs new fits. Earlier formats are greyed as obsolete, left untouched and refused; repeat their measurements.'))
        parts.append(_entry('TestBoard_7953 tabs',
            'V1 Fit - Auto, V1 Fit - Manual, V2 Fit, Force Calibration, Force Display, Scope Test, Settings, Help. V2 Fit stays voltage-only. ADC124 keeps Automatic and Manual.'))
    parts.append("</body></html>")
    return "".join(parts)
