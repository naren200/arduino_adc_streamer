#include "BurstEngine.h"

#include "ConfigurableParameters.h"
#include "FrameRunner.h"

namespace captest {
namespace {

static constexpr uint16_t kContinueCommand = 0x0000;

// One capalt-style phase: `n_commands` commands (sensor_run x channel, vmid_run x Vmid per
// cycle) plus the two frames that return the last two results. The last two commands release
// to Vmid. Frame j >= 2 returns the sample of command j - 2.
bool runPhase(const FrameContext &ctx, uint16_t n_commands, uint8_t sensor_run, uint8_t vmid_run,
              uint16_t sample_command, uint16_t park_command, uint16_t *words,
              uint32_t *timestamps) {
  const uint8_t cycle_frames = sensor_run + vmid_run;
  uint8_t phase = 0;
  const uint16_t frames = n_commands + kLeadFrames;
  for (uint16_t recorded = 0; recorded < frames; ++recorded) {
    const uint16_t command =
        (recorded < n_commands && phase < sensor_run) ? sample_command : park_command;
    if (!runFrame(ctx, command, words[recorded], timestamps[recorded])) return false;
    if (++phase == cycle_frames) phase = 0;
  }
  return true;
}

}  // namespace

bool channelRouted(uint8_t adc_number, uint8_t channel) {
  if (adc_number < 1 || adc_number > testboard_config::kAdcCount) return false;
  // ADC1 and ADC3 route sensor inputs 0..9, ADC2 and ADC4 inputs 0..14.
  // Input 15 is the board-fixed Vmid and is never a sensor channel.
  const uint8_t last = (adc_number == 1 || adc_number == 3) ? 9 : 14;
  return channel <= last;
}

bool commandsSensor(const BurstRequest &request, uint16_t frame) {
  if (frame >= request.n_samples) return false;  // the last two commands release
  if (request.vmid_run == 0) return true;
  return frame % (request.sensor_run + request.vmid_run) < request.sensor_run;
}

uint32_t nominalFramePeriodNs(uint32_t spi_clock_hz, uint32_t gap_ns) {
  if (spi_clock_hz == 0) return 0;
  return static_cast<uint32_t>(16000000000ULL / spi_clock_hz) + gap_ns;
}

uint16_t autoSampleCount(uint8_t adc_number, uint32_t spi_clock_hz, uint32_t gap_ns) {
  // Cover 6 tau of a guessed 100 pF total capacitance behind the ADC's bias
  // resistor, using the nominal frame period.
  const uint32_t r_ohm = testboard_config::kAdcBiasResistorOhms[adc_number - 1];
  const uint64_t six_tau_ns = 6ULL * r_ohm * 100ULL / 1000ULL;  // R * 100 pF in ns
  const uint32_t period = nominalFramePeriodNs(spi_clock_hz, gap_ns);
  if (period == 0) return kDefaultAutoCap;
  const uint64_t count = six_tau_ns / period + 1;
  if (count > kDefaultAutoCap) return kDefaultAutoCap;
  if (count < 32) return 32;
  return static_cast<uint16_t>(count);
}

bool BurstEngine::park(Ads7953Adc &adc, uint16_t frames, uint16_t *out_words) {
  SpiController &spi = adc.spiController();
  if (!spi.beginLpspiSession()) return false;
  const uint32_t cpu_hz = F_CPU_ACTUAL;
  const FrameContext ctx = makeContext(adc, 1000, cpu_hz);
  const uint16_t command = adc.manualCommand(testboard_config::kDefaultVmidChannel);
  bool ok = true;
  uint32_t scratch_ts;
  uint16_t word = 0;
  __disable_irq();
  for (uint16_t frame = 0; frame < frames && ok; ++frame) {
    ok = runFrame(ctx, command, word, scratch_ts);
    if (out_words != nullptr) out_words[frame] = word;
  }
  __enable_irq();
  spi.endLpspiSession();
  return ok;
}

bool BurstEngine::run(Ads7953Adc &adc, const BurstRequest &request,
                      BurstResult &result) {
  result = BurstResult();
  SpiController &spi = adc.spiController();
  if (!spi.beginLpspiSession()) return false;

  const uint32_t cpu_hz = F_CPU_ACTUAL;
  result.cpu_hz = cpu_hz;
  result.spi_clock_hz = spi.clockHz();
  const FrameContext ctx = makeContext(adc, request.gap_ns, cpu_hz);
  const uint16_t park_command = adc.manualCommand(testboard_config::kDefaultVmidChannel);
  const uint16_t sample_command = adc.manualCommand(request.channel);
  const uint16_t frames_wanted = request.n_samples + kLeadFrames;
  const uint32_t park_cycles = nsToCycles(request.park_us * 1000u, cpu_hz);

  uint16_t word = 0;
  uint32_t scratch_ts = 0;
  uint32_t park_frames = 0;
  bool ok = true;

  __disable_irq();

  // 1. Park on Vmid so the shared MXO node settles at Vmid. Keep the last
  //    kMaxVmidWords results; they are Vmid readings (tag 15) taken before the
  //    connection.
  const uint32_t park_start = ARM_DWT_CYCCNT;
  while (ok && (park_frames < 4 || ARM_DWT_CYCCNT - park_start < park_cycles)) {
    ok = runFrame(ctx, park_command, word, scratch_ts);
    vmid_words_[park_frames % kMaxVmidWords] = word;
    ++park_frames;
  }

  // 2. Connect once and keep commanding the same channel. Frames 0 and 1 still
  //    return Vmid results; frame j >= 2 returns the sample taken at CS fall.
  uint16_t recorded = 0;
  // capalt phase within one sensor/Vmid cycle; a counter, so the loop needs no
  // division (commandsSensor gives the same pattern for the tag check below).
  const uint8_t cycle_frames = request.sensor_run + request.vmid_run;
  uint8_t phase = 0;
  // capalt with gap_long_ns: every second cycle (odd cycles) the frames during
  // which the sensor is connected use the long gap. The mux follows a command
  // one frame late, so the sensor commanded in phases 0..S-1 is connected
  // during the frames of phases 1..S.
  const bool two_gaps = request.vmid_run != 0 && request.gap_long_ns != 0;
  const FrameContext ctx_long =
      makeContext(adc, two_gaps ? request.gap_long_ns : request.gap_ns, cpu_hz);
  bool long_cycle = false;
  while (ok && recorded < frames_wanted) {
    // Command the sensor for the first n_samples frames only; the last two
    // commands release to Vmid (their mux effect lands after the last sample).
    // Continue mode re-commands nothing after frame 0 (SLAS605C Table 7: DI15-12
    // = 0000 keeps the last selected channel in manual mode).
    // capalt: commands follow the sensor/Vmid pattern, so frame j >= 2 returns
    // the input commanded in frame j - 2.
    uint16_t command = park_command;
    if (recorded < request.n_samples &&
        (request.vmid_run == 0 || phase < request.sensor_run)) {
      command = request.continue_mode && recorded > 0 ? kContinueCommand : sample_command;
    }
    const bool stretched = two_gaps && long_cycle && phase >= 1 && phase <= request.sensor_run;
    ok = runFrame(stretched ? ctx_long : ctx, command, words_[recorded], timestamps_[recorded]);
    if (ok) {
      ++recorded;
      if (++phase == cycle_frames) {
        phase = 0;
        long_cycle = !long_cycle;
      }
    }
  }

  // 3. Release: the two release commands above plus enough extra Vmid frames
  //    that the sensor is certainly disconnected (>= kReleaseFrames in total).
  for (uint8_t frame = 0; frame < kReleaseFrames - 2 && ok; ++frame) {
    ok = runFrame(ctx, park_command, word, scratch_ts);
  }
  if (!ok) {
    // Leave the converter parked even after a failed frame.
    for (uint8_t frame = 0; frame < 4; ++frame) {
      if (!runFrame(ctx, park_command, word, scratch_ts)) break;
    }
  }

  __enable_irq();
  spi.endLpspiSession();

  result.park_frames = park_frames;
  result.n_vmid = park_frames < kMaxVmidWords ? park_frames : kMaxVmidWords;
  // Re-order the ring buffer chronologically.
  if (park_frames > kMaxVmidWords) {
    uint16_t ordered[kMaxVmidWords];
    for (uint8_t index = 0; index < kMaxVmidWords; ++index) {
      ordered[index] = vmid_words_[(park_frames + index) % kMaxVmidWords];
    }
    memcpy(vmid_words_, ordered, sizeof(ordered));
  }
  result.n_frames = recorded;
  if (request.continue_mode) result.flags |= FLAG_CONTINUE_MODE;
  if (request.vmid_run != 0) result.flags |= FLAG_ALTERNATE;
  if (!ok) {
    result.flags |= FLAG_INCOMPLETE;
    result.timeout_errors = 1;
  }

  // Statistics, computed after the critical section.
  if (recorded >= 2) {
    uint32_t minimum = 0xFFFFFFFFu, maximum = 0, sum = 0;
    for (uint16_t index = 1; index < recorded; ++index) {
      const uint32_t delta = timestamps_[index] - timestamps_[index - 1];
      if (delta < minimum) minimum = delta;
      if (delta > maximum) maximum = delta;
      sum += delta;
    }
    result.period_min_cycles = minimum;
    result.period_max_cycles = maximum;
    result.period_sum_cycles = sum;

    const uint32_t min_period_ns = cyclesToNs(minimum, cpu_hz);
    if (min_period_ns < kMinFramePeriodNs) result.flags |= FLAG_PERIOD_TOO_SHORT;
    // Acquisition: from the 14th rising SCLK edge (first_clock_delay + 13 clock
    // periods after CS fall) to the next CS fall.
    const uint32_t clock_period_ns = 1000000000UL / result.spi_clock_hz;
    const uint32_t edge_ns = request.first_clock_delay_ns + 13u * clock_period_ns;
    if (min_period_ns < edge_ns + kMinAcquisitionNs) {
      result.flags |= FLAG_ACQUISITION_SHORT;
    }
  }
  for (uint16_t index = kLeadFrames; index < recorded; ++index) {
    const uint8_t expected = commandsSensor(request, index - kLeadFrames)
                                 ? request.channel
                                 : testboard_config::kDefaultVmidChannel;
    if (adc.returnedChannel(words_[index]) != expected) ++result.tag_errors;
  }
  if (result.tag_errors != 0) result.flags |= FLAG_TAG_ERRORS;
  return recorded == frames_wanted;
}

bool BurstEngine::runOffState(Ads7953Adc &adc, const OffStateRequest &request,
                              OffStateResult &result, bool (*cancelled)()) {
  result = OffStateResult();
  BurstResult &out = result.burst;
  SpiController &spi = adc.spiController();
  const uint32_t cpu_hz = F_CPU_ACTUAL;
  out.cpu_hz = cpu_hz;
  const FrameContext ctx = makeContext(adc, request.gap_ns, cpu_hz);
  const uint16_t park_command = adc.manualCommand(testboard_config::kDefaultVmidChannel);
  const uint16_t sample_command = adc.manualCommand(request.channel);
  const uint32_t park_cycles = nsToCycles(request.park_us * 1000u, cpu_hz);
  const uint16_t prep_total = request.prep_frames + kLeadFrames;
  const uint16_t probe_total = request.probe_frames + kLeadFrames;
  uint16_t word = 0;
  uint32_t scratch_ts = 0;
  uint32_t park_frames = 0;
  bool ok = true;

  // Phase 1: park on Vmid, then the preparation cycles, then release.
  if (!spi.beginLpspiSession()) return false;
  out.spi_clock_hz = spi.clockHz();
  __disable_irq();
  const uint32_t park_start = ARM_DWT_CYCCNT;
  while (ok && (park_frames < 4 || ARM_DWT_CYCCNT - park_start < park_cycles)) {
    ok = runFrame(ctx, park_command, word, scratch_ts);
    vmid_words_[park_frames % kMaxVmidWords] = word;
    ++park_frames;
  }
  __enable_irq();
  // Extra charging time, without a long interrupt-masked burst or a huge packet.
  // Keep cycling sensor/Vmid in short batches. Only the final preparation is
  // returned; its timing and the subsequent probe keep the existing convention.
  if (ok && request.prep_hold_us) {
    const uint16_t cycle = request.sensor_run + request.vmid_run;
    const uint32_t period_ns = nominalFramePeriodNs(out.spi_clock_hz, request.gap_ns);
    uint16_t batch = static_cast<uint16_t>(5000000UL / period_ns);  // <= ~5 ms masked
    if (batch > request.prep_frames) batch = request.prep_frames;
    batch -= batch % cycle;
    if (batch < 2 * cycle) batch = 2 * cycle;
    const uint64_t target = static_cast<uint64_t>(request.prep_hold_us) * cpu_hz / 1000000ULL;
    uint32_t last = ARM_DWT_CYCCNT;
    while (ok && result.prep_hold_cycles < target) {
      if (cancelled != nullptr && cancelled()) {
        result.cancelled = true;
        break;
      }
      __disable_irq();
      ok = runPhase(ctx, batch, request.sensor_run, request.vmid_run, sample_command,
                    park_command, words_, timestamps_);
      __enable_irq();
      yield();
      const uint32_t now = ARM_DWT_CYCCNT;
      result.prep_hold_cycles += static_cast<uint32_t>(now - last);
      last = now;
    }
  }
  __disable_irq();
  if (ok && !result.cancelled) {
    ok = runPhase(ctx, request.prep_frames, request.sensor_run, request.vmid_run, sample_command,
                  park_command, words_, timestamps_);
  }
  for (uint8_t frame = 0; frame < kReleaseFrames - 2 && ok; ++frame) {
    ok = runFrame(ctx, park_command, word, scratch_ts);
  }
  __enable_irq();
  spi.endLpspiSession();

  out.park_frames = park_frames;
  out.n_vmid = park_frames < kMaxVmidWords ? park_frames : kMaxVmidWords;
  if (park_frames > kMaxVmidWords) {
    uint16_t ordered[kMaxVmidWords];
    for (uint8_t index = 0; index < kMaxVmidWords; ++index) {
      ordered[index] = vmid_words_[(park_frames + index) % kMaxVmidWords];
    }
    memcpy(vmid_words_, ordered, sizeof(ordered));
  }

  if (ok && !result.cancelled) {
    // Phase 2: the disconnected wait. Nothing is commanded or read; interrupts are enabled and
    // the cycle counter is accumulated in 64 bits from the last preparation frame, so a wait
    // of any length (> 7 s wraps the 32-bit counter) is counted exactly.
    uint64_t elapsed = 0;
    uint32_t last = timestamps_[prep_total - 1];
    const uint64_t wait_cycles = static_cast<uint64_t>(request.wait_us) * cpu_hz / 1000000ULL;
    // Use the SAME counter reading for the increment and its new origin. Two
    // reads lose the cycles between them (3 cycles on the original 1.5.0 build).
    const uint32_t wait_start = ARM_DWT_CYCCNT;
    elapsed += static_cast<uint32_t>(wait_start - last);
    last = wait_start;
    while (elapsed < wait_cycles) {
      if (cancelled != nullptr && cancelled()) {
        result.cancelled = true;
        break;
      }
      yield();
      const uint32_t now = ARM_DWT_CYCCNT;
      elapsed += static_cast<uint32_t>(now - last);
      last = now;
    }

    if (!result.cancelled) {
      // Phase 3: reconnect once and probe with the same frame timing.
      ok = spi.beginLpspiSession();
      if (ok) {
        const uint32_t now = ARM_DWT_CYCCNT;
        elapsed += static_cast<uint32_t>(now - last);
        last = now;
        __disable_irq();
        for (uint8_t frame = 0; frame < kProbeParkFrames && ok; ++frame) {
          ok = runFrame(ctx, park_command, word, scratch_ts);
        }
        if (ok) {
          ok = runPhase(ctx, request.probe_frames, request.sensor_run, request.vmid_run,
                        sample_command, park_command, words_ + prep_total,
                        timestamps_ + prep_total);
        }
        for (uint8_t frame = 0; frame < kReleaseFrames - 2 && ok; ++frame) {
          ok = runFrame(ctx, park_command, word, scratch_ts);
        }
        __enable_irq();
        spi.endLpspiSession();
        if (ok) {
          elapsed += static_cast<uint32_t>(timestamps_[prep_total] - last);
          result.gap_cycles = elapsed;
        }
      }
    }
  }

  if (!ok || result.cancelled) {
    // Leave the converters parked after a failed or cancelled run.
    park(adc, 4, nullptr);
    out.flags |= FLAG_INCOMPLETE;
    out.timeout_errors = ok ? 0 : 1;
    out.n_frames = 0;
    return false;
  }

  out.n_frames = prep_total + probe_total;
  out.flags |= FLAG_ALTERNATE | FLAG_OFFSTATE;

  // Frame period statistics inside each phase (the wait is not a frame period).
  uint32_t minimum = 0xFFFFFFFFu, maximum = 0, sum = 0;
  const uint16_t starts[2] = {0, prep_total};
  const uint16_t counts[2] = {prep_total, probe_total};
  for (uint8_t part = 0; part < 2; ++part) {
    for (uint16_t index = starts[part] + 1; index < starts[part] + counts[part]; ++index) {
      const uint32_t delta = timestamps_[index] - timestamps_[index - 1];
      if (delta < minimum) minimum = delta;
      if (delta > maximum) maximum = delta;
      sum += delta;
    }
  }
  out.period_min_cycles = minimum;
  out.period_max_cycles = maximum;
  out.period_sum_cycles = sum;
  const uint32_t min_period_ns = cyclesToNs(minimum, cpu_hz);
  if (min_period_ns < kMinFramePeriodNs) out.flags |= FLAG_PERIOD_TOO_SHORT;
  const uint32_t clock_period_ns = 1000000000UL / out.spi_clock_hz;
  const uint32_t edge_ns = request.first_clock_delay_ns + 13u * clock_period_ns;
  if (min_period_ns < edge_ns + kMinAcquisitionNs) out.flags |= FLAG_ACQUISITION_SHORT;

  // Channel tags of both phases.
  const uint8_t cycle_frames = request.sensor_run + request.vmid_run;
  for (uint8_t part = 0; part < 2; ++part) {
    const uint16_t commands = part == 0 ? request.prep_frames : request.probe_frames;
    for (uint16_t command = 0; command < commands; ++command) {
      const uint8_t expected = (command % cycle_frames) < request.sensor_run
                                   ? request.channel
                                   : testboard_config::kDefaultVmidChannel;
      if (adc.returnedChannel(words_[starts[part] + kLeadFrames + command]) != expected) {
        ++out.tag_errors;
      }
    }
  }
  if (out.tag_errors != 0) out.flags |= FLAG_TAG_ERRORS;
  return true;
}

bool BurstEngine::runScope(Ads7953Adc &adc, const ScopeRequest &request, ScopeResult &result,
                           bool (*cancelled)()) {
  result = ScopeResult();
  BurstResult &out = result.burst;
  SpiController &spi = adc.spiController();
  const uint32_t cpu_hz = F_CPU_ACTUAL;
  out.cpu_hz = cpu_hz;
  const FrameContext ctx = makeContext(adc, request.gap_ns, cpu_hz);
  const uint8_t vmid = testboard_config::kDefaultVmidChannel;
  const uint8_t hold_input = request.mode == 0 ? vmid : request.channel;
  const uint16_t park_command = adc.manualCommand(vmid);
  const uint16_t hold_command = adc.manualCommand(hold_input);
  const uint32_t park_cycles = nsToCycles(request.park_us * 1000u, cpu_hz);
  const uint16_t burst_total = request.commands + kLeadFrames;
  uint16_t word = 0;
  uint32_t scratch_ts = 0;
  uint32_t park_frames = 0;
  bool ok = true;

  // Phase 1: park on Vmid, then the burst. The two frames after the burst command the hold
  // input: the first selects it (the mux follows a command one frame late), the second keeps it.
  if (!spi.beginLpspiSession()) return false;
  out.spi_clock_hz = spi.clockHz();
  __disable_irq();
  const uint32_t park_start = ARM_DWT_CYCCNT;
  while (ok && (park_frames < 4 || ARM_DWT_CYCCNT - park_start < park_cycles)) {
    ok = runFrame(ctx, park_command, word, scratch_ts);
    vmid_words_[park_frames % kMaxVmidWords] = word;
    ++park_frames;
  }
  for (uint16_t frame = 0; ok && frame < burst_total; ++frame) {
    uint16_t command = hold_command;
    if (frame < request.commands) {
      command = (request.mode == 2 && (frame & 1u)) ? park_command : hold_command;
    }
    ok = runFrame(ctx, command, words_[frame], timestamps_[frame]);
  }
  __enable_irq();
  spi.endLpspiSession();

  out.park_frames = park_frames;
  out.n_vmid = park_frames < kMaxVmidWords ? park_frames : kMaxVmidWords;
  if (park_frames > kMaxVmidWords) {
    uint16_t ordered[kMaxVmidWords];
    for (uint8_t index = 0; index < kMaxVmidWords; ++index) {
      ordered[index] = vmid_words_[(park_frames + index) % kMaxVmidWords];
    }
    memcpy(vmid_words_, ordered, sizeof(ordered));
  }

  if (ok) {
    // Phase 2: the hold. The hold input stays selected; nothing is clocked; interrupts are
    // enabled. 64-bit count from the last burst frame (same counter reading for increment and
    // origin, as in capoff).
    uint64_t elapsed = 0;
    uint32_t last = timestamps_[burst_total - 1];
    const uint64_t hold_cycles = static_cast<uint64_t>(request.hold_us) * cpu_hz / 1000000ULL;
    const uint32_t hold_start = ARM_DWT_CYCCNT;
    elapsed += static_cast<uint32_t>(hold_start - last);
    last = hold_start;
    while (elapsed < hold_cycles) {
      if (cancelled != nullptr && cancelled()) {
        result.cancelled = true;
        break;
      }
      yield();
      const uint32_t now = ARM_DWT_CYCCNT;
      elapsed += static_cast<uint32_t>(now - last);
      last = now;
    }

    if (!result.cancelled) {
      // Phase 3: the tail on the hold input. Tail word 0 is the hold input sampled at the
      // first CS fall after the hold. Then re-park on Vmid.
      ok = spi.beginLpspiSession();
      if (ok) {
        const uint32_t now = ARM_DWT_CYCCNT;
        elapsed += static_cast<uint32_t>(now - last);
        last = now;
        __disable_irq();
        for (uint8_t frame = 0; ok && frame < request.tail_frames; ++frame) {
          ok = runFrame(ctx, hold_command, words_[burst_total + frame],
                        timestamps_[burst_total + frame]);
        }
        for (uint8_t frame = 0; ok && frame < kReleaseFrames + 1; ++frame) {
          ok = runFrame(ctx, park_command, word, scratch_ts);
        }
        __enable_irq();
        spi.endLpspiSession();
        if (ok) {
          elapsed += static_cast<uint32_t>(timestamps_[burst_total] - last);
          result.hold_cycles = elapsed;
        }
      }
    }
  }

  if (!ok || result.cancelled) {
    park(adc, 4, nullptr);
    out.flags |= FLAG_INCOMPLETE;
    out.timeout_errors = ok ? 0 : 1;
    out.n_frames = 0;
    return false;
  }

  out.n_frames = burst_total + request.tail_frames;
  out.flags |= FLAG_SCOPE;
  if (request.mode == 2) out.flags |= FLAG_ALTERNATE;

  // Frame period statistics inside the burst and inside the tail (the hold is not a period).
  uint32_t minimum = 0xFFFFFFFFu, maximum = 0, sum = 0;
  const uint16_t starts[2] = {0, burst_total};
  const uint16_t counts[2] = {burst_total, request.tail_frames};
  for (uint8_t part = 0; part < 2; ++part) {
    for (uint16_t index = starts[part] + 1; index < starts[part] + counts[part]; ++index) {
      const uint32_t delta = timestamps_[index] - timestamps_[index - 1];
      if (delta < minimum) minimum = delta;
      if (delta > maximum) maximum = delta;
      sum += delta;
    }
  }
  if (minimum == 0xFFFFFFFFu) minimum = 0;
  out.period_min_cycles = minimum;
  out.period_max_cycles = maximum;
  out.period_sum_cycles = sum;
  const uint32_t min_period_ns = cyclesToNs(minimum, cpu_hz);
  if (min_period_ns < kMinFramePeriodNs) out.flags |= FLAG_PERIOD_TOO_SHORT;
  const uint32_t clock_period_ns = 1000000000UL / out.spi_clock_hz;
  const uint32_t edge_ns = request.first_clock_delay_ns + 13u * clock_period_ns;
  if (min_period_ns < edge_ns + kMinAcquisitionNs) out.flags |= FLAG_ACQUISITION_SHORT;

  // Tags: burst word j >= 2 is the input of command j - 2; every tail word is the hold input
  // (tail words 0 and 1 are the samples of the two hold commands after the burst).
  for (uint16_t index = kLeadFrames; index < out.n_frames; ++index) {
    const uint16_t command = index - kLeadFrames;
    uint8_t expected = hold_input;
    if (command < request.commands && request.mode == 2 && (command & 1u)) expected = vmid;
    if (adc.returnedChannel(words_[index]) != expected) ++out.tag_errors;
  }
  if (out.tag_errors != 0) out.flags |= FLAG_TAG_ERRORS;
  return true;
}

}  // namespace captest
