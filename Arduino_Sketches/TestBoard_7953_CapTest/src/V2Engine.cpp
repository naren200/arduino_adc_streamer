#include "V2Engine.h"

#include "ConfigurableParameters.h"
#include "FrameRunner.h"

namespace captest {
namespace {

// The whole record lives in OCRAM (DMAMEM, 192 KiB), so the transient through the settled tail
// is recorded without a USB transfer during the acquisition. The CPU only writes it; no DMA.
DMAMEM uint16_t g_v2_words[kV2MaxFrames];
DMAMEM uint32_t g_v2_timestamps[kV2MaxFrames];

// CS-high busy wait after a transfer for a total gap (finishLpspi16 already waits
// kCsHighTimeNs), as makeContext computes it.
inline uint32_t waitCycles(uint32_t gap_ns, uint32_t cpu_hz) {
  const uint32_t guard_ns = testboard_config::kCsHighTimeNs;
  return gap_ns > guard_ns ? nsToCycles(gap_ns - guard_ns, cpu_hz) : 0;
}

}  // namespace

uint32_t v2MandatoryGuardNs(uint32_t spi_clock_hz, uint32_t first_clock_delay_ns) {
  if (spi_clock_hz == 0) return 0;
  const uint32_t clocks_ns = nominalFramePeriodNs(spi_clock_hz, 0);
  const uint32_t clock_period_ns = 1000000000UL / spi_clock_hz;
  uint32_t need = kMinFramePeriodNs;
  const uint32_t acquisition = first_clock_delay_ns + 13u * clock_period_ns + kMinAcquisitionNs;
  if (acquisition > need) need = acquisition;
  return need > clocks_ns ? need - clocks_ns : 0;
}

const uint16_t *V2Engine::words() const { return g_v2_words; }
const uint32_t *V2Engine::timestamps() const { return g_v2_timestamps; }

bool V2Engine::run(Ads7953Adc &adc, const V2Request &request, V2Result &result,
                   bool (*cancelled)()) {
  result = V2Result();
  SpiController &spi = adc.spiController();
  const uint32_t cpu_hz = F_CPU_ACTUAL;
  result.cpu_hz = cpu_hz;
  result.spi_clock_hz = spi.clockHz();
  result.guard_ns = v2MandatoryGuardNs(result.spi_clock_hz, request.first_clock_delay_ns);

  // Transfer-only context; the CS-high wait follows separately because it depends on the MUX
  // state after the frame. Its timeout is that of a base-timing frame.
  FrameContext transfer = makeContext(adc, result.guard_ns, cpu_hz);
  const uint32_t base_wait = transfer.guard_wait_cycles;
  transfer.guard_wait_cycles = 0;
  const uint32_t gap_l_ns = result.guard_ns + request.lag_l_ns;
  const uint32_t gap_m_ns = result.guard_ns + request.lag_m_ns;
  const uint32_t wait_l = waitCycles(gap_l_ns, cpu_hz);
  const uint32_t wait_m = waitCycles(gap_m_ns, cpu_hz);
  // A wait above kMaxGapNs runs with interrupts enabled (and polls for cancellation).
  const bool long_l = gap_l_ns > kMaxGapNs;
  const bool long_m = gap_m_ns > kMaxGapNs;
  const uint32_t block_cycles = nsToCycles(kV2BlockUs * 1000u, cpu_hz);
  const uint8_t vmid = testboard_config::kDefaultVmidChannel;
  const uint16_t park_command = adc.manualCommand(vmid);
  const uint16_t sensor_command = adc.manualCommand(request.channel);
  uint16_t *words = g_v2_words;
  uint32_t *stamps = g_v2_timestamps;

  uint32_t index = 0;
  bool ok = true;
  bool masked = false;
  bool pause_pending = false;
  uint32_t pause_from = 0;
  uint32_t block_start = 0;

  // Mask interrupts for the next frame (start of a masked block). A pause at a block boundary
  // happened inside the CS-high wait of the previous frame; it is part of that frame's measured
  // period, and its length is reported.
  auto begin_block = [&]() {
    if (masked) return;
    __disable_irq();
    masked = true;
    const uint32_t now = ARM_DWT_CYCCNT;
    if (pause_pending) {
      const uint32_t pause = now - pause_from;
      if (pause > result.max_pause_cycles) result.max_pause_cycles = pause;
      pause_pending = false;
    }
    block_start = now;
  };
  // Let interrupts run between masked blocks; only called where the MUX is on Vmid.
  auto end_block = [&]() {
    pause_from = ARM_DWT_CYCCNT;
    pause_pending = true;
    __enable_irq();
    masked = false;
    if (cancelled != nullptr && cancelled()) result.cancelled = true;
  };
  // Wait `cycles` from `released`. A long wait runs with interrupts enabled; a received byte
  // ends it (the record is then discarded, no further sensor frame is started).
  auto wait_after = [&](uint32_t released, uint32_t cycles, bool long_wait) {
    if (!long_wait) {
      while (ARM_DWT_CYCCNT - released < cycles) {
      }
      return;
    }
    ++result.long_wait_frames;
    __enable_irq();
    masked = false;
    while (ARM_DWT_CYCCNT - released < cycles) {
      if (cancelled != nullptr && cancelled()) {
        result.cancelled = true;
        return;
      }
    }
  };

  if (!spi.beginLpspiSession()) return false;

  // 1. The pre-switch Vmid group: park frames at base timing, all recorded.
  for (uint16_t frame = 0; ok && !result.cancelled && frame < request.park_frames; ++frame) {
    begin_block();
    ok = runFrame(transfer, park_command, words[index], stamps[index]);
    const uint32_t released = ARM_DWT_CYCCNT;
    if (!ok) break;
    ++index;
    wait_after(released, base_wait, false);
    if (ARM_DWT_CYCCNT - block_start >= block_cycles) end_block();
  }

  // 2. The alternating pattern: sensor on even f, Vmid on odd f, all recorded. The wait after
  //    frame f follows the MUX state set at its second falling SCLK edge (command f-1).
  //    Independent duration: the counter just before each CS fall, summed in 64 bits.
  uint32_t previous_start = 0;
  for (uint32_t f = 0; ok && !result.cancelled && f < request.pattern_frames; ++f) {
    begin_block();
    const uint32_t frame_start = ARM_DWT_CYCCNT;
    if (f > 0) {
      result.pattern_cycles += frame_start - previous_start;
      ++result.pattern_intervals;
    }
    previous_start = frame_start;
    ok = runFrame(transfer, (f & 1u) ? park_command : sensor_command, words[index], stamps[index]);
    const uint32_t released = ARM_DWT_CYCCNT;
    if (!ok) break;
    ++index;
    const bool connected = (f & 1u) != 0;
    wait_after(released, connected ? wait_m : wait_l, connected ? long_m : long_l);
    // Block boundaries only in a disconnected (Vmid) wait, so a pause never lengthens T_m.
    if (masked && !connected && ARM_DWT_CYCCNT - block_start >= block_cycles) end_block();
  }

  // 3. Release to Vmid at base timing. After a cancellation inside a disconnected wait the
  //    sensor command of the last frame is still queued (one-frame pipeline): the first release
  //    frame applies it for one base frame, the next ones park the MUX on Vmid.
  begin_block();
  uint16_t scratch_word = 0;
  uint32_t scratch_ts = 0;
  bool release_ok = true;
  for (uint8_t frame = 0; release_ok && frame < kReleaseFrames + 1; ++frame) {
    if (frame == 0 && ok && !result.cancelled && request.pattern_frames > 0) {
      result.pattern_cycles += ARM_DWT_CYCCNT - previous_start;
      ++result.pattern_intervals;
    }
    release_ok = runFrame(transfer, park_command, scratch_word, scratch_ts);
    if (frame == 0) result.release_timestamp = scratch_ts;
    const uint32_t released = ARM_DWT_CYCCNT;
    while (ARM_DWT_CYCCNT - released < base_wait) {
    }
  }
  __enable_irq();
  masked = false;
  spi.endLpspiSession();

  result.n_frames = index;
  if (result.long_wait_frames) result.flags |= V2_FLAG_LONG_WAITS;
  if (result.max_pause_cycles) result.flags |= V2_FLAG_BLOCK_PAUSES;
  const uint32_t wanted = static_cast<uint32_t>(request.park_frames) + request.pattern_frames;
  if (!ok) {
    result.flags |= V2_FLAG_INCOMPLETE;
    result.timeout_errors = 1;
  }

  // Statistics after the critical sections.
  uint32_t minimum = 0xFFFFFFFFu;
  result.l_min_cycles = result.m_min_cycles = 0xFFFFFFFFu;
  for (uint32_t i = 1; i < index; ++i) {
    const uint32_t delta = stamps[i] - stamps[i - 1];
    if (delta < minimum) minimum = delta;
    if (i - 1 >= request.park_frames) {
      const uint32_t f = i - 1 - request.park_frames;
      if (f & 1u) {
        if (delta < result.m_min_cycles) result.m_min_cycles = delta;
        if (delta > result.m_max_cycles) result.m_max_cycles = delta;
      } else {
        if (delta < result.l_min_cycles) result.l_min_cycles = delta;
        if (delta > result.l_max_cycles) result.l_max_cycles = delta;
      }
    }
  }
  if (result.l_min_cycles == 0xFFFFFFFFu) result.l_min_cycles = 0;
  if (result.m_min_cycles == 0xFFFFFFFFu) result.m_min_cycles = 0;
  if (index >= 2) {
    const uint32_t min_ns = cyclesToNs(minimum, cpu_hz);
    if (min_ns < kMinFramePeriodNs) result.flags |= V2_FLAG_PERIOD_TOO_SHORT;
    const uint32_t clock_period_ns = 1000000000UL / result.spi_clock_hz;
    if (min_ns < request.first_clock_delay_ns + 13u * clock_period_ns + kMinAcquisitionNs) {
      result.flags |= V2_FLAG_ACQUISITION_SHORT;
    }
  }
  // Tags: park words are Vmid; pattern word f is the input of command f - 2.
  for (uint32_t i = 0; i < index; ++i) {
    uint8_t expected = vmid;
    if (i >= request.park_frames) {
      const uint32_t f = i - request.park_frames;
      if (f >= kLeadFrames && ((f - kLeadFrames) & 1u) == 0) expected = request.channel;
    }
    if (adc.returnedChannel(words[i]) != expected) ++result.tag_errors;
  }
  if (result.tag_errors) result.flags |= V2_FLAG_TAG_ERRORS;
  return ok && release_ok && !result.cancelled && index == wanted;
}

namespace {

uint32_t medianOf(uint32_t *values, uint16_t n) {
  for (uint16_t i = 1; i < n; ++i) {  // insertion sort, n <= kV2TimingMaxFrames
    const uint32_t v = values[i];
    uint16_t j = i;
    while (j > 0 && values[j - 1] > v) {
      values[j] = values[j - 1];
      --j;
    }
    values[j] = v;
  }
  return n ? values[n / 2] : 0;
}

uint32_t lpspiSourceHz() {
  // Same table as Teensy's SPI.beginTransaction.
  static const uint32_t clk_sel[4] = {664615384, 720000000, 528000000, 396000000};
  const uint32_t cbcmr = CCM_CBCMR;
  return clk_sel[(cbcmr >> 4) & 0x03] / (((cbcmr >> 26) & 0x07) + 1);
}

}  // namespace

bool V2Engine::measureTiming(Ads7953Adc &adc, IMXRT_LPSPI_t &port, uint16_t frames, V2Timing &timing) {
  timing = V2Timing();
  if (frames == 0 || frames > kV2TimingMaxFrames) return false;
  SpiController &spi = adc.spiController();
  const SpiController::ChipSelect &cs = adc.chipSelect();
  const uint32_t cpu_hz = F_CPU_ACTUAL;
  timing.cpu_hz = cpu_hz;
  timing.spi_clock_hz = spi.clockHz();
  timing.lpspi_src_hz = lpspiSourceHz();
  timing.frames = frames;
  const uint16_t command = adc.manualCommand(testboard_config::kDefaultVmidChannel);
  FrameContext ctx = makeContext(adc, v2MandatoryGuardNs(timing.spi_clock_hz, 25), cpu_hz);
  const uint32_t gap_cycles = nsToCycles(2000, cpu_hz);
  uint32_t cs_to_tdr[kV2TimingMaxFrames];
  uint32_t launch[kV2TimingMaxFrames];
  uint32_t start[kV2TimingMaxFrames];
  if (!spi.beginLpspiSession()) return false;
  timing.ccr = port.CCR;
  bool ok = true;
  __disable_irq();
  // Instrumentation cost: one counter read as seen between two back-to-back reads; one FSR poll.
  uint32_t overhead = 0xFFFFFFFFu, poll = 0xFFFFFFFFu;
  for (uint8_t i = 0; i < 32; ++i) {
    const uint32_t a = ARM_DWT_CYCCNT;
    const uint32_t b = ARM_DWT_CYCCNT;
    if (b - a < overhead) overhead = b - a;
    const uint32_t c = ARM_DWT_CYCCNT;
    (void)port.FSR;
    const uint32_t d = ARM_DWT_CYCCNT;
    if (d - c < poll) poll = d - c;
  }
  timing.counter_overhead = overhead;
  timing.poll = poll > overhead ? poll - overhead : 0;
  for (uint16_t i = 0; ok && i < frames; ++i) {
    // The register stores of startLpspi16, with a counter read between them.
    port.SR = LPSPI_SR_TCF;
    const uint32_t t0 = ARM_DWT_CYCCNT;
    *cs.clear = cs.mask;
    const uint32_t t1 = ARM_DWT_CYCCNT;
    port.TDR = command;
    while (port.FSR & 0x1Fu) {  // TXCOUNT: the word leaves the FIFO when the frame starts
      if (ARM_DWT_CYCCNT - t1 >= ctx.timeout_cycles) {
        ok = false;
        break;
      }
    }
    const uint32_t t3 = ARM_DWT_CYCCNT;
    while (ok && !((port.SR & LPSPI_SR_TCF) && !(port.RSR & LPSPI_RSR_RXEMPTY))) {
      if (ARM_DWT_CYCCNT - t1 >= ctx.timeout_cycles) ok = false;
    }
    if (ok) (void)port.RDR;
    *cs.set = cs.mask;
    cs_to_tdr[i] = t1 - t0;
    launch[i] = t3 - t1;
    const uint32_t released = ARM_DWT_CYCCNT;
    while (ARM_DWT_CYCCNT - released < gap_cycles) {
    }
    if (!ok) break;
    // Reference: the real frame start as runFrame uses it (timestamp read point).
    const uint32_t r0 = ARM_DWT_CYCCNT;
    uint16_t response = 0;
    uint32_t stamp = 0;
    ok = runFrame(ctx, command, response, stamp);
    start[i] = stamp - r0;
    const uint32_t after = ARM_DWT_CYCCNT;
    while (ARM_DWT_CYCCNT - after < gap_cycles) {
    }
  }
  __enable_irq();
  spi.endLpspiSession();
  if (!ok) return false;
  timing.cs_to_tdr_med = medianOf(cs_to_tdr, frames);
  timing.cs_to_tdr_min = cs_to_tdr[0];
  timing.cs_to_tdr_max = cs_to_tdr[frames - 1];
  timing.launch_med = medianOf(launch, frames);
  timing.launch_min = launch[0];
  timing.launch_max = launch[frames - 1];
  timing.start_med = medianOf(start, frames);
  timing.start_min = start[0];
  timing.start_max = start[frames - 1];
  return true;
}

}  // namespace captest
