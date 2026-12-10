#pragma once

#include <Arduino.h>

#include "Ads7953Adc.h"
#include "CapTestProtocol.h"

// capv2 (firmware 1.11.0): one sensor alternating with Vmid, with two independent added waits.
//
// Recorded frames: park_frames Vmid frames (the pre-switch Vmid group, base timing), then
// pattern_frames frames commanding sensor (even pattern index f) and Vmid (odd f). Frame f
// returns the input commanded in frame f - 2; pattern frames 0 and 1 return the last park
// results. Every frame is recorded (code word and cycle-counter timestamp) through the settled
// tail, so the transient has no unrecorded gap.
//
// Lags are chosen from the MUX state after each frame's second falling SCLK edge, which is
// the command of the previous frame (one-frame pipeline): the CS-high wait after pattern frame
// f is lag_m (sensor connected) when command f-1 selected the sensor (f odd), and lag_l
// (sensor disconnected, MUX on Vmid) otherwise. Both waits are added to the mandatory guard,
// the shortest CS-high wait that satisfies the 1 us frame period and the 325 ns acquisition.
//
// 1.12.0: lag_e renamed lag_l (disconnected wait; positional, wire-compatible). The pattern
// duration is also measured independently of the recorded timestamps: the cycle counter is read
// just before every pattern frame's CS fall and the differences are summed in 64 bits up to the
// first release frame (pattern_frames intervals), and the first release frame's timestamp is
// reported, so the host can compare the two. measureTiming() characterises the frame start in
// software (CS store, TDR store, TX FIFO launch) for the switch-delay estimate.
namespace captest {

struct V2Request {
  uint8_t adc_number = 0;
  uint8_t channel = 0;
  uint16_t park_frames = 0;
  uint32_t pattern_frames = 0;
  uint32_t lag_m_ns = 0;
  uint32_t lag_l_ns = 0;
  uint32_t first_clock_delay_ns = 25;
};

struct V2Result {
  uint32_t cpu_hz = 0;
  uint32_t spi_clock_hz = 0;
  uint32_t guard_ns = 0;
  uint32_t n_frames = 0;          // frames recorded (park + pattern when complete)
  uint16_t flags = 0;
  uint16_t timeout_errors = 0;
  uint32_t tag_errors = 0;
  uint32_t l_min_cycles = 0;      // CS period after a frame that leaves the MUX on Vmid
  uint32_t l_max_cycles = 0;
  uint32_t m_min_cycles = 0;      // CS period after a frame that connects the sensor
  uint32_t m_max_cycles = 0;
  uint32_t max_pause_cycles = 0;  // longest interrupt-enabled pause at a masked-block boundary
  uint32_t long_wait_frames = 0;  // waits run with interrupts enabled (lag above kMaxGapNs)
  uint64_t pattern_cycles = 0;    // independent: sum of pre-CS counter differences, pattern start
                                  // to the first release frame
  uint32_t pattern_intervals = 0; // intervals summed into pattern_cycles
  uint32_t release_timestamp = 0; // timestamp of the first release frame (same read point as frames)
  bool cancelled = false;
};

// Software characterisation of the frame start (capv2timing). Cycle counts; *_med is the median.
struct V2Timing {
  uint32_t cpu_hz = 0;
  uint32_t spi_clock_hz = 0;
  uint32_t lpspi_src_hz = 0;
  uint32_t ccr = 0;
  uint32_t frames = 0;
  uint32_t counter_overhead = 0;  // one cycle-counter read, seen between two back-to-back reads
  uint32_t poll = 0;              // one FSR read (counter overhead removed)
  uint32_t cs_to_tdr_min = 0, cs_to_tdr_med = 0, cs_to_tdr_max = 0;  // counter read before the CS
                                                                     // store to the read after it
  uint32_t launch_min = 0, launch_med = 0, launch_max = 0;  // after the CS store to TX FIFO empty
  uint32_t start_min = 0, start_med = 0, start_max = 0;     // the real startLpspi16 (reference)
};

static constexpr uint16_t kV2TimingMaxFrames = 64;

// Mandatory CS-high wait (ns beyond the 16 clocks) for a clock and first-clock delay, with the
// same integer arithmetic as the command checks: nominal period >= kMinFramePeriodNs and
// period >= fcd + 13 clock periods + kMinAcquisitionNs.
uint32_t v2MandatoryGuardNs(uint32_t spi_clock_hz, uint32_t first_clock_delay_ns);

class V2Engine {
 public:
  // `cancelled` is polled during interrupt-enabled waits and at block boundaries. On a
  // cancellation or a failed transfer the converter is parked and false is returned.
  bool run(Ads7953Adc &adc, const V2Request &request, V2Result &result, bool (*cancelled)());

  // Characterise the frame start on `port` (the LPSPI of `adc`) with `frames` Vmid frames.
  bool measureTiming(Ads7953Adc &adc, IMXRT_LPSPI_t &port, uint16_t frames, V2Timing &timing);

  const uint16_t *words() const;
  const uint32_t *timestamps() const;
};

}  // namespace captest
