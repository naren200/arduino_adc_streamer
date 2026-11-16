#pragma once

#include <Arduino.h>

#include "Ads7953Adc.h"
#include "CapTestProtocol.h"

namespace captest {

struct BurstRequest {
  uint8_t adc_number;  // 1..4
  uint8_t channel;
  uint16_t n_samples;
  uint32_t park_us;
  uint32_t gap_ns;
  uint32_t first_clock_delay_ns;
  bool continue_mode;  // after the connection, send "continue" instead of re-commanding the channel
  // capalt: repeat `sensor_run` channel commands then `vmid_run` Vmid commands
  // (production's Vmid-between-channels sequence). vmid_run 0 = ordinary burst.
  uint8_t sensor_run = 0;
  uint8_t vmid_run = 0;
  // capalt: when non-zero, odd cycles keep the sensor connected with this gap,
  // so one burst holds two connected times (C_total and C_share from one burst).
  uint32_t gap_long_ns = 0;
};

// capoff: a preparation phase (capalt-style cycles that charge the sensor near VD), a
// disconnected wait during which nothing is read or commanded, and a probe phase with the
// same timing. Both phases are whole numbers of sensor_run + vmid_run command cycles.
struct OffStateRequest {
  uint8_t adc_number;
  uint8_t channel;
  uint16_t prep_frames;   // commands of the preparation phase
  uint16_t probe_frames;  // commands of the probe phase
  uint32_t wait_us;
  uint32_t park_us;
  uint32_t gap_ns;
  uint32_t first_clock_delay_ns;
  uint8_t sensor_run;
  uint8_t vmid_run;
  uint32_t prep_hold_us = 0;  // additional repeated preparation, cooperative/cancellable
};

// capscope (1.8.0): a burst whose commands follow `mode`, then the hold input kept selected
// with no frames for hold_us (interrupts enabled, cancellable), then tail_frames frames on the
// hold input. mode 0: every command is Vmid (hold input Vmid); 1: every command is the channel;
// 2: channel, Vmid, channel, ... The two frames after the burst command the hold input, so the
// first tail word is the hold input sampled at the first CS fall after the hold.
struct ScopeRequest {
  uint8_t adc_number;
  uint8_t mode;
  uint8_t channel;  // 15 in mode 0
  uint16_t commands;
  uint32_t park_us;
  uint32_t gap_ns;
  uint32_t first_clock_delay_ns;
  uint32_t hold_us;
  uint8_t tail_frames;
};

// Command frame `frame` (0 = first after the park) selects the sensor.
bool commandsSensor(const BurstRequest &request, uint16_t frame);

struct BurstResult {
  uint16_t n_frames = 0;  // frames recorded (n_samples + 2 when complete)
  uint8_t n_vmid = 0;
  uint8_t flags = 0;
  uint32_t park_frames = 0;
  uint32_t period_min_cycles = 0;
  uint32_t period_sum_cycles = 0;
  uint32_t period_max_cycles = 0;
  uint16_t timeout_errors = 0;
  uint16_t tag_errors = 0;
  uint32_t cpu_hz = 0;
  uint32_t spi_clock_hz = 0;
};

struct OffStateResult;

struct ScopeResult {
  BurstResult burst;        // n_frames = commands + 2 + tail_frames when complete, else 0
  uint64_t hold_cycles = 0;  // cycle count from the last burst frame to the first tail frame
  bool cancelled = false;
};

class BurstEngine {
 public:
  // One burst: park on Vmid, connect once, sample the same channel every frame,
  // release to Vmid. Interrupts are masked while the frames run. No USB I/O.
  bool run(Ads7953Adc &adc, const BurstRequest &request, BurstResult &result);

  // capoff. `cancelled` is polled during the wait (interrupts enabled); true ends it early,
  // parks the converters and returns false with result.cancelled set. The recorded frames
  // are the preparation phase (prep_frames + 2) followed by the probe phase (probe_frames + 2).
  bool runOffState(Ads7953Adc &adc, const OffStateRequest &request, OffStateResult &result,
                   bool (*cancelled)());

  // capscope. Recorded frames: commands + 2 (burst) followed by tail_frames. `cancelled` is
  // polled during the hold; true parks the converters and returns false with result.cancelled.
  bool runScope(Ads7953Adc &adc, const ScopeRequest &request, ScopeResult &result,
                bool (*cancelled)());

  // Command Vmid for a few frames (leaves the ADC parked). Returns the tags and
  // 12-bit data of the last `count` results via out_words.
  bool park(Ads7953Adc &adc, uint16_t frames, uint16_t *out_words);

  const uint16_t *vmidWords() const { return vmid_words_; }
  const uint16_t *words() const { return words_; }
  const uint32_t *timestamps() const { return timestamps_; }

 private:
  uint16_t vmid_words_[kMaxVmidWords];
  uint16_t words_[kMaxFrames];
  uint32_t timestamps_[kMaxFrames];
};

struct OffStateResult {
  BurstResult burst;           // n_frames = prep + probe + 4 when complete, else 0
  uint64_t gap_cycles = 0;     // cycle count from the last preparation frame to the first probe
                               // frame (64 bit: it spans every wrap of the 32-bit counter)
  bool cancelled = false;
  uint64_t prep_hold_cycles = 0;
};

// Validation helpers shared with the command parser.
bool channelRouted(uint8_t adc_number, uint8_t channel);
uint32_t nominalFramePeriodNs(uint32_t spi_clock_hz, uint32_t gap_ns);
uint16_t autoSampleCount(uint8_t adc_number, uint32_t spi_clock_hz, uint32_t gap_ns);

}  // namespace captest
