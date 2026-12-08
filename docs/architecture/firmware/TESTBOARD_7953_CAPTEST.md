# TestBoard_7953 capacitance-test firmware and wire protocol

Implemented 2026-10-23. Code: [`Arduino_Sketches/TestBoard_7953_CapTest/`](../../../Arduino_Sketches/TestBoard_7953_CapTest/) (firmware in `src/`, `include/`); the PC application moved to the shared [`CapTest/`](../../../CapTest/) tool (package `captest/`). User guide: [`../../guides/TESTBOARD_7953_CAPTEST_USER_GUIDE.md`](../../guides/TESTBOARD_7953_CAPTEST_USER_GUIDE.md). Board results: [`../../testing/results/testboard-7953/capacitance-test/`](../../testing/results/testboard-7953/capacitance-test/RESULTS.md). Checks that need extra equipment: [`../../guides/TESTBOARD_7953_CAPTEST_VERIFICATION_CHECKLIST.md`](../../guides/TESTBOARD_7953_CAPTEST_VERIFICATION_CHECKLIST.md).

## Purpose

Measure, per PZT sensor channel of TestBoard_7953, the total capacitance `C_total` at the channel node (PZT + trace + mux pin + the shared MXO node) and the ratio `C_D / C_total` (`C_D` = shared MXO node), from the charge-up curve after one sensor is connected to a parked MXO node and kept connected.

## Separation from production firmware

The capacitance-test firmware is a **separate PlatformIO project** (`env teensy41_captest`). It compiles four production files straight from `Arduino_Sketches/TestBoard_7953/` (`SpiController.cpp`, `Ads7953Adc.cpp`, `ApiProtocol.cpp`, `UsbSerialController.cpp`, plus the production headers via `-I`) and runs the unmodified production pre-script for the pinned USB core patch. Nothing under `Arduino_Sketches/TestBoard_7953/` is edited. Acceptance, verified on 2026-10-23: `git diff --stat -- Arduino_Sketches/TestBoard_7953` is empty and the production `firmware.hex` SHA-256 is `844d87fb8997dcb381e8d8a162bc6d39af667aa6cf641dfcba3b8135a0036dbc` before and after (also after `pio run -t clean` and a rebuild).

The Teensy runs one image at a time. Neither firmware writes EEPROM or flash storage (production settings live in the PC GUI profiles), so switching loses nothing. `scripts/flash_test.*` and `scripts/flash_production.*` only build and upload an image.

Start-up equals production: CS lines high, both SPI buses initialised, every ADC primed with two Vmid commands (this is production's `Ads7953Adc::begin()`; it leaves each mux parked on Vmid). No other mux command is sent until a command arrives.

## Measurement sequence (firmware, per burst)

All four steps run back to back with interrupts masked and no USB output. Frame = one 16-bit LPSPI transfer with GPIO chip select, using production `SpiController::startLpspi16 / lpspiComplete / finishLpspi16`.

1. **Park.** Command channel 15 (Vmid) for at least 4 frames and `park_us` microseconds. The last 16 results (tag 15) are returned as the pre-burst Vmid words.
2. **Connect once, then hold.** Frame `k` (index 0) commands channel `X`; every following frame up to frame `N-1` commands `X` again. The mux switches on the 2nd falling SCLK edge of frame `k+1` (index 1). Frame index `j >= 2` returns the sample taken at the CS fall of frame `j` (sample `i = j - 2`). Indices 0 and 1 return the last two park results (tag 15) taken before the connection. `N + 2` frames are recorded.
3. **Release.** The last two recorded frames already command channel 15 (their mux effect lands after the last sample); one more Vmid frame follows, so at least 3 release frames are sent. The sensor is then left floating and discharges only by leakage; the PC enforces the discharge wait.
4. Statistics (min/sum/max frame period in cycle counts, tag errors, flags) are computed after interrupts are re-enabled. The burst is then sent.

Frame timestamps are `ARM_DWT_CYCCNT` read right after CS falls and the command word is queued (a constant few tens of ns after the physical CS edge, identical for every frame). CS-high time is enforced as `gap_ns`: the production code already waits 40 ns after CS rises, the burst loop waits `gap_ns - 40 ns` more. At 20 MHz the board measured **1373.3 ns per frame** (824 cycles at 600 MHz, max 1396.7 ns, i.e. 14 cycles of jitter on the first frame only). The software overhead (about 270 ns) lies on top of 16 clocks (800 ns) + `gap_ns` (200 ns).

### Command validation

`#NOT_OK` is returned (and no packet is sent) for: channel 15, channels not routed for that ADC (ADC1/ADC3 route 0..9, ADC2/ADC4 route 0..14), ADC outside 1..4, `N` outside 8..2048, `gap_ns > 100000`, `park_us > 10000`, `first_clock_delay_ns > 1000`, SPI clock above 20 MHz, a nominal frame period `16/f + gap_ns` below 1000 ns, an acquisition estimate (`first_clock_delay + 13 clocks + 325 ns`) longer than the period, or an estimated interrupts-off time above 20 ms. Only one ADC is ever clocked at a time; all other chip selects stay high. A burst cannot be interrupted once started (it lasts a few ms), so `capabort` only re-parks every converter on Vmid.

## Commands

ASCII, terminated by `*`, answered by `#OK ...` / `#NOT_OK ...` as in production. Lines starting with `# ` are comments carrying data.

| Command | Reply |
| --- | --- |
| `capstatus*` | comment line `# capstatus firmware=TestBoard_7953_CapTest version=1.11.0 protocol=1 git=<hash> build=<date_time> boot_id=0x<hex> uptime_ms=<n> cpu_hz=<n> spi_clock_hz=<n> max_samples=2048 min_period_ns=1000 v2_layout=1` (`v2_layout` since 1.11.0), then `#OK`. `status*` is an alias. |
| `capvmid <adc> [n]*` | `# capvmid adc=<a> n=<n> mean_code=<x> min=<c> max=<c> tag_errors=<e>` then `#OK` (average of `n` (default 16, max 64) channel-15 readings). |
| `capburst <adc> <channel> <samples\|auto> <park_us> <gap_ns> [<first_clock_delay_ns> [<hold_mode>]]*` | `#OK capburst ...` followed immediately by one binary packet. `hold_mode` 1 (firmware 1.1.0, default 0) sends the ADS7953 "continue" command (`0x0000`, SLAS605C Table 7) on every sample frame after the connecting one, so the channel is not re-commanded; see "Same channel re-commanded every frame" below. An incomplete burst (transfer timeout) is acknowledged `#NOT_OK` but still sends its packet with `FLAG_INCOMPLETE`. `auto` covers 6 tau of a guessed 100 pF behind the ADC's bias resistor, capped at 1024 samples. `first_clock_delay_ns` (default 25) is only reported back for the analysis; the firmware does not apply it. |
| `capalt <adc> <channel> <frames> <park_us> <gap_ns> <sensor_run> <vmid_run> [<first_clock_delay_ns> [<gap_long_ns>]]*` | Firmware 1.2.0; `gap_long_ns` 1.3.0. Same park, limits and binary packet as `capburst`, with `FLAG_ALTERNATE` set. After the park the commands repeat `sensor_run` (1-8) commands of the channel, then `vmid_run` (1-8) commands of Vmid (input 15), like production with Vmid between channels (`channelrepeat` 1-3, then 2 Vmid frames). `frames` (8-2048) counts command frames; the last two always release to Vmid. Returned word `j >= 2` is the input commanded in frame `j - 2`, and its tag says which. Tag errors count tags that differ from that pattern. `gap_long_ns` (0 = off, otherwise at least `gap_ns`) is the CS-high gap of the frames during which the sensor is connected (command phases 1..`sensor_run`) in every second cycle, so one burst holds two connected times; the interrupt-masked limit is checked as if every frame used it. The CapTest application uses `capalt` with 1 sensor frame, 1 Vmid frame and an automatic long gap as its default TestBoard_7953 method (`captest/capfit.py` `analyze_alternate`; report step 5). |
| `capoff <adc> <channel> <prep_frames> <wait_us> <probe_frames> <park_us> <gap_ns> <sensor_run> <vmid_run> [<first_clock_delay_ns>]*` | Firmware 1.5.0. Off-state (`tau_off`) characterization of one channel; see "Off-state measurement (`capoff`)" below. `#NOT_OK` for an argument outside the limits listed there. |
| `capscope <adc> <mode> <channel> <commands> <park_us> <gap_ns> <settle_us> <tail_frames> [<first_clock_delay_ns> [<warmup_frames>]]*` | Firmware 1.8.0; settling run 1.9.0; warmup and lags up to 1 ms 1.10.0. Scope test of one input (Scope Test tab): a burst in one of three patterns, the same pattern for the settling time, then the settled baseline group. See "Scope test (`capscope`)" below. |
| `capv2 <adc> <channel> <park_frames> <pattern_frames> <lag_m_ns> <lag_l_ns> [<first_clock_delay_ns>]*`, `capv2caps*`, `capv2timing <adc> [<frames>]*` | Firmware 1.11.0 (`capv2timing`, CCR and batch duration: 1.12.0). One sensor alternating with Vmid with independent connected (`lag_m`) and disconnected (`lag_l`, formerly `lag_e`) waits, every frame recorded; reply in CRC-checked `CV` chunks. See "v2 test (`capv2`)" below. |
| `capabort*` | parks all four ADCs on Vmid; `#OK`. `stop*` is an alias. |
| `spiclock <hz>*` | 100 kHz .. 20 MHz (stricter than production's 30 MHz), both buses. |
| `mcu*`, `help*` | as in production. |

Identification: the capacitance-test firmware answers `capstatus*` with `firmware=TestBoard_7953_CapTest`. The production firmware is unmodified; it answers `capstatus*` with `#NOT_OK` and still answers `status*` with `# Current mode: PZT ...`. The PC application reports "production firmware is running" in that case.

`boot_id` is a hash of the SNVS RTC counter, the chip id and the cycle counter at the first host command; `uptime_ms` is also reported. A changed boot id (or a smaller uptime) tells the PC the board was reset or power-cycled, so every sensor is "fresh" again.

## Off-state measurement (`capoff`, firmware 1.5.0)

`capoff` measures how fast a *disconnected* sensor loses its voltage. It does one capalt-style preparation, a disconnected wait, and one probe, and returns **one standard burst packet** (protocol version 1, `FLAG_ALTERNATE | FLAG_OFFSTATE` = bit 6) holding both phases back to back.

```text
capoff <adc> <ch> <prep_frames> <wait_us> <probe_frames> <park_us> <gap_ns> <sensor_run> <vmid_run> [<fcd_ns> [<prep_hold_us>]]*
```

1. **Park** on Vmid (`park_us`, at least 4 frames), then the **preparation phase**: `prep_frames` command frames of `sensor_run` x channel then `vmid_run` x Vmid, repeated, like `capalt` (no long gap). The last two commands release to Vmid. This charges the sensor to the near-VD fixed cycle of the capalt map. Interrupts are masked for this phase only.
2. **Wait** `wait_us` microseconds (0..60 000 000). The SPI session is ended; nothing is commanded, read or recharged. Interrupts are **enabled** and the wait polls the USB input: any received byte (the host's `capabort`) ends it early, parks the converters and answers `#NOT_OK` with no packet. The wait is never a long masked burst.
3. **Probe phase**: a new SPI session, `kProbeParkFrames` (4) unrecorded Vmid frames, then `probe_frames` capalt-style command frames with the same gap and first-clock delay, then release. The first probe cycle reads the sensor `Tc` after reconnecting it; later probe cycles have only the Vmid run as off time and check the electrical read map in place.

Firmware **1.6.0** adds `prep_hold_us` (default 0, maximum 10 000 000). After the initial park and
before the recorded preparation, it repeats sensor/Vmid preparation cycles for at least that duration.
Short batches (nominally up to about 5 ms; bounded further by prep_frames) mask interrupts separately;
interrupts are enabled and `yield()`/cancellation are serviced between batches. Only the final ordinary
preparation and probe are returned in the packet. An abort during warm-up follows the existing cancelled
reply/no-packet path. Frame limits and the normal per-phase 20 ms limits still apply. Firmware 1.5.x
supports the original command only; the host version-gates nonzero extra preparation.

Validation (`#NOT_OK`, no packet): `sensor_run`, `vmid_run` in 1..8; `prep_frames >= 2*(sensor_run+vmid_run)` and `probe_frames >= sensor_run+vmid_run`, both whole multiples of the cycle length; `prep_frames + probe_frames + 4 <= 2050`; `wait_us <= 60 000 000`; the per-phase interrupt-masked time (`park_us + (prep_frames+12)*period` and `(probe_frames+4+12)*period`) at most 20 ms; channel, `gap_ns`, `park_us`, `fcd_ns` and the frame period/acquisition limits as for `capburst`.

Reply, before the acknowledgement:

```text
# capoff prep=<n> probe=<m> sensor_run=<S> vmid_run=<V> wait_us=<req> gap_hi=<u32> gap_lo=<u32> probe_park=4 prep_hold_us=<req> prep_hold_hi=<u32> prep_hold_lo=<u32> [cancelled=1]
#OK capoff ...
<one binary burst packet>
```

`gap_hi:gap_lo` is the **64-bit** cycle count from the last preparation frame's time stamp to the first probe frame's time stamp: the firmware accumulates the free-running 32-bit cycle counter in the wait loop, so a wait of any length (the counter wraps every 7.16 s at 600 MHz) is counted exactly. The packet header's `n_samples` is `prep_frames`, `n_frames` is `prep_frames + probe_frames + 4`, the park fields describe the first park, and the period statistics cover each phase separately (the wait is not a frame period). Frame `j` of the preparation phase and frame `j - (prep_frames+2)` of the probe phase follow the usual rule: frames 0 and 1 return Vmid, frame `j >= 2` returns the sample of command `j - 2`.

The PC derives the actual off time as `Toff = t_connect(probe) - t_release(prep)` with the capalt conventions of `capfit.analyze_alternate` (the sensor commanded in frame `j` is connected in frame `j+1`, released in frame `j+S+1`): `Toff_cycles = gap_cycles + (stamp[P+1] - stamp[P]) - (stamp[P-1] - stamp[release])` with `P = prep_frames + 2`. `captest/offstate.py` does this and checks that `gap_cycles` agrees with the 32-bit stamps (`TIMING_INCONSISTENT` otherwise).

While the wait runs the other channels are **parked** (nothing scans). A result from this command therefore has `scope = "parked"`; a production-representative background scan during the wait is a different scope and is not claimed.

The optional 1.6.0 `prep_hold_hi:prep_hold_lo` value is the measured 64-bit cycle count of the
additional charging interval. It is stored as `OffCondition.prep_hold_s` and must not be added to
Toff. The host reply deadline includes both requested preparation and disconnected wait. Warm-up is
not an extended idle delay: it actively repeats charging cycles. Confirm final preparation medians
and longer-term state reproducibility on hardware. The host stores the last nine preparation readings,
uses their median for the released-state estimate and a median for VMID, and rejects an unsettled
preparation. Repeat aggregation is performed on the host, with `aggregation=median_per_wait` in fit metadata.

Firmware **1.5.1** fixes an error in the original wait initialization: accumulating from one DWT read
and assigning the new origin from a second read lost three CPU cycles on the first hardware runs.
The increment and origin now share one counter reading. The packet/command format is unchanged.
For 1.5.0 compatibility, the host recognizes exactly a -3-cycle difference modulo 2^32, adds those
cycles from the frame timestamps, and stores `GAP_COUNTER_ADJUSTED`, `gap_adjustment_cycles = 3`
and `timing_source = firmware_gap64_timestamp_adjusted`. The raw packet and info line remain unchanged;
other disagreements still set `TIMING_INCONSISTENT`.

Verification status: simulator tests cover the command, limits, cancel, counter wrap and the observed
legacy timing discrepancy, longer-preparation command/limits and host aggregation. Firmware 1.6.0 **builds**
(`pio run`, Teensy 4.1), but has not been flashed in this change. Hardware acceptance must check cancellation
during warm-up, achieved preparation time (including a >7.16 s wrap), gap/timestamp agreement, minimum Toff,
release/connection timing, cancellation and parked-versus-production-scanning equivalence (Force Calibration
plan section 6.4). Initial 1.5.0 hardware runs acquired data but rejected all conditions for the gap error.

## Scope test (`capscope`, firmware 1.10.0)

`capscope` drives the Scope Test tab of the CapTest application. It runs one input under a chosen switching pattern, so the MUX output can be compared on a scope with the ADC samples. It then measures `V_inf`, the settled baseline: the same pattern keeps running for a chosen time, and a group of samples is recorded.

```text
capscope <adc> <mode> <channel> <commands> <park_us> <gap_ns> <settle_us> <tail_frames> [<fcd_ns> [<warmup_frames>]]*
```

| Mode | Command pattern (index k from 0) | Channel token |
| --- | --- | --- |
| 0 | Vmid (input 15) every frame | must be 15 |
| 1 | the channel every frame | a routed channel |
| 2 | channel for even k, Vmid for odd k | a routed channel |

**Sequence.** After the park, the pattern runs without a break from index 0:

1. The firmware parks on Vmid, running frames at the burst's own timing, for `park_us` and for at least `warmup_frames` frames (1.10.0; 4-2000, default 4 when the token is absent). This is the ADC sampling warmup before the channel is selected. The last 16 park results go into the packet's Vmid words, and the packet's `park_frames` is the number run.
2. The burst: `commands` + 2 frames are recorded. The two extra frames, which return the last two results, continue the pattern instead of releasing to Vmid. The park and the burst run with interrupts masked.
3. The settling run: the pattern runs on, unrecorded, in batches of 5 ms (nominal frame period) with interrupts masked. Each batch is an even number of frames, so the pattern phase is kept. Between batches interrupts run for a short pause, and a received byte ends the run, as `capoff` does. The batches stop once the time left before `settle_us` fits in one batch. The 64-bit cycle count runs from the last burst frame.
4. The pre-roll and the tail run in one block with interrupts masked and no pause between them. The pre-roll is one more batch of the pattern, unrecorded. The tail is `tail_frames` frames continuing the pattern, recorded: the baseline group. The group therefore always follows at least 5 ms of uninterrupted pattern, many node time constants, so the pauses between batches do not reach it. The board then re-parks on Vmid.

The settling time from the last burst frame to the first group frame is between `settle_us` and `settle_us` plus one batch, and at least one batch (the pre-roll) even when `settle_us` is 0.

A recorded word is the input of the pattern command two frames earlier, as in every burst. The application takes the median of the tail words of the measured input as `V_inf`, and their standard deviation as the noise level. In mode 2 the tail alternates channel and Vmid words, so `tail_frames` is twice the number of channel samples.

1.8.0 held the input with no frames instead of running the pattern, and read only the first sample after the hold. The application needs firmware 1.10.0 to run this test. Earlier host files without array labels are obsolete; current host Scope Test JSON uses version 2 for 7953 and preserves the raw packet.

**Long-lag mode (1.10.0).** With `gap_ns` above 100 000 (100 us) the frames run with interrupts masked only during each SPI transfer. The lag wait follows with interrupts enabled. It is measured from the end of the transfer, as in every frame, so an interrupt changes the timing only if it runs past the end of the lag; the burst's period min/max shows it. The 20 ms masked-time checks do not apply in this mode, so a 1 ms lag is possible. Up to 100 us `capscope` behaves exactly as in 1.9.0. Other commands keep their 100 us limit.

**Limits.** Any request outside these is answered `#NOT_OK`:

- `mode` 0-2, `tail_frames` at least 1, `commands` at least 8, and `commands + 2 + tail_frames` at most 2050.
- `settle_us` at most 60 000 000, `park_us` at most 10 000, `gap_ns` at most 1 000 000 (1.10.0; 100 000 before), `warmup_frames` 4-2000, and the first-clock delay at most 1000.
- The same frame-period and acquisition checks as `capburst`.
- With `gap_ns` up to 100 000: the park (the longer of `park_us` and `warmup_frames` periods) plus `(commands + 12)` frame periods at most 20 ms, and `(tail_frames + 12)` frame periods plus the 5 ms pre-roll at most 20 ms. In long-lag mode these two checks are skipped.

**Reply.** One info line comes before the acknowledgement:

```text
# capscope mode=<m> commands=<n> tail=<t> settle_us=<req> settle_hi=<u32> settle_lo=<u32> settle_frames=<f> tail_first=<k> preroll_frames=<p> preroll_cycles=<c> pause_max_cycles=<c> warmup=<w> park_frames=<n> long_lag=<0|1> [cancelled=1]
#OK capscope ...
```

After it comes one standard burst packet:

- `n_samples` is `commands` and `n_frames` is `commands + 2 + tail_frames`. The burst frames come first, then the tail frames.
- The channel field is 15 in mode 0.
- Flags: bit 7 `FLAG_SCOPE` is set, plus `FLAG_ALTERNATE` in mode 2.
- `settle_hi:settle_lo` is the cycle count from the last burst frame to the first tail frame. The 32-bit timestamps wrap during a run longer than 7.16 s, so this count is the one to use.
- `settle_frames` counts the unrecorded frames of the settling run, pre-roll included. `tail_first` is the pattern index of the first tail command.
- `preroll_frames` and `preroll_cycles` give the uninterrupted pre-roll right before the group, as a frame count and as the cycle count from its start to the first group frame.
- `pause_max_cycles` is the longest pause between settling batches, including the pause before the pre-roll.
- `warmup`, `park_frames` and `long_lag` (1.10.0): the requested minimum park frames, the park frames run, and whether long-lag mode was used.
- The frame-period statistics cover the burst and the tail, not the settling run.
- Tag errors count recorded words whose tag differs from the pattern.

A cancelled settling run answers `#NOT_OK` with `cancelled=1` and no packet. The converters are parked.

**Verification status.**

- 1.8.0 was flashed on 2026-11-16 and run on ADC2:5 at 20 MHz with a 0.2 us lag. All three modes returned 0 tag errors. The period was 1380 ns. The 1 s hold read 1.2488 V.
- 1.9.0 was flashed and run on 2026-11-17 on all four ADCs; the longest pause between settling batches was 2.23 us.
- 1.10.0 builds (`pio run`, Teensy 4.1) but has not been flashed. Long-lag mode and the warmup are simulator-tested only. The simulator (`captest/sim.py`) speaks the 1.10.0 command and, set to 1.9.0, the older one.

**SPI clock.** The Teensy SPI library sets the LPSPI clock to 240 MHz and uses only the SCK divider, capped at 257, so the clock that runs is 240 MHz / d with d = ceil(240 MHz / requested): never below 933.85 kHz, and other values round down (7 MHz runs at 6.857 MHz). `spi_clock_hz` in the packet and in `capstatus` is the value that was set, not the real clock. The application computes the real clock (`protocol.actual_spi_hz`) and, in the Scope Test, sends ceil(240 MHz / d), so the firmware's nominal period uses it. The 2026-11-17 runs requested at 100 and 500 kHz ran at 933.85 kHz (18.22 us frames).

## v2 test (`capv2`, firmware 1.11.0; timing additions 1.12.0)

`capv2` drives the **V2 Fit** tab of the CapTest application (plan: [`plan-captest-testboard7953-v2.md`](../../plans/features/plan-captest-testboard7953-v2.md)). It runs one sensor alternating with Vmid, with **two independent added waits**, and records every frame from a pre-switch Vmid group through the settled tail. The legacy `CB` burst packet, its flags and the other commands are unchanged.

**Voltage model (application side).** Since 2026-11-24 the application's v2 model has a
voltage-dependent drain capacitance, `C_d(V) = C_d0 (1 + k (V_ref - V_t))`, evaluated at the sensor
voltage before each reconnection (`pzt_force_engine.boards.testboard_7953.v2.forward`, revision
`testboard7953-v2-redistribution-rc-2`; `k = 0` is revision 1). The firmware is unchanged by this;
see `CapTest/README.md` for the evidence and the shared-C_d test per ADC.

**Naming (2026-11-24).** The disconnected interval is `T_l` (leakage), its added wait `Lag_l` / `lag_l_ns` and its CS period `T_CS,l`; they were called `T_e`, `Lag_e`, `T_CS,e` before. `R_l` is unchanged. The command is positional, so 1.11.0 and 1.12.0 accept the same command; 1.11.0 prints `lag_e_ns=` in its info line, 1.12.0 `lag_l_ns=`, and the current application requires the `lag_l_ns` reply. Files with old names or earlier model/timing revisions are obsolete and refused. Repeat the measurement with firmware 1.12.0.

```text
capv2 <adc> <channel> <park_frames> <pattern_frames> <lag_m_ns> <lag_l_ns> [<first_clock_delay_ns>]*
capv2caps*
```

**Sequence.**

1. The pre-switch Vmid group: `park_frames` (16-1024) Vmid frames at base timing, all recorded.
2. The pattern: `pattern_frames` (even, at least 8) frames. Pattern frame `f` commands the sensor for even `f` and Vmid for odd `f`. Frame `f` returns the input commanded in frame `f - 2`, so pattern frames 0 and 1 return Vmid results (their timestamps are kept), sensor samples are frames 2, 4, ..., and exactly one Vmid sample lies between two sensor samples.
3. Release to Vmid at base timing (4 frames), then every converter stays parked.

**Lags.** The MUX selects a new channel on the second falling SCLK edge of the frame after the command (SLAS605C sections 8.1 and 8.4.1). The CS-high wait after a frame is therefore chosen from the command of the *previous* frame: after a frame whose previous command selected the sensor (odd `f`) the wait is `guard + lag_m` (sensor connected), otherwise `guard + lag_l` (MUX on Vmid, sensor disconnected). `guard` is the mandatory CS-high wait beyond 16 clocks that satisfies the 1 us period and the 325 ns acquisition with the firmware's integer arithmetic (`v2MandatoryGuardNs`: 200 ns at 20 MHz, 50 ns at 10 MHz, 0 at 5 MHz with a 25 ns first-clock delay). Both lags are added waits, 0 to 1 s each, and never coupled. A legacy total gap translates to `lag = max(0, gap_ns - guard)` (`v2_protocol.legacy_gap_to_lag_ns`).

**MUX timing used by the v2 model.** The MUX is open from every CS fall until the second falling SCLK edge of that frame, then closes on the commanded input (scope 2026-11-18, confirmed by the user 2026-11-23; this also happens when the same channel is re-commanded). The sensor is therefore disconnected from the CS fall that samples it (A) until the second falling edge of the next frame (B + delta_mux), and connected from there until the next sample (C): `T_l = T_CS,l + delta_mux`, `T_m = T_CS,m - delta_mux`, with `delta_mux = CS-to-first-rising + T_SCLK + SCLK high time`. The 2026-11-18 scope runs put the reclose at about 2 SCLK + 0.2 us after the CS fall, somewhat later than this nominal edge.

**Switch-delay estimate (1.12.0, no wiring change).** The CS-to-first-rising delay is configuration specific, not a universal 25 ns. CS is a GPIO store; then the command goes to the LPSPI transmit FIFO, the LPSPI starts the frame and waits its PCS-to-SCK delay `(PCSSCK + 1) / f_lpspi` before the first edge. Teensy's `SPI.beginTransaction` programs `SCKDIV = d - 2` and `PCSSCK = DBT = SCKDIV / 2`, so the PCS-to-SCK delay is about half an SCLK period: 25 ns at 20 MHz, 50 ns at 10 MHz, 100 ns at 5 MHz.

`capv2timing <adc> [<frames 1-64>]` characterises the software part on that ADC's LPSPI at the current SPI setting, with interrupts masked. It measures the cost of one cycle-counter read (two back-to-back reads) and of one FIFO-status poll; then, per frame, the counter before and after the CS store (`cs_to_tdr_*`) and from there until the transmit FIFO is empty (`launch_*`, the frame start); and, for reference, the real `startLpspi16` path up to the frame timestamp (`start_*`). Reply: `# capv2timing layout=1 adc= cpu_hz= spi_clock_hz= lpspi_src_hz= ccr=0x frames= counter_overhead_cycles= poll_cycles= cs_to_tdr_min/med/max= launch_min/med/max= start_min/med/max=`.

The application (`pzt_force_engine.boards.testboard_7953.v2.switch_delay`) computes `t_CS_to_first_rising = (cs_to_tdr_med - overhead) + (launch_med - overhead - poll/2) + (PCSSCK + 1) / f_lpspi` and `delta_mux = t_CS_to_first_rising + (1 + high fraction) * (SCKDIV + 2) / f_lpspi`, with the CCR read back. Its reported uncertainty covers the poll granularity, the spread over the frames and, for an odd divider, the duty cycle. It does **not** cover the GPIO store-to-pin latency, the LPSPI's FIFO-to-PCS-start latency or the ADS7953's own switching time after the second falling edge: these are listed as unverified, and the physical connection time stays an estimate. Without `capv2timing` (firmware 1.11.0) the PCS-to-SCK delay comes from the divider formula and the software launch is assumed (20 +- 40 ns). The `first_clock_delay_ns` argument still feeds the firmware's guard check only.

**Batch duration (1.12.0).** The firmware also reads the cycle counter just before every pattern frame's CS store and sums the differences in 64 bits from pattern frame 0 to the first release frame (`pattern_cycles_hi/lo`; `pattern_intervals` = pattern frames), and reports the first release frame's timestamp (`release_ts`). The application rebuilds the same span from the recorded periods (`l` after even and `m` after odd pattern frames, the last one ending at `release_ts`) and flags `BATCH_TIMING_MISMATCH` beyond 32 cycles or for a wrong interval count; such a record is not fitted. Park, release and transfer time are outside both. Agreement checks the recorded periods, their count and their phase bookkeeping, **not** `delta_mux`: `T_m + T_l = T_CS,m + T_CS,l`, so the switch delay cancels.

**Interrupts and cancellation.** A wait above 100 us (`guard + lag`) runs with interrupts enabled and ends early when a byte arrives (`capabort`); the record is then discarded (`cancelled=1`, `#NOT_OK`, no chunks). The sensor command of the last frame is already queued at that point (one-frame pipeline), so the first release frame connects the sensor for one base frame before the MUX parks on Vmid; no further measurement frame is run. Shorter waits run in interrupt-masked blocks of about 5 ms. A block ends only in a disconnected (Vmid) wait, so the few-microsecond interrupt pause between blocks lengthens a measured `T_CS,l`, never `T_m`; the longest pause is reported.

**Recording and transfer.** All words and timestamps are kept in RAM (32768 frames in OCRAM, 192 KiB) and sent only after the run, so USB transfer never inserts unrecorded time. Every period is measured from the frame timestamps. Each period stays below 2^31 cycles (lag at most 1 s), so the 32-bit timestamps unwrap exactly over runs of any length (limit 600 s nominal).

**Limits** (`#NOT_OK` otherwise): routed channel (not 15), park 16-1024, pattern even and at least 8, park + pattern at most 32768, each lag at most 1 000 000 000 ns, first-clock delay at most 1000 ns, SPI at most 20 MHz, nominal run at most 600 s.

**Reply.** `# capv2 layout=1 run=0x<id> adc= channel= park= pattern= lag_m_ns= lag_l_ns= guard_ns= fcd_ns= spi_clock_hz= frames= chunks= frames_per_chunk= max_pause_cycles= long_waits= ccr=0x lpspi_src_hz= pattern_cycles_hi= pattern_cycles_lo= pattern_intervals= release_ts= [cancelled=1]` (the fields from `ccr` on: 1.12.0), the acknowledgement, then the record in `CV` chunks. A transfer failure is acknowledged `#NOT_OK` but still sends the frames recorded so far with the INCOMPLETE flag. `capv2caps` answers `# capv2caps layout=1 max_frames=32768 frames_per_chunk=336 min_park=16 max_park=1024 max_lag_ns=1000000000 long_wait_ns=100000 block_us=5000 max_run_s=600 lags=independent switch_edge=second_falling spi_mode=0 timing=1 batch=1` (`timing=1 batch=1`: 1.12.0); `capstatus` carries `v2_layout=1`. The application requires this capability and never substitutes a common gap for two requested lags.

### CV record (layout 1, little-endian)

Every chunk: 16-byte header (magic `CV`, layout u8 = 1, kind u8 (1 run header, 2 frames), total bytes u16 including the CRC, sequence u16 (0 for the run header, then 1, 2, ...), run id u32, and a u32 that is the frame count in the run header and the index of the first frame in a frame chunk), the payload, then CRC-16/CCITT-FALSE over everything before it. A frame chunk holds up to 336 frames: their u16 words, then their u32 timestamps (2034 bytes at most, one USB frame).

Run header payload (80 bytes): adc u8, channel u8, flags u16 (bit0 period < 1 us, bit1 acquisition short, bit2 incomplete, bit3 tag errors, bit4 long (interrupt-enabled) waits, bit5 block pauses), cpu_hz u32, spi_clock_hz u32 (value set), first_clock_delay_ns u32, guard_ns u32, lag_m_ns u32, lag_l_ns u32, boot_id u32, park_frames u16, frames_per_chunk u16, pattern_frames u32, frames recorded u32, frame chunks u16, timeout errors u16, tag errors u32, min/max cycles of the periods after disconnected frames (u32, u32), min/max cycles after connected frames (u32, u32), longest block pause in cycles u32, block_us u32, interrupt-enabled waits u32.

The host (`captest/v2_protocol.py`) checks every CRC, the run id, sequence and first-frame continuity and the frame count. The analysis additionally breaks the prediction chain at a tag error, a clipped code, an invalid period or a period far above its class median (unrecorded time), so a spliced or partial record is never fitted across its gap.

**Verification status.** The user flashed 1.11.0 (2026-11-23) and then 1.12.0, which builds from a clean tree (`pio run -e teensy41_captest`, Teensy 4.1, no warnings); the board runs 1.12.0 (confirmed by the user 2026-12-04). `capv2timing`, the CCR report and the batch duration are simulator-tested only (`captest/simv2.py`). The simulator reproduces the bookkeeping, not the board, so these tests are no evidence about the real MUX switching instant. The hardware timing of `Lag_m` and `Lag_l` (which MUX state spans each wait) still needs a scope check.

## Continuous capture (capture protocol 1, firmware 1.4.0)

Added for the Force Calibration tab. Older firmware answers `capcaps` with `#NOT_OK`; the burst
commands above are unchanged and keep working. While a capture runs the firmware accepts only
`capstat`, `capstop`, `capabort`/`stop`, `capcaps` and `capstatus`/`status`; everything else is
`#NOT_OK` (a burst would mask interrupts and disturb the schedule).

| Command | Reply |
| --- | --- |
| `capcaps*` | `# capcaps capture=1 chunk=1 max_routes=64 sweeps_per_chunk=8 ring_sweeps=128 max_chunk_bytes=2048 route_filter=1`, then `#OK`. `route_filter` is new in 1.7.0. |
| `capcfg begin <gap_ns> <first_clock_delay_ns> <lag_us> <vmid_frames>*` | Starts a configuration. `vmid_frames` must be 1 (one Vmid reset per route). `lag_us` (0-1000000) is idle time added after every sweep. |
| `capcfg route <adc> <channel>*` | Adds one route (at most 64). Routes of one ADC must be contiguous (one block per ADC); no duplicates; input 15 and unrouted inputs are refused. |
| `capcfg emit <index>*` | Optional 1.7.0 telemetry filter, after the route commands and before commit. Indices are zero-based positions in the full scan, unique and strictly increasing. At least one emit selects that subset; no emits keeps the legacy full stream. Every configured route is still sampled and parked with the same frame sequence. |
| `capcfg commit*` | Validates the whole configuration against the same limits as the burst commands (frame period >= 1.0 us, acquisition >= 325 ns, interrupt-masked block <= 5 ms). Reply `# capcfg routes=<full_scan_n> record_routes=<wire_n> blocks=<n> frames_per_sweep=<n> sweep_ns=<n>`, then `#OK`. All timing counts refer to the full physical scan. |
| `capstart [<max_sweeps>]*` | `#OK`, then chunks until `capstop`, `max_sweeps` (0 = unlimited) or an error. The last chunk has `FLAG_FINAL`. |
| `capstop*` | Sends the remaining chunks and the final chunk (`FLAG_FINAL`, `FLAG_STOPPED`), parks every converter, then `#OK`. Also acknowledged when nothing runs. |
| `capstat*` | `# capstat state=<idle\|running\|draining> session=0x<hex> sweeps=<n> chunks=<n> dropped=<n>`, then `#OK`. |

A sweep visits every configured route once, ADC block by ADC block, in the production-like manual
sequence. Per block of `n` routes the frames are: sensor command, Vmid command (route 0), sensor
command, Vmid command (route 1), ..., then two flush Vmid commands (`2n + 2` frames), so the
converter is parked on Vmid when its block ends. Response `j` is the conversion of command `j - 2`.
For the route commanded in frame `k = 2r`: the MUX connects it at the second falling SCLK edge of
frame `k + 1` (delta after that CS fall; the MUX is open from every CS fall until that edge) and
releases it at the CS fall of frame `k + 2`, which samples it (the sample is returned in that frame);
the Vmid reset reading is returned in frame `k + 3`. Interrupts are masked for one ADC block only (tens of
microseconds), never across a hold.

Chunk (little-endian, at most 2048 bytes: one USB frame of the patched core, written with the
non-blocking `tryWriteBinaryBlock`):

| Offset | Field |
| --- | --- |
| 0 | magic `CK`, version (1), header bytes (36) |
| 4 | session id u32 (new per `capstart`), boot id u32, chunk sequence u32 (from 0) |
| 16 | first sweep number u32, sweeps u16, routes u16, flags u16, reserved u16 |
| 28 | dropped sweeps (cumulative) u32, cpu_hz u32 |
| 36 | records, `sweeps x routes x 12` bytes: `ts_conn u32` (frame k+1), `ts_rel u32` (frame k+2), `sensor u16` (tag = channel), `vmid u16` (tag = 15) |
| end | CRC-16/CCITT-FALSE u16 over header and records |

Flags: 0 overrun (sweeps dropped before this chunk), 1 final, 2 tag errors seen, 3 reserved,
4 stopped by `capstop`, 5 transfer error. Time stamps are 32-bit DWT cycle counters (they wrap
every 7 s at 600 MHz); the host extends them. The connected time of a visit is
`Tc = ts_rel - ts_conn - delta` and the off time before it `Toff = ts_conn + delta - previous ts_rel`,
with `delta = first_clock_delay + 1.5 / actual SPI clock` (`protocol.mux_select_delay_s`); the sampling
instant is `ts_rel`. capalt (`analyze_alternate`) and capoff use the same convention, so the fitted v1
models apply to capture data. In capalt the MUX also opens for delta at the CS falls inside a sensor
run; R_bias keeps charging the drain meanwhile and it shares again at reclose, so to first order that
time still counts as connected. Since 2026-11-24 (before: CS fall to CS fall, delta longer); v1
calibrations made before that are not interchangeable with newer captures and must be redone.

Nothing is hidden: a full ring drops the new sweep, the sweep number still advances and the next
chunk reports the dropped total, so the host sees a gap. If no chunk is accepted for 10 s the
capture ends and the converters are parked. The host (`captest/capture.py`) turns a lost or corrupt
chunk, dropped sweeps, a changed session or boot id, a wrong tag, a Vmid reset more than 5 mV from
the ADC's Vmid reference, a backwards time stamp, a link error or a missing final chunk into
*problems*; a capture with problems is invalid for calibration. Every chunk is appended to a
`.cap` recording file as received (replayable through the same decoder); cancel, error and
disconnect always close the recording and park the converters.

### Filtered capture telemetry (firmware 1.7.0)

Force Calibration negotiates `route_filter=1`, configures all 50 scan routes, and adds emit indices
for the selected package's five channels. The CK header's route count and payload describe only
those emitted routes, in scan order. Session/sweep/sequence counters, CRC, and measured connection/
release timestamps are unchanged. Wrong tags anywhere in a full scan are retained per ring sweep
and reported on its chunk, including when that route is not emitted. Reset-voltage statistics are
available only for emitted routes. No stream-integrity guard is relaxed.

An ordinary one-sweep packet falls from 638 to 98 bytes; the ADC sequence and requested lag stay
the same. Actual visit timing is still measured, not assumed identical across firmware builds.
The `.cap` header stores both `routes` (full scan) and optional `record_routes` (wire subset).
Replay maps columns using the wire subset. The physical scan signature excludes telemetry filtering.
Old recordings without this field and old firmware without the capability keep the full-stream path;
old hosts send no emits and receive the unchanged full stream from 1.7.0. The burst/off-state protocols
and electrical coefficients are unchanged.

Hardware acceptance is pending: flash 1.7.0, load the electrical inputs, remeasure drift on A2_PZT3
and capture at 1000 us then 500 us for at least 60 s with a workflow press/release. Verify no gaps,
CRC or overruns, compare measured Tc/Toff/rates, and replay the file. The 11 November 1.6.0 recording
lost 87 chunks/97 sweeps after a valid drift prefix, without a recorded overrun or CRC error; the
recording alone does not identify the layer that lost the bytes. Filtering reduces transport and
host processing load; a hardware retest must establish whether it eliminates that failure.

## Host array identity and result formats (2026-12-04)

The host confirms printed array labels on every connection and locks them during
runs. New 7953 measurements/results carry `array_labels`, with `connector` and
`array_label` per route/package. Connector 1 feeds ADCs 1/2; connector 2 feeds ADCs
3/4. Results and calibration keys branch by connector and label. Returning an array
restores compatible results; moving it requires fresh fits at the new connector.
Firmware and continuous capture protocol 1 are unchanged by this host metadata.

Earlier 7953 formats are **obsolete**, refused and preserved unchanged. Raw is now
`captest-raw-3`; results/baseline/SensorParams/force-inputs/offstate/calibration/trial/
display use version 2; offstate-comparison/press-polarity use version 3. V2 session,
record and parameter files use format/schema 2 and current model/timing revisions.
There is no rev-1-to-`k_cd=0`, old interval-name or old force recording migration.
ADC124 retains raw 2, results 1 and baseline 1. See the CapTest README for UI/CLI use.

Hardware validation remains pending: confirm labels, acquire both arrays, swap them
while stopped, verify fresh fits are needed on the new connectors, then return them
and verify compatible results reappear. Inspect JSON labels and the Force Display
CSV metadata line. Automated tests exercise this identity path on simulators.

## Burst packet (protocol version 1, little-endian)

| Offset | Size | Field |
| ---: | ---: | --- |
| 0 | 2 | magic `CB` (0x43 0x42) |
| 2 | 1 | protocol version (1) |
| 3 | 1 | header length (56) |
| 4 | 1 | ADC number 1..4 |
| 5 | 1 | channel |
| 6 | 2 | `n_samples` N requested |
| 8 | 2 | `n_frames` recorded (N + 2 when complete) |
| 10 | 1 | `n_vmid` pre-burst Vmid words (max 16) |
| 11 | 1 | flags: bit0 period < 1.0 us, bit1 acquisition estimate < 325 ns, bit2 incomplete, bit3 tag errors, bit4 continue mode (`hold_mode` 1), bit5 sensor/Vmid alternation (`capalt`), bit6 off-state measurement (`capoff`, firmware 1.5.0), bit7 scope test (`capscope`, firmware 1.8.0) |
| 12 | 4 | `cpu_hz` (`F_CPU_ACTUAL`) |
| 16 | 4 | `spi_clock_hz` |
| 20 | 4 | `gap_ns` |
| 24 | 4 | `first_clock_delay_ns` (as supplied) |
| 28 | 4 | `boot_id` |
| 32 | 4 | `park_us` requested |
| 36 | 4 | park frames executed |
| 40 | 4 | min frame period, cycles |
| 44 | 4 | sum of the `n_frames - 1` frame periods, cycles (mean = sum / (n_frames - 1)) |
| 48 | 4 | max frame period, cycles |
| 52 | 2 | timeout errors |
| 54 | 2 | tag errors (frames with index >= 2 whose tag differs from the channel) |
| 56 | 2 x n_vmid | Vmid result words, chronological (tag 15 in the top 4 bits) |
| ... | 2 x n_frames | response word of every frame: top 4 bits channel tag, low 12 bits code |
| ... | 4 x n_frames | `ARM_DWT_CYCCNT` at the start of every frame (wraps at 2^32; subtract and mask) |
| end-2 | 2 | CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no xor-out; check value of `123456789` is 0x29B1) over all preceding bytes |

Total length = 56 + 2·n_vmid + 6·n_frames + 2. Maximum 12,390 bytes (N = 2048, 16 Vmid words). Firmware RAM: `words_` + `timestamps_` + `vmid_words_` + packet buffer ≈ 24.5 KB static.

### Example (measured on the board, ADC2 channel 5, N = 8, park 50 us, gap 200 ns, 20 MHz; 150 bytes)

Full hex: [`example_packet_2_5_n8.hex`](../../testing/results/testboard-7953/capacitance-test/example_packet_2_5_n8.hex).

```text
header (56 bytes):
43 42 01 38 02 05 08 00 0a 00 10 00 00 46 c3 23 00 2d 31 01 c8 00 00 00
19 00 00 00 00 0e 68 bc 32 00 00 00 25 00 00 00 38 03 00 00 06 1d 00 00
46 03 00 00 00 00 00 00
Vmid words (16 x 2 bytes), frame words (10 x 2), timestamps (10 x 4), CRC (2) follow.
```

Decoded fields: adc 2, channel 5, N 8, n_frames 10, n_vmid 16, flags 0, cpu_hz 600,000,000, spi_clock_hz 20,000,000 (`00 2d 31 01`), gap_ns 200 (`c8 00 00 00`), first_clock_delay_ns 25 (`19 00 00 00`), boot_id 0xBC680E00, park_us 50, park_frames 37, period min/sum/max 824 / 7,430 / 838 cycles (`38 03 00 00`, `06 1d 00 00`, `46 03 00 00`), timeout errors 0, tag errors 0.

Vmid words `f7 ff` = tag 15, code 0x7FF (2047); frame words (low byte first): `ff f7 ff f7` = tag 15 for frames 0 and 1, then `21 54` = tag 5, code 0x421 (1057) for sample 0, `b1 55` = code 1457, `84 56` = 1668, ... the charge-up curve. Timestamps `66 76 5b 95`, `ac 79 5b 95`, ... are 0x955B7666, 0x955B79AC, ... (824-cycle steps, 1.373 us). The packet ends with the CRC `b5 13` = 0x13B5.

A byte-exact synthetic frame is part of the unit tests (`tests/test_protocol.py::test_documented_example_frame_is_stable`, `test_crc_known_vector`).

## Datasheet facts verified (SLAS605C, text extracted from the datasheet PDF)

- Manual-mode command word: DI15-12 = 0001, DI11 = 1 (program DI06..DI00), DI10-07 channel address (MSB DI10), DI06 range (0 = 0..VREF, range 1), DI05 power-down (never set by this firmware), DI04 = 0 (SDO carries the channel address), DI03-00 GPIO. The production `manualCommand()` (`0x1000 | 0x0800 | channel << 7`) matches. SDO word: DO15-12 channel address of the converted channel, DO11-00 data.
- A new multiplexer channel is selected on the second SCLK falling edge; the acquisition phase starts on the 14th SCLK rising edge; the next CS falling edge ends acquisition and samples. Minimum acquisition 325 ns, aperture delay 5 ns, minimum CS-high pulse 20 ns, CS low to first SCLK rising edge at least 4-6 ns.
- Inconsistency inside the datasheet: the Figure 51 text says the input is sampled "on the rising edge of CS of the (N+2)th frame", while section 8.3 and Figure 1 say the falling edge of CS starts the frame and samples. This work uses the falling edge, as the existing timing report does.

## Assumptions and unknowns (document, do not forget)

| Item | Assumption / status |
| --- | --- |
| Same channel re-commanded every frame | Datasheet silent on whether the mux stays closed. Inferred: the mux only changes on a 2nd falling SCLK edge, so it holds. A scope capture of CS and the node together (2026-11-03) shows the mux selecting 172-180 ns after CS falls; that it holds while CS is high is not shown. A once-per-frame charge transfer does exist (gap sweep, 2026-10-30), but sending the "continue" command instead of re-commanding the channel does not change it: 15 channels, 4 gaps, 5 repeats, `C_total` and the per-frame capacitance agree within 0.4 % and 1.2 % (`CapTest/tools/continue_mode_7953.py`). So the command word is not the cause. A re-selection the chip does regardless, or another path near Vmid, remain possible; the sampling capacitor is unlikely, since the buffer and its 270 pF output capacitor separate it from MXO. The analysis cannot see a once-per-frame effect (each frame is sampled at the same phase); it flags a narrow residual line at 2..6.5 frames. See the verification checklist. |
| Mux while CS is high | Not specified; inferred to hold. |
| First-clock delay (CS fall to first SCLK rising edge) | 25 ns default (an assumption from the timing report, also used by the QSPICE model). Shifts the connection instant `t_c = CS fall(k+1) + delay + 1.5 / f_sck` by the same amount; with samples about 1.4 us apart a 100 ns error is a 7 % shift of one sample interval and mostly affects `V0` (extrapolation to `t_c`), little `tau`. |
| Sensor start voltage `V_s0` | 0 V (a setting). Valid for the first burst after power-up or after the sensor has discharged. The default wait of the application is 300 ms, chosen from small sensors, whose node discharges with a 30-50 ms time constant. **It does not discharge large sensors:** on the large channels the first sample is about 0.03 of `V_D` when rested and about 0.75 only 500 ms after a burst, and on 2:7 the first sample reaches its floor only after about 3 s (770 mV at 0.5 s, 214 mV at 2 s, 93 mV from 5 s). The wait does not ensure a discharge. Vmid between samples needs the sensor at least 0.3 V below `V_D` (`ALT_SMALL_RANGE`), so large sensors need a longer wait there. |
| Charge injection when the Vmid channel switches off | Ignored. It lowers `V_D` slightly below Vmid (unspecified in the datasheet): a few percent effect on `C_D/C_total`, none on `tau`. |
| `R_bias` | From `benchmarks/testboard_7953_bias_resistors.json` (ADC1 1 M, ADC2 470 k, ADC3 470 k, ADC4 249 k); tolerance maps 1:1 to `C_total`. Confirm with a meter. |
| Net pin leakage | **Not established.** The first reading was that `Vinf` sits below Vmid by `I_leak * R_bias` (50-140 nA, consistent with 16 pins at 3-7 nA, datasheet Figure 43). The gap sweep of 2026-10-30 contradicts it: the offset shrinks as the frame period `T` grows (ADC1:0: 25 mV at the shortest gap, 3 mV at the longest), so it follows the per-frame charge, not a leakage current. `leak_na` is still reported (`Vinf` is a free fit parameter) but does not measure leakage on this board. |
| `C_parasitic` (trace, mux pin) | 5 pF default, an assumption used only to derive `C_PZT` from the sensor-side capacitance. |
| Residual colour | Real residuals correlate between neighbouring samples (lag-1 autocorrelation about 0.7, rms 1.1-1.5 LSB), so a white-noise line detector gives false alarms. |

## Analysis (PC side, `captest/capfit.py`)

`V = code / 4096 * VREF`. The first K = 2 samples and any with a wrong tag are dropped. Sample times are `(timestamp - timestamp[1]) / cpu_hz - delta`. The single-exponential fit `V(t) = Vinf - (Vinf - V0) exp(-t / tau)` uses a numpy-only variable-projection search (1-D over `tau`, exact linear solve for `Vinf` and the amplitude), polished with scipy's `curve_fit` when scipy is installed; the two-exponential alternative is described below. `C_total = tau / R_bias`; `C_D / C_total = (V0 - V_s0) / (V_D - V_s0)` with `V_D` the mean of the tag-15 readings (last 8 park words and frames 0 and 1); `C_D = ratio * C_total`; sensor-side `C = C_total - C_D`; `C_PZT = C - C_parasitic`.

### Validity of the single-connection values (`capburst`)

With one connection held for the whole burst, a charge also moves into the node once per frame, so `tau` depends on the frame period: `tau / R_bias` read 1.7-4 times below the `C_total` found by fitting several periods together (gap sweep, 2026-10-30; a single-exponential fit on the longest single gap alone is still about 9 % low). What the analysis therefore does for such a burst (packet flag: one connection):

- `FRAME_DEPENDENT` is set and `c_total_method` is `tau_over_r`. The `C_total` is a relative reading, for comparing channels, not a capacitance.
- `V0`, `C_D/C_total` (and its 1-exp and 2-exp forms), `C_D`, `C sensor` and `C_PZT` are exported empty. The fit still computes them on each measurement for inspection and re-analysis, but they have no valid basis, and the `V0_INCONSISTENT` check is skipped.
- The start-voltage check (`VS0_HIGH`, `Vs0 est`) is not run for these results, because it uses the same `V0`.
- `UNSTABLE_TAU` is set on any board when `tau` differs by more than 5 % (sample sd over mean) between the usable bursts of one channel.

The default method, Vmid between samples (`capalt`, `c_total_method` = `vmid_cycles`), does not depend on the frame period and does not need `V0` or the sensor start voltage. It reports `C_share` at `V_D` in its own columns (`c_share_ratio`, `c_share_pf`): an effective connection capacitance (the node plus the charge each connected frame moves), not the node capacitance `C_D`, so `ratio`, `C_D`, `C sensor` and `C_PZT` stay empty and `C_share` must not be subtracted as a parasitic. The fit assumes the node returns to `V_D` after every cycle and checks it: the Vmid reading that closes a cycle must be within 5 mV of `V_D` (about 1 mV on the board), otherwise that cycle's pair is left out and `VMID_RESET_FAILED` is set. `Vinf` is the level the sensor settles to after a short cycle, from iterating the fitted nonlinear model through the short and long cycles (`vinf_long_v` is the level after a long cycle).

Bursts of different methods on one channel are never averaged: the preferred method (most usable bursts, then Vmid between samples) is used and the row carries `MIXED_METHODS` and a message listing what was left out; `--reanalyze` on the CLI gives one row per method. See the [capacitance report](../../reports/TestBoard_7953_capacitance_report.md) and the [measurement revision plan](../../plans/features/plan-captest-measurement-revision.md).

The two-exponential shape described below was recorded with one connection per burst; it largely tracks the frame effect, so the fast/slow split is not a property of the sensor alone.

### Vinf mode (measured settling voltage)

A separate process from the capacitance measurement (V1 Fit - Manual tab, `Measure Vinf of selected`; CLI `--vinf --channels`). For each channel and repeat it takes three bursts:

1. A Vmid-between-samples burst (see above): the fit gives the **calculated** `Vinf`.
2. A long **alternating** burst (`capalt`, one sensor frame and the Vmid frames, no long gap), the way production runs the channels. Its length comes from the fitted `C_total` and `C_share`: the distance below `V_D` shrinks by `exp(-T / tau) * (1 - C_share / C_total)` per cycle, the burst is twice the cycles needed to get within 3 mV, at least 64 cycles and at most 2048 frames. The **alternating `Vinf`** is the median of the sensor samples in the last quarter, the quiet period after the sensor has settled, which is the baseline production uses. `VINF_ALT_NOT_SETTLED` is set when the quarter before differs by more than 3 LSB; `VMID_RESET_FAILED` when a Vmid reading in the tail is more than 5 mV from `V_D`.
3. A **held** burst (`capburst`, the sensor stays connected) of about 12 tau (256 to 2048 samples); the median of its last quarter is the held `Vinf` (`VINF_NOT_SETTLED` as above).

Levels are reported as millivolts from `V_D` (the Vmid reading before the connection). They come from different frame sequences and the offset below `V_D` depends on the frame period, so they are not expected to be equal; the alternating one corresponds to production only for the same gap and number of Vmid frames. The bursts are not written to the raw file.

### Board baseline (`captest/baseline.py`)

The board adds capacitance to every `C_total`. Measured with no strips (2026-11-04, Vmid between samples, 3 bursts per channel, `Results/TestBoard_7953/2026-11-04_switching_strips/no_strips_connected.*`): 12.3-14.5 pF on ADC1 and ADC2 channels 0-9, 17.0-18.5 pF on ADC3, 14.7-15.5 pF on ADC4, and 16.6-19.4 pF on channels 10-14 of ADC2 and ADC4. A straight-line fit against the net lengths of `boards/TestBoard_7953-NetLengthDetails.csv` gives `C_total = 7.4 + 0.123 pF/mm x channel route + 0.055 pF/mm x MXO route + 1.5 pF if the MXO path uses the back layer`, rms 0.21 pF over the 50 channels; the MXO terms rest on four ADC values, so they only describe each ADC's offset.

The baseline file (`settings/<board>_baseline.json`, format `captest-baseline-1`) stores per input `c_total_pf`, its sd over the bursts, `c_share_pf`, the `c_total_method`, the number of bursts and the flags, plus the settings that matter (`method`, `gap_ns`, `gap_long_ns`, `vmid_frames`, `fit_model`, `discard_k`). With `Settings.subtract_baseline` on, `ChannelResult` carries the entry of its input and reports `c_board_pf` and `c_net_pf = c_total_pf - baseline`; `c_net_pf` is NaN when the input has no entry or when the baseline's method differs from the result's `c_total_method` (the two are never subtracted from each other). `MeasurementSession.save_baseline()` writes the current results, `apply_baseline()` re-attaches entries to results already held, and `runner.reanalyze()` attaches them offline. `Settings.to_json()` leaves `subtract_baseline` out while it is false, so earlier saved files keep their layout. The subtraction is additive and unchecked beyond that: on the strip swap it removed the ADC3-ADC1 offset of small sensors, but not about 4 pF on the 200-260 pF sensors.

### Fit models (selectable)

Real PZT sensors do not charge like one RC. On the strips attached to TestBoard_7953 a single exponential leaves a structured residual of 7-10 LSB rms (shape: negative before 0.5 tau, positive 0.5-2 tau, negative 2-5 tau; identical on every channel), while two exponentials reach the noise floor (0.8-1.2 LSB). Both models are always fitted; the setting **fit model** chooses which one drives the reported numbers:

| Model | Equation | Reported `tau`, `V0`, `C_total` |
| --- | --- | --- |
| `1exp` | `V = Vinf - (Vinf - V0) exp(-t/tau)` | `tau`, `V0` of the single exponential |
| `2exp` (default) | `V = Vinf - A_fast exp(-t/tau_fast) - A_slow exp(-t/tau_slow)`, `V0 = Vinf - A_fast - A_slow` | `tau = tau_slow`, `V0` extrapolated to `t_c` |

`C_total = tau / R_bias` in both cases and the ratio `C_D / C_total = (V0 - V_s0) / (V_D - V_s0)` uses the V0 of the model in use. The two-exponential fit is a numpy-only variable projection (log grid over both time constants around the single-exponential `tau`, exact linear solve for `Vinf` and both amplitudes, then a shrinking pattern search), polished with scipy's `least_squares` when scipy is installed. In `2exp` mode a burst silently falls back to `1exp` (`fit_model_used = 1exp`) unless the second exponential is clearly needed: `tau_slow / tau_fast >= 1.4`, rms below 85 % of the single-exponential rms and at least 0.3 LSB lower. Every result also carries `c_total_1exp` and `c_total_shift_pct` (C_total of the model in use versus the single exponential), `tau_fast`, `fast_fraction` (share of the step carried by the fast component), `v0_1exp`, `v0_2exp` and both rms values.

**What the components mean is not established.** On the recorded data (50 channels, all four ADCs) the slow time constant is 20-24 us and the fast 8-10 us, on all four ADCs, although `R_bias` differs by a factor of four (the in-circuit meter readings 0.999 M, 469.4 k, 469.4 k and 248.1 k confirm the nominal values). So `tau` is not simply `R_bias * C`: `C_total = tau / R_bias` is only a formal conversion and absolute picofarad values are unreliable until the dominant resistance is understood (candidates: dielectric absorption of the PZT, a series or additional bias resistance on the board, cable). The relative size of sensors on one ADC (for example the 1.2 mm sensors against the 0.7 mm ones) is meaningful. V0, and with it `C_D / C_total`, depends strongly on the model (ADC2 channel 0: 0.157 V with one exponential, 0.039 V with two).

The session keeps every recorded packet, and each result knows the packets it was computed from, so `MeasurementSession.reanalyze(settings)` (GUI: the Fit model box and **Re-analyse with current settings**) recomputes all results with other settings without a new measurement; channels that failed before their packet could be decoded keep their failed result.

### Sensor start voltage (`VS0_HIGH`)

`V_s0 = 0` is assumed, but a sensor can float at a few hundred millivolts (handling, temperature). `V_s0` does not change `tau`; it raises `V0` and therefore `C_D / C_total` and `C_D`. All channels of one ADC share `C_D`, so for sensors starting at 0 V `V0 = V_D * C_D / C_total` is proportional to `1 / tau`. `capfit.start_voltage_check` takes the robust constant `K = median(V0 * tau)` over the ADC's channels (at least 5 measured), the expected `V0 = K / tau` of each channel, and the excess over it gives the estimate `V_s0 = (V0 - r V_D) / (1 - r)` with `r = V0_expected / V_D` (no `R_bias` needed, independent of the sensor size). Beyond 50 mV on either side of zero the channel gets the flag `VS0_HIGH` and the estimate is shown as `Vs0 est`. It is re-evaluated whenever another channel of the ADC is measured. On the single-connection data of 2026-10-23 it flagged ADC2 channel 3 (+0.39 V), ADC3 channels 8 (+0.18 V), 2 (+0.17 V) and 3 (+0.06 V); the application no longer runs it on 7953 results, which have no valid `V0` (see above). It needs most channels of the ADC to start near 0 V. On the ADC124 it still runs.

Flags: `LOW_AMPLITUDE` (< 50 LSB), `TAG_MISMATCH`, `HIGH_RESIDUAL` (rms > 2 LSB), `PERIODIC_RESIDUAL`, `VS0_SUSPECT` / `TOO_SOON` (measured less than the discharge time after the previous connection) / `V0_INCONSISTENT` (V0 varies more than 3 % over the bursts of one channel), `FRAME_PERIOD_SHORT`, `ACQUISITION_SHORT`, `INCOMPLETE_BURST`, `FEW_SAMPLES`, `FIT_FAILED`, `NO_VMID_READING`, `VINF_NOT_VMID` (implied leakage above 250 nA), `VS0_HIGH` (estimated sensor start voltage more than 50 mV from zero, either sign), `FRAME_DEPENDENT` (single connection: `tau / R_bias` is a relative reading), `UNSTABLE_TAU` (`tau` varies more than 5 % over the bursts of one channel), `MIXED_METHODS`, `VMID_RESET_FAILED` (Vmid between samples: the node did not return to `V_D` after a cycle), `ALT_SMALL_RANGE` (Vmid between samples: the sensor started less than 0.3 V below `V_D`; the burst is excluded).

## Verification status

See [`RESULTS.md`](../../testing/results/testboard-7953/capacitance-test/RESULTS.md) for the build sizes, offline test results and the on-board run.

### Continuous capture: verification status

The capture protocol is covered by simulator tests (codec, ordering, wrap, gaps, CRC, overrun, tag and reset faults, cancel, disconnect, parking, replay) and the firmware builds with the documented PlatformIO environment (`teensy41_captest`). **First hardware run (2026-11-06, lag 0):** the board scans all 50 routes in about 171 us (5,800 sweeps/s, about 3.5 MB/s of records, 1.6 us per frame). The host could not drain that: within 25-130 ms the 128-sweep ring overflowed and chunks were lost or failed their CRC, so every trial was rejected. A full ring makes `sweep()` return at once, so the `dropped` counter counts loop spins and the sweep number jumps; both only mean "the ring was full", not a number of real sweeps. The Force Calibration tab therefore defaults to an added lag of 1500 us (about 600 sweeps/s, about 0.4 MB/s) and shows the estimated rate; the highest lag-free rate that streams reliably is still to be measured. **Rate versus production:** production reads array 1 (bus LPSPI4) and array 2 (bus LPSPI3) concurrently and reaches 9,615 Hz per channel (104 us); the capture scan reads the four ADC blocks one after another (108 frames, 171 us, 5,860 Hz at lag 0), so it cannot reach the production rate. Decision (2026-11-06): calibrate at this rate; the measured rate per channel is stored in every trial and in the calibration record so production can be compared later. Remaining hardware items: frame timing, the interrupt-masked block length, the USB throughput of full-board sweeps and the Vmid reset behaviour are hardware items to verify with the Force Calibration acceptance tests.

## CapTest force methods and recording contract (2026-12-07)

TestBoard_7953 uses V1 Fit - Auto, V1 Fit - Manual, V2 Fit, Force Calibration,
Force Display, Scope Test, Settings and Help, in that order. ADC124 titles and
protocols are unchanged. V2 Fit remains voltage-only; no force-stage registry
routing or firmware change is introduced by the force feature.

The two force tabs choose V1/V2 independently and share method-local electrical
sources. V2 requires five usable ACCEPTED route fits and current metadata/labels.
A V2 Fit run or ADC C_d survey publishes `captest-7953-v2-latest-1` and selects it in
both tabs, as a V1 measurement does; offline revisions only refresh a tab already on
the latest file, and an unsaved newer fit deselects the older model. The survey
(`captest-7953-v2-cd-survey-1`) is host-side evidence per ADC and applies no pooled value.
Calibration qualifies at 30–120 s by the recorded S1/S2/R/P checks; each V2 trial
keeps its own baseline and correction. Display Start takes a fresh baseline after
3 s, without drift qualification. An optional 10–600 s session Fit drift starts
after that settle. It is never borrowed from calibration and is cleared on reconnect.

Both paths save final-sweep t0 and per-route seeds. Filtered telemetry includes
the package and the final physical scan route, preserving the original scan order
and timings. This uses existing capcfg emit indices; the firmware is unchanged.
The entire first seed-to-after-t0 interval is integrated. V2 derives intervals from
raw CS times and capv2timing; capture-path equivalence remains an assumption with
50 ns added uncertainty. The leak approximation is limited to T_l/(R_l*C_pz) <= 0.02.

The user gate is 0–5 LSB, default 0, with a separate center gate for position C
(recorded as center_gate_threshold; absent or equal means one gate); both endpoint
samples must be in band to drop
the whole increment. Equivalent 1-channel loading rate assumes the package response
on one route and is not a package minimum. Gated drift fits require sufficient
passed exposure, blocks and rank, judged per route: a route whose gate is rarely
open, or whose correction fails its holdout, is left uncorrected and the other
routes keep theirs. A holdout passes within the error budget, or when the holdout
shows real drift and the correction removes at least 75% of it. The package holdout
covers only the corrected routes; the correction is off only when no route qualifies.

Recordings use captest-force-display-2 and freeze timing, gate, baseline, t0,
seeds and attached session drift. Parameter force and per-visit drift are separate
sums; the checkbox changes only the view. V1 off-state parameters stay active when
drift is hidden. CSV carries force and drift columns and zero seed rows; offline
replay reproduces the saved sums without re-deciding start-up. Connected-array
labels, connector-local branches and obsolete-format refusal remain mandatory.
Physical timing equivalence, all-array swaps and statistical defaults still need
hardware verification; simulator deviations are recorded in the force plan.
