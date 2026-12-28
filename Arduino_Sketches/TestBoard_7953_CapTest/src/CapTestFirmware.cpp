#include "CapTestFirmware.h"

#include <Arduino.h>
#include <SPI.h>

#include "Ads7953Adc.h"
#include "ApiProtocol.h"
#include "BurstEngine.h"
#include "CapTestProtocol.h"
#include "ConfigurableParameters.h"
#include "ScanEngine.h"
#include "SpiController.h"
#include "UsbSerialController.h"
#include "V2Engine.h"

#ifndef CAPTEST_GIT_HASH
#define CAPTEST_GIT_HASH "unknown"
#endif

// No EEPROM or flash storage is used anywhere in this firmware, so flashing
// between production and capacitance-test firmware loses nothing.

namespace captest_firmware {
namespace {

using namespace captest;

constexpr uint32_t kNoBootId = 0;

UsbSerialController g_usb;
SpiController g_spi1(SPI, testboard_config::kSpi1MisoPin,
                     testboard_config::kSpi1MosiPin, testboard_config::kSpi1SckPin);
SpiController g_spi2(SPI1, testboard_config::kSpi2MisoPin,
                     testboard_config::kSpi2MosiPin, testboard_config::kSpi2SckPin);
Ads7953Adc g_adc1(g_spi1, testboard_config::kAdc1CsPin);
Ads7953Adc g_adc2(g_spi1, testboard_config::kAdc2CsPin);
Ads7953Adc g_adc3(g_spi2, testboard_config::kAdc3CsPin);
Ads7953Adc g_adc4(g_spi2, testboard_config::kAdc4CsPin);
Ads7953Adc *g_adcs[] = {&g_adc1, &g_adc2, &g_adc3, &g_adc4};

BurstEngine g_engine;
V2Engine g_v2;
uint32_t g_v2_counter = 0;
ScanEngine g_scan;
ScanSetup g_scan_staging;
ScanSetup g_scan_setup;
bool g_scan_staged = false;      // capcfg begin seen
bool g_scan_ready = false;       // capcfg commit accepted
bool g_scan_needs_park = false;  // park the converters once the capture is over
uint32_t g_session_counter = 0;
constexpr size_t kPacketCapacity =
    kHeaderBytes + 2u * kMaxVmidWords + 2u * kMaxFrames + 4u * kMaxFrames + 2u;
uint8_t g_packet[kPacketCapacity];
uint32_t g_boot_id = kNoBootId;
uint8_t g_last_adc = 0;  // 1..4, last ADC used (for capabort re-park)

uint16_t crc16(const uint8_t *data, size_t length) {
  // CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no xorout.
  uint16_t crc = 0xFFFF;
  for (size_t index = 0; index < length; ++index) {
    crc ^= static_cast<uint16_t>(data[index]) << 8;
    for (uint8_t bit = 0; bit < 8; ++bit) {
      crc = (crc & 0x8000) ? static_cast<uint16_t>((crc << 1) ^ 0x1021)
                           : static_cast<uint16_t>(crc << 1);
    }
  }
  return crc;
}

void put16(uint8_t *dst, uint16_t value) {
  dst[0] = static_cast<uint8_t>(value);
  dst[1] = static_cast<uint8_t>(value >> 8);
}

void put32(uint8_t *dst, uint32_t value) {
  put16(dst, static_cast<uint16_t>(value));
  put16(dst + 2, static_cast<uint16_t>(value >> 16));
}

// The boot id changes on every boot: it mixes the RTC counter, the chip id and
// the cycle counter at the first host command (host timing is not reproducible).
uint32_t bootId() {
  if (g_boot_id == kNoBootId) {
    uint32_t hash = 2166136261u;
    const uint32_t parts[] = {SNVS_HPRTCMR, SNVS_HPRTCLR, HW_OCOTP_CFG0,
                              HW_OCOTP_CFG1, ARM_DWT_CYCCNT, micros()};
    for (const uint32_t part : parts) {
      for (uint8_t shift = 0; shift < 32; shift += 8) {
        hash = (hash ^ ((part >> shift) & 0xFF)) * 16777619u;
      }
    }
    g_boot_id = hash == kNoBootId ? 1u : hash;
  }
  return g_boot_id;
}

Ads7953Adc *adcFor(long adc_number) {
  if (adc_number < 1 || adc_number > testboard_config::kAdcCount) return nullptr;
  return g_adcs[adc_number - 1];
}

bool setSpiClock(uint32_t hz) {
  if (hz > kMaxSpiClockHz) return false;
  return g_spi1.setClockHz(hz) && g_spi2.setClockHz(hz);
}

// Whitespace tokenizer for the argument string (no allocation beyond String).
struct Tokens {
  String item[12];
  uint8_t count = 0;
};

Tokens tokenize(const String &arguments) {
  Tokens tokens;
  int start = 0;
  const int length = arguments.length();
  while (start < length && tokens.count < 12) {
    while (start < length && arguments.charAt(start) == ' ') ++start;
    if (start >= length) break;
    int end = start;
    while (end < length && arguments.charAt(end) != ' ') ++end;
    tokens.item[tokens.count++] = arguments.substring(start, end);
    start = end;
  }
  return tokens;
}

bool parseUnsigned(const String &text, uint32_t &value) {
  if (!text.length()) return false;
  for (unsigned index = 0; index < text.length(); ++index) {
    if (!isdigit(text.charAt(index))) return false;
  }
  const unsigned long parsed = strtoul(text.c_str(), nullptr, 10);
  if (parsed > 0xFFFFFFFEul) return false;
  value = static_cast<uint32_t>(parsed);
  return true;
}

void printStatus() {
  String build = String(__DATE__) + "_" + String(__TIME__);
  build.replace(' ', '_');
  Serial.print(F("# capstatus firmware="));
  Serial.print(kFirmwareName);
  Serial.print(F(" version="));
  Serial.print(kFirmwareVersion);
  Serial.print(F(" protocol="));
  Serial.print(kProtocolVersion);
  Serial.print(F(" git="));
  Serial.print(F(CAPTEST_GIT_HASH));
  Serial.print(F(" build="));
  Serial.print(build);
  Serial.print(F(" boot_id=0x"));
  Serial.print(bootId(), HEX);
  Serial.print(F(" uptime_ms="));
  Serial.print(millis());
  Serial.print(F(" cpu_hz="));
  Serial.print(F_CPU_ACTUAL);
  Serial.print(F(" spi_clock_hz="));
  Serial.print(g_spi1.clockHz());
  Serial.print(F(" max_samples="));
  Serial.print(kMaxSamples);
  Serial.print(F(" min_period_ns="));
  Serial.print(kMinFramePeriodNs);
  Serial.print(F(" v2_layout="));
  Serial.println(kV2Layout);
}

void printHelp() {
  Serial.println(F("# Commands are terminated by '*'."));
  Serial.println(F("# capstatus, capvmid <adc> [n], capabort, spiclock <hz <= 20000000>"));
  Serial.println(F("# capburst <adc 1-4> <channel> <samples|auto> <park_us> <gap_ns> [<first_clock_delay_ns> [<hold_mode 0|1>]]"));
  Serial.println(F("# capalt <adc 1-4> <channel> <frames> <park_us> <gap_ns> <sensor_run 1-8> <vmid_run 1-8> [<first_clock_delay_ns> [<gap_long_ns>]]"));
  Serial.println(F("# capoff <adc 1-4> <channel> <prep_frames> <wait_us <= 60000000> <probe_frames> <park_us> <gap_ns> <sensor_run 1-8> <vmid_run 1-8> [<first_clock_delay_ns> [<prep_hold_us <= 10000000>]] (frame counts are whole cycles)"));
  Serial.println(F("# capscope <adc 1-4> <mode 0 vmid|1 channel|2 channel+vmid> <channel (15 in mode 0)> <commands> <park_us> <gap_ns> <settle_us <= 60000000> <tail_frames> [<first_clock_delay_ns> [<warmup_frames 4-2000>]] (gap_ns <= 1000000; above 100000 interrupts run during the lag)"));
  Serial.println(F("# capv2 <adc 1-4> <channel> <park_frames 16-1024> <pattern_frames even> <lag_m_ns> <lag_l_ns> [<first_clock_delay_ns>] (lags <= 1000000000, added to the mandatory guard), capv2caps, capv2timing <adc 1-4> [<frames 1-64>]"));
  Serial.println(F("# capcaps, capcfg begin <gap_ns> <fcd_ns> <lag_us> 1 | route <adc> <ch> | commit, capstart [max_sweeps], capstop, capstat (continuous capture)"));
  Serial.println(F("# Binary burst reply follows '#OK' as documented in TESTBOARD_7953_CAPTEST.md"));
}

bool handleVmid(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  uint32_t adc_number = 0, count = 16;
  if (tokens.count < 1 || tokens.count > 2 || !parseUnsigned(tokens.item[0], adc_number)) {
    return false;
  }
  if (tokens.count == 2 && (!parseUnsigned(tokens.item[1], count) || count < 1 || count > 64)) {
    return false;
  }
  Ads7953Adc *adc = adcFor(adc_number);
  if (adc == nullptr) return false;
  // Two pipeline frames, then `count` Vmid readings.
  uint16_t words[66];
  if (!g_engine.park(*adc, static_cast<uint16_t>(count + 2), words)) return false;
  g_last_adc = static_cast<uint8_t>(adc_number);
  uint32_t sum = 0, minimum = 0xFFFF, maximum = 0, tag_errors = 0;
  for (uint32_t index = 2; index < count + 2; ++index) {
    const uint16_t code = adc->returnedSample(words[index]);
    sum += code;
    if (code < minimum) minimum = code;
    if (code > maximum) maximum = code;
    if (adc->returnedChannel(words[index]) != testboard_config::kDefaultVmidChannel) {
      ++tag_errors;
    }
  }
  Serial.print(F("# capvmid adc="));
  Serial.print(adc_number);
  Serial.print(F(" n="));
  Serial.print(count);
  Serial.print(F(" mean_code="));
  Serial.print(static_cast<float>(sum) / count, 3);
  Serial.print(F(" min="));
  Serial.print(minimum);
  Serial.print(F(" max="));
  Serial.print(maximum);
  Serial.print(F(" tag_errors="));
  Serial.println(tag_errors);
  return true;
}

bool handleAbort() {
  // A burst cannot be interrupted (it runs with interrupts masked and finishes
  // in a few ms), so abort only re-parks the converters on Vmid. A running
  // capture is ended first (no further chunks).
  if (g_scan.active()) g_scan.abort();
  g_scan_needs_park = false;
  bool ok = true;
  for (Ads7953Adc *adc : g_adcs) ok = g_engine.park(*adc, 4, nullptr) && ok;
  return ok;
}

void sendPacket(const BurstRequest &request, const BurstResult &result) {
  uint8_t *p = g_packet;
  memset(p, 0, kHeaderBytes);
  p[0] = kPacketMagic1;
  p[1] = kPacketMagic2;
  p[2] = kProtocolVersion;
  p[3] = kHeaderBytes;
  p[4] = request.adc_number;
  p[5] = request.channel;
  put16(p + 6, request.n_samples);
  put16(p + 8, result.n_frames);
  p[10] = result.n_vmid;
  p[11] = result.flags;
  put32(p + 12, result.cpu_hz);
  put32(p + 16, result.spi_clock_hz);
  put32(p + 20, request.gap_ns);
  put32(p + 24, request.first_clock_delay_ns);
  put32(p + 28, bootId());
  put32(p + 32, request.park_us);
  put32(p + 36, result.park_frames);
  put32(p + 40, result.period_min_cycles);
  put32(p + 44, result.period_sum_cycles);
  put32(p + 48, result.period_max_cycles);
  put16(p + 52, result.timeout_errors);
  put16(p + 54, result.tag_errors);
  size_t offset = kHeaderBytes;
  for (uint8_t index = 0; index < result.n_vmid; ++index, offset += 2) {
    put16(p + offset, g_engine.vmidWords()[index]);
  }
  for (uint16_t index = 0; index < result.n_frames; ++index, offset += 2) {
    put16(p + offset, g_engine.words()[index]);
  }
  for (uint16_t index = 0; index < result.n_frames; ++index, offset += 4) {
    put32(p + offset, g_engine.timestamps()[index]);
  }
  put16(p + offset, crc16(p, offset));
  offset += 2;
  // Written after the burst only; Serial.write has the patched core's bounded
  // wait and returns short when the host has gone away.
  g_usb.writeBinaryBlock(p, offset);
}

bool runBurst(Ads7953Adc &adc, const BurstRequest &request, const String &arguments);

// capoff <adc> <channel> <prep_frames> <wait_us> <probe_frames> <park_us> <gap_ns> <sensor_run>
//        <vmid_run> [<fcd_ns>]
// Prepare near VD with capalt-style cycles, release, wait with the sensor disconnected (no
// reads, no recharge), probe with the same cycles. One packet carries both phases; the text
// line before the acknowledgement carries the split and the 64-bit gap in cycles.
bool cancelWaitRequested() { return Serial.available() > 0; }

bool handleOffState(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  if (tokens.count < 9 || tokens.count > 11) return false;
  uint32_t adc_number = 0, channel = 0, prep = 0, wait_us = 0, probe = 0, park_us = 0;
  uint32_t gap_ns = 0, sensor_run = 0, vmid_run = 0, fcd_ns = 25;
  uint32_t prep_hold_us = 0;
  if (!parseUnsigned(tokens.item[0], adc_number) || !parseUnsigned(tokens.item[1], channel) ||
      !parseUnsigned(tokens.item[2], prep) || !parseUnsigned(tokens.item[3], wait_us) ||
      !parseUnsigned(tokens.item[4], probe) || !parseUnsigned(tokens.item[5], park_us) ||
      !parseUnsigned(tokens.item[6], gap_ns) || !parseUnsigned(tokens.item[7], sensor_run) ||
      !parseUnsigned(tokens.item[8], vmid_run)) {
    return false;
  }
  if (tokens.count >= 10 && !parseUnsigned(tokens.item[9], fcd_ns)) return false;
  if (tokens.count == 11 && !parseUnsigned(tokens.item[10], prep_hold_us)) return false;
  if (prep_hold_us > 10000000UL) return false;
  if (sensor_run < 1 || sensor_run > kMaxRunFrames || vmid_run < 1 || vmid_run > kMaxRunFrames) {
    return false;
  }
  const uint32_t cycle = sensor_run + vmid_run;
  if (prep < 2 * cycle || probe < cycle || prep % cycle != 0 || probe % cycle != 0) return false;
  if (prep + probe + 2u * kLeadFrames > kMaxFrames) return false;
  if (wait_us > kMaxOffWaitUs || park_us > kMaxParkUs || gap_ns > kMaxGapNs ||
      fcd_ns > kMaxFirstClockDelayNs) {
    return false;
  }
  if (channel > 15 || !channelRouted(adc_number, channel)) return false;
  Ads7953Adc *adc = adcFor(adc_number);
  if (adc == nullptr) return false;

  const uint32_t clock_hz = adc->spiController().clockHz();
  const uint32_t period_ns = nominalFramePeriodNs(clock_hz, gap_ns);
  if (period_ns < kMinFramePeriodNs) return false;
  const uint32_t clock_period_ns = 1000000000UL / clock_hz;
  if (period_ns < fcd_ns + 13u * clock_period_ns + kMinAcquisitionNs) return false;
  // Each phase masks interrupts on its own; the wait does not.
  const uint64_t prep_us = static_cast<uint64_t>(park_us) +
                           static_cast<uint64_t>(prep + 12u) * period_ns / 1000u;
  const uint64_t probe_us = static_cast<uint64_t>(probe + kProbeParkFrames + 12u) * period_ns / 1000u;
  if (prep_us > kMaxCriticalUs || probe_us > kMaxCriticalUs) return false;

  OffStateRequest request;
  request.adc_number = static_cast<uint8_t>(adc_number);
  request.channel = static_cast<uint8_t>(channel);
  request.prep_frames = static_cast<uint16_t>(prep);
  request.probe_frames = static_cast<uint16_t>(probe);
  request.wait_us = wait_us;
  request.park_us = park_us;
  request.gap_ns = gap_ns;
  request.first_clock_delay_ns = fcd_ns;
  request.sensor_run = static_cast<uint8_t>(sensor_run);
  request.vmid_run = static_cast<uint8_t>(vmid_run);
  request.prep_hold_us = prep_hold_us;

  OffStateResult result;
  g_last_adc = request.adc_number;
  const bool complete = g_engine.runOffState(*adc, request, result, cancelWaitRequested);
  Serial.print(F("# capoff prep="));
  Serial.print(prep);
  Serial.print(F(" probe="));
  Serial.print(probe);
  Serial.print(F(" sensor_run="));
  Serial.print(sensor_run);
  Serial.print(F(" vmid_run="));
  Serial.print(vmid_run);
  Serial.print(F(" wait_us="));
  Serial.print(wait_us);
  Serial.print(F(" gap_hi="));
  Serial.print(static_cast<uint32_t>(result.gap_cycles >> 32));
  Serial.print(F(" gap_lo="));
  Serial.print(static_cast<uint32_t>(result.gap_cycles & 0xFFFFFFFFu));
  Serial.print(F(" probe_park="));
  Serial.print(kProbeParkFrames);
  Serial.print(F(" prep_hold_us="));
  Serial.print(prep_hold_us);
  Serial.print(F(" prep_hold_hi="));
  Serial.print(static_cast<uint32_t>(result.prep_hold_cycles >> 32));
  Serial.print(F(" prep_hold_lo="));
  Serial.print(static_cast<uint32_t>(result.prep_hold_cycles & 0xFFFFFFFFu));
  Serial.println(result.cancelled ? F(" cancelled=1") : F(""));
  g_usb.writeAck(complete, arguments);
  if (result.cancelled) return true;  // no packet: the host asked to stop
  BurstRequest packet_request;
  packet_request.adc_number = request.adc_number;
  packet_request.channel = request.channel;
  packet_request.n_samples = request.prep_frames;
  packet_request.park_us = park_us;
  packet_request.gap_ns = gap_ns;
  packet_request.first_clock_delay_ns = fcd_ns;
  sendPacket(packet_request, result.burst);
  return true;  // ack already written
}

// capscope <adc> <mode 0|1|2> <channel> <commands> <park_us> <gap_ns> <settle_us> <tail_frames>
//          [<fcd_ns>]
// Scope test (1.9.0): park on Vmid, then one continuous command pattern (mode 0 Vmid only with
// channel 15; 1 the channel every frame; 2 channel and Vmid alternating). The first commands + 2
// frames are recorded, the pattern runs on unrecorded for settle_us (cancellable between batches),
// then tail_frames frames are recorded: the settled baseline group, right after one uninterrupted
// pre-roll batch in the same masked block. One packet; the text line
// before the acknowledgement carries the 64-bit settling time in cycles.
// 1.10.0: optional <warmup_frames> after <fcd_ns> (minimum Vmid park frames, 4-2000, default 4),
// and gap_ns up to 1 ms; above kMaxGapNs the frames run in long-lag mode (interrupts enabled
// during each lag wait) and the 20 ms masked-block checks do not apply.
bool handleScope(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  if (tokens.count < 8 || tokens.count > 10) return false;
  uint32_t adc_number = 0, mode = 0, channel = 0, commands = 0, park_us = 0, gap_ns = 0;
  uint32_t settle_us = 0, tail = 0, fcd_ns = 25, warmup = kMinWarmupFrames;
  if (!parseUnsigned(tokens.item[0], adc_number) || !parseUnsigned(tokens.item[1], mode) ||
      !parseUnsigned(tokens.item[2], channel) || !parseUnsigned(tokens.item[3], commands) ||
      !parseUnsigned(tokens.item[4], park_us) || !parseUnsigned(tokens.item[5], gap_ns) ||
      !parseUnsigned(tokens.item[6], settle_us) || !parseUnsigned(tokens.item[7], tail)) {
    return false;
  }
  if (tokens.count >= 9 && !parseUnsigned(tokens.item[8], fcd_ns)) return false;
  if (tokens.count == 10 && !parseUnsigned(tokens.item[9], warmup)) return false;
  if (warmup < kMinWarmupFrames || warmup > kMaxWarmupFrames) return false;
  if (mode > 2) return false;
  if (mode == 0 ? channel != testboard_config::kDefaultVmidChannel
                : (channel > 15 || !channelRouted(adc_number, channel))) {
    return false;
  }
  Ads7953Adc *adc = adcFor(adc_number);
  if (adc == nullptr) return false;
  if (tail < 1 || commands < 8 || commands + kLeadFrames + tail > kMaxFrames) return false;
  if (settle_us > kMaxScopeSettleUs || park_us > kMaxParkUs || gap_ns > kMaxScopeGapNs ||
      fcd_ns > kMaxFirstClockDelayNs) {
    return false;
  }
  const uint32_t clock_hz = adc->spiController().clockHz();
  const uint32_t period_ns = nominalFramePeriodNs(clock_hz, gap_ns);
  if (period_ns < kMinFramePeriodNs) return false;
  const uint32_t clock_period_ns = 1000000000UL / clock_hz;
  if (period_ns < fcd_ns + 13u * clock_period_ns + kMinAcquisitionNs) return false;
  const bool long_lag = gap_ns > kMaxGapNs;
  if (!long_lag) {
    // The burst and the tail mask interrupts on their own; the settling run in short batches.
    // The park lasts park_us or the warmup frames, whichever is longer.
    const uint64_t warmup_us = static_cast<uint64_t>(warmup) * period_ns / 1000u;
    const uint64_t park_eff_us = warmup_us > park_us ? warmup_us : park_us;
    const uint64_t burst_us = park_eff_us + static_cast<uint64_t>(commands + 12u) * period_ns / 1000u;
    // The tail shares its masked block with the pre-roll (one settling batch).
    const uint64_t tail_us = static_cast<uint64_t>(tail + 12u) * period_ns / 1000u + kScopeBatchUs;
    if (burst_us > kMaxCriticalUs || tail_us > kMaxCriticalUs) return false;
  }

  ScopeRequest request;
  request.adc_number = static_cast<uint8_t>(adc_number);
  request.mode = static_cast<uint8_t>(mode);
  request.channel = static_cast<uint8_t>(channel);
  request.commands = static_cast<uint16_t>(commands);
  request.park_us = park_us;
  request.gap_ns = gap_ns;
  request.first_clock_delay_ns = fcd_ns;
  request.settle_us = settle_us;
  request.tail_frames = static_cast<uint16_t>(tail);
  request.warmup_frames = static_cast<uint16_t>(warmup);

  ScopeResult result;
  g_last_adc = request.adc_number;
  const bool complete = g_engine.runScope(*adc, request, result, cancelWaitRequested);
  Serial.print(F("# capscope mode="));
  Serial.print(mode);
  Serial.print(F(" commands="));
  Serial.print(commands);
  Serial.print(F(" tail="));
  Serial.print(tail);
  Serial.print(F(" settle_us="));
  Serial.print(settle_us);
  Serial.print(F(" settle_hi="));
  Serial.print(static_cast<uint32_t>(result.settle_cycles >> 32));
  Serial.print(F(" settle_lo="));
  Serial.print(static_cast<uint32_t>(result.settle_cycles & 0xFFFFFFFFu));
  Serial.print(F(" settle_frames="));
  Serial.print(result.settle_frames);
  Serial.print(F(" tail_first="));
  Serial.print(result.tail_first);
  Serial.print(F(" preroll_frames="));
  Serial.print(result.preroll_frames);
  Serial.print(F(" preroll_cycles="));
  Serial.print(result.preroll_cycles);
  Serial.print(F(" pause_max_cycles="));
  Serial.print(result.pause_max_cycles);
  Serial.print(F(" warmup="));
  Serial.print(warmup);
  Serial.print(F(" park_frames="));
  Serial.print(result.burst.park_frames);
  Serial.print(F(" long_lag="));
  Serial.print(result.long_lag ? 1 : 0);
  Serial.println(result.cancelled ? F(" cancelled=1") : F(""));
  g_usb.writeAck(complete, arguments);
  if (result.cancelled) return true;  // no packet: the host asked to stop
  BurstRequest packet_request;
  packet_request.adc_number = request.adc_number;
  packet_request.channel = request.channel;
  packet_request.n_samples = request.commands;
  packet_request.park_us = park_us;
  packet_request.gap_ns = gap_ns;
  packet_request.first_clock_delay_ns = fcd_ns;
  sendPacket(packet_request, result.burst);
  return true;  // ack already written
}

// ------------------------------------------------------------------------- capv2 (1.11.0)
void handleV2Caps() {
  Serial.print(F("# capv2caps layout="));
  Serial.print(kV2Layout);
  Serial.print(F(" max_frames="));
  Serial.print(kV2MaxFrames);
  Serial.print(F(" frames_per_chunk="));
  Serial.print(kV2FramesPerChunk);
  Serial.print(F(" min_park="));
  Serial.print(kV2MinParkFrames);
  Serial.print(F(" max_park="));
  Serial.print(kV2MaxParkFrames);
  Serial.print(F(" max_lag_ns="));
  Serial.print(kV2MaxLagNs);
  Serial.print(F(" long_wait_ns="));
  Serial.print(kMaxGapNs);
  Serial.print(F(" block_us="));
  Serial.print(kV2BlockUs);
  Serial.print(F(" max_run_s="));
  Serial.print(static_cast<uint32_t>(kV2MaxRunUs / 1000000ULL));
  Serial.println(F(" lags=independent switch_edge=second_falling spi_mode=0 timing=1 batch=1"));
}

IMXRT_LPSPI_t &lpspiFor(Ads7953Adc &adc) {
  return &adc.spiController() == &g_spi1 ? IMXRT_LPSPI4_S : IMXRT_LPSPI3_S;
}

uint32_t lpspiSourceHzNow() {
  static const uint32_t clk_sel[4] = {664615384, 720000000, 528000000, 396000000};
  const uint32_t cbcmr = CCM_CBCMR;
  return clk_sel[(cbcmr >> 4) & 0x03] / (((cbcmr >> 26) & 0x07) + 1);
}

// capv2timing <adc> [<frames>]: software characterisation of the frame start (cycle counts).
bool handleV2Timing(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  if (tokens.count < 1 || tokens.count > 2) return false;
  uint32_t adc_number = 0, frames = 32;
  if (!parseUnsigned(tokens.item[0], adc_number)) return false;
  if (tokens.count == 2 && !parseUnsigned(tokens.item[1], frames)) return false;
  if (frames == 0 || frames > kV2TimingMaxFrames) return false;
  Ads7953Adc *adc = adcFor(adc_number);
  if (adc == nullptr) return false;
  V2Timing timing;
  if (!g_v2.measureTiming(*adc, lpspiFor(*adc), static_cast<uint16_t>(frames), timing)) return false;
  g_last_adc = static_cast<uint8_t>(adc_number);
  Serial.print(F("# capv2timing layout="));
  Serial.print(kV2Layout);
  Serial.print(F(" adc="));
  Serial.print(adc_number);
  Serial.print(F(" cpu_hz="));
  Serial.print(timing.cpu_hz);
  Serial.print(F(" spi_clock_hz="));
  Serial.print(timing.spi_clock_hz);
  Serial.print(F(" lpspi_src_hz="));
  Serial.print(timing.lpspi_src_hz);
  Serial.print(F(" ccr=0x"));
  Serial.print(timing.ccr, HEX);
  Serial.print(F(" frames="));
  Serial.print(timing.frames);
  Serial.print(F(" counter_overhead_cycles="));
  Serial.print(timing.counter_overhead);
  Serial.print(F(" poll_cycles="));
  Serial.print(timing.poll);
  Serial.print(F(" cs_to_tdr_min="));
  Serial.print(timing.cs_to_tdr_min);
  Serial.print(F(" cs_to_tdr_med="));
  Serial.print(timing.cs_to_tdr_med);
  Serial.print(F(" cs_to_tdr_max="));
  Serial.print(timing.cs_to_tdr_max);
  Serial.print(F(" launch_min="));
  Serial.print(timing.launch_min);
  Serial.print(F(" launch_med="));
  Serial.print(timing.launch_med);
  Serial.print(F(" launch_max="));
  Serial.print(timing.launch_max);
  Serial.print(F(" start_min="));
  Serial.print(timing.start_min);
  Serial.print(F(" start_med="));
  Serial.print(timing.start_med);
  Serial.print(F(" start_max="));
  Serial.println(timing.start_max);
  return true;
}

void putV2ChunkHeader(uint8_t *p, uint8_t kind, uint16_t total, uint16_t sequence, uint32_t run_id,
                      uint32_t extra) {
  p[0] = kV2Magic1;
  p[1] = kV2Magic2;
  p[2] = kV2Layout;
  p[3] = kind;
  put16(p + 4, total);
  put16(p + 6, sequence);
  put32(p + 8, run_id);
  put32(p + 12, extra);
}

void sendV2(const V2Request &request, const V2Result &result, uint32_t run_id) {
  const uint32_t n_frames = result.n_frames;
  const uint16_t chunks =
      static_cast<uint16_t>((n_frames + kV2FramesPerChunk - 1) / kV2FramesPerChunk);
  uint8_t *p = g_packet;
  const uint16_t header_total = kV2ChunkHeaderBytes + kV2RunHeaderPayloadBytes + 2;
  memset(p, 0, header_total);
  putV2ChunkHeader(p, kV2KindRunHeader, header_total, 0, run_id, n_frames);
  uint8_t *h = p + kV2ChunkHeaderBytes;
  h[0] = request.adc_number;
  h[1] = request.channel;
  put16(h + 2, result.flags);
  put32(h + 4, result.cpu_hz);
  put32(h + 8, result.spi_clock_hz);
  put32(h + 12, request.first_clock_delay_ns);
  put32(h + 16, result.guard_ns);
  put32(h + 20, request.lag_m_ns);
  put32(h + 24, request.lag_l_ns);
  put32(h + 28, bootId());
  put16(h + 32, request.park_frames);
  put16(h + 34, kV2FramesPerChunk);
  put32(h + 36, request.pattern_frames);
  put32(h + 40, n_frames);
  put16(h + 44, chunks);
  put16(h + 46, result.timeout_errors);
  put32(h + 48, result.tag_errors);
  put32(h + 52, result.l_min_cycles);
  put32(h + 56, result.l_max_cycles);
  put32(h + 60, result.m_min_cycles);
  put32(h + 64, result.m_max_cycles);
  put32(h + 68, result.max_pause_cycles);
  put32(h + 72, kV2BlockUs);
  put32(h + 76, result.long_wait_frames);
  put16(p + header_total - 2, crc16(p, header_total - 2));
  g_usb.writeBinaryBlock(p, header_total);
  for (uint16_t chunk = 0; chunk < chunks; ++chunk) {
    const uint32_t first = static_cast<uint32_t>(chunk) * kV2FramesPerChunk;
    const uint32_t count = n_frames - first < kV2FramesPerChunk ? n_frames - first : kV2FramesPerChunk;
    const uint16_t total = static_cast<uint16_t>(kV2ChunkHeaderBytes + 6u * count + 2u);
    putV2ChunkHeader(p, kV2KindFrames, total, static_cast<uint16_t>(chunk + 1), run_id, first);
    size_t offset = kV2ChunkHeaderBytes;
    for (uint32_t i = 0; i < count; ++i, offset += 2) put16(p + offset, g_v2.words()[first + i]);
    for (uint32_t i = 0; i < count; ++i, offset += 4) put32(p + offset, g_v2.timestamps()[first + i]);
    put16(p + offset, crc16(p, offset));
    g_usb.writeBinaryBlock(p, total);
  }
}

// capv2 <adc> <channel> <park_frames> <pattern_frames> <lag_m_ns> <lag_l_ns> [<fcd_ns>]
// The reply is one info line, the acknowledgement and then (unless cancelled or rejected) the
// run header chunk and the frame chunks. A transfer failure is acknowledged #NOT_OK but still
// sends the frames recorded so far with V2_FLAG_INCOMPLETE.
bool handleV2(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  if (tokens.count < 6 || tokens.count > 7) return false;
  uint32_t adc_number = 0, channel = 0, park = 0, pattern = 0, lag_m = 0, lag_l = 0, fcd_ns = 25;
  if (!parseUnsigned(tokens.item[0], adc_number) || !parseUnsigned(tokens.item[1], channel) ||
      !parseUnsigned(tokens.item[2], park) || !parseUnsigned(tokens.item[3], pattern) ||
      !parseUnsigned(tokens.item[4], lag_m) || !parseUnsigned(tokens.item[5], lag_l)) {
    return false;
  }
  if (tokens.count == 7 && !parseUnsigned(tokens.item[6], fcd_ns)) return false;
  if (channel > 15 || !channelRouted(adc_number, channel)) return false;
  Ads7953Adc *adc = adcFor(adc_number);
  if (adc == nullptr) return false;
  if (park < kV2MinParkFrames || park > kV2MaxParkFrames) return false;
  if (pattern < kV2MinPatternFrames || (pattern & 1u) || park + pattern > kV2MaxFrames) return false;
  if (lag_m > kV2MaxLagNs || lag_l > kV2MaxLagNs || fcd_ns > kMaxFirstClockDelayNs) return false;
  const uint32_t clock_hz = adc->spiController().clockHz();
  if (clock_hz == 0 || clock_hz > kMaxSpiClockHz) return false;
  const uint32_t guard_ns = v2MandatoryGuardNs(clock_hz, fcd_ns);
  const uint32_t base_ns = nominalFramePeriodNs(clock_hz, guard_ns);
  const uint32_t clock_period_ns = 1000000000UL / clock_hz;
  // Satisfied by construction of the guard; checked like every other command.
  if (base_ns < kMinFramePeriodNs || base_ns < fcd_ns + 13u * clock_period_ns + kMinAcquisitionNs) {
    return false;
  }
  const uint64_t run_ns = static_cast<uint64_t>(park) * base_ns +
                          static_cast<uint64_t>(pattern / 2u) * (2ull * base_ns + lag_m + lag_l);
  if (run_ns / 1000ULL > kV2MaxRunUs) return false;

  V2Request request;
  request.adc_number = static_cast<uint8_t>(adc_number);
  request.channel = static_cast<uint8_t>(channel);
  request.park_frames = static_cast<uint16_t>(park);
  request.pattern_frames = pattern;
  request.lag_m_ns = lag_m;
  request.lag_l_ns = lag_l;
  request.first_clock_delay_ns = fcd_ns;
  V2Result result;
  g_last_adc = request.adc_number;
  ++g_v2_counter;
  uint32_t run_id = (bootId() * 2654435761u) ^ (g_v2_counter * 40503u) ^ micros();
  if (run_id == 0) run_id = 1;
  const bool complete = g_v2.run(*adc, request, result, cancelWaitRequested);
  if (!complete) {
    // Leave every converter parked after a cancelled or failed run.
    for (Ads7953Adc *each : g_adcs) g_engine.park(*each, 4, nullptr);
  }
  const uint16_t chunks =
      static_cast<uint16_t>((result.n_frames + kV2FramesPerChunk - 1) / kV2FramesPerChunk);
  Serial.print(F("# capv2 layout="));
  Serial.print(kV2Layout);
  Serial.print(F(" run=0x"));
  Serial.print(run_id, HEX);
  Serial.print(F(" adc="));
  Serial.print(adc_number);
  Serial.print(F(" channel="));
  Serial.print(channel);
  Serial.print(F(" park="));
  Serial.print(park);
  Serial.print(F(" pattern="));
  Serial.print(pattern);
  Serial.print(F(" lag_m_ns="));
  Serial.print(lag_m);
  Serial.print(F(" lag_l_ns="));
  Serial.print(lag_l);
  Serial.print(F(" guard_ns="));
  Serial.print(result.guard_ns);
  Serial.print(F(" fcd_ns="));
  Serial.print(fcd_ns);
  Serial.print(F(" spi_clock_hz="));
  Serial.print(result.spi_clock_hz);
  Serial.print(F(" frames="));
  Serial.print(result.n_frames);
  Serial.print(F(" chunks="));
  Serial.print(chunks);
  Serial.print(F(" frames_per_chunk="));
  Serial.print(kV2FramesPerChunk);
  Serial.print(F(" max_pause_cycles="));
  Serial.print(result.max_pause_cycles);
  Serial.print(F(" long_waits="));
  Serial.print(result.long_wait_frames);
  Serial.print(F(" ccr=0x"));
  Serial.print(lpspiFor(*adc).CCR, HEX);
  Serial.print(F(" lpspi_src_hz="));
  Serial.print(lpspiSourceHzNow());
  Serial.print(F(" pattern_cycles_hi="));
  Serial.print(static_cast<uint32_t>(result.pattern_cycles >> 32));
  Serial.print(F(" pattern_cycles_lo="));
  Serial.print(static_cast<uint32_t>(result.pattern_cycles & 0xFFFFFFFFu));
  Serial.print(F(" pattern_intervals="));
  Serial.print(result.pattern_intervals);
  Serial.print(F(" release_ts="));
  Serial.print(result.release_timestamp);
  Serial.println(result.cancelled ? F(" cancelled=1") : F(""));
  g_usb.writeAck(complete, arguments);
  if (result.cancelled) return true;  // no record: the host asked to stop
  sendV2(request, result, run_id);
  return true;  // ack already written
}

bool handleBurst(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  if (tokens.count < 5 || tokens.count > 7) return false;
  uint32_t adc_number = 0, channel = 0, park_us = 0, gap_ns = 0, fcd_ns = 25, hold_mode = 0;
  if (!parseUnsigned(tokens.item[0], adc_number) ||
      !parseUnsigned(tokens.item[1], channel) ||
      !parseUnsigned(tokens.item[3], park_us) ||
      !parseUnsigned(tokens.item[4], gap_ns)) {
    return false;
  }
  if (tokens.count >= 6 && !parseUnsigned(tokens.item[5], fcd_ns)) return false;
  if (tokens.count == 7 && (!parseUnsigned(tokens.item[6], hold_mode) || hold_mode > 1)) return false;
  if (channel > 15 || !channelRouted(adc_number, channel)) return false;
  Ads7953Adc *adc = adcFor(adc_number);
  if (adc == nullptr) return false;
  if (park_us > kMaxParkUs || gap_ns > kMaxGapNs || fcd_ns > kMaxFirstClockDelayNs) {
    return false;
  }

  uint32_t n_samples = 0;
  if (tokens.item[2] == "auto") {
    n_samples = autoSampleCount(adc_number, adc->spiController().clockHz(), gap_ns);
  } else if (!parseUnsigned(tokens.item[2], n_samples)) {
    return false;
  }
  if (n_samples > kMaxSamples) return false;  // before the 16-bit narrowing

  BurstRequest request;
  request.adc_number = static_cast<uint8_t>(adc_number);
  request.channel = static_cast<uint8_t>(channel);
  request.n_samples = static_cast<uint16_t>(n_samples);
  request.park_us = park_us;
  request.gap_ns = gap_ns;
  request.first_clock_delay_ns = fcd_ns;
  request.continue_mode = hold_mode == 1;
  return runBurst(*adc, request, arguments);
}

// capalt <adc> <channel> <frames> <park_us> <gap_ns> <sensor_run> <vmid_run> [<fcd_ns> [<gap_long_ns>]]
// Same burst, but the commands repeat sensor_run x channel, vmid_run x Vmid
// after the park, like production with Vmid between channels. gap_long_ns
// (1.3.0, 0 = off) stretches the connected frames of every second cycle.
bool handleAlternate(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  if (tokens.count < 7 || tokens.count > 9) return false;
  uint32_t adc_number = 0, channel = 0, n_samples = 0, park_us = 0, gap_ns = 0;
  uint32_t sensor_run = 0, vmid_run = 0, fcd_ns = 25, gap_long_ns = 0;
  if (!parseUnsigned(tokens.item[0], adc_number) ||
      !parseUnsigned(tokens.item[1], channel) ||
      !parseUnsigned(tokens.item[2], n_samples) ||
      !parseUnsigned(tokens.item[3], park_us) ||
      !parseUnsigned(tokens.item[4], gap_ns) ||
      !parseUnsigned(tokens.item[5], sensor_run) ||
      !parseUnsigned(tokens.item[6], vmid_run)) {
    return false;
  }
  if (tokens.count >= 8 && !parseUnsigned(tokens.item[7], fcd_ns)) return false;
  if (tokens.count == 9 && !parseUnsigned(tokens.item[8], gap_long_ns)) return false;
  if (sensor_run < 1 || sensor_run > kMaxRunFrames || vmid_run < 1 || vmid_run > kMaxRunFrames) {
    return false;
  }
  if (channel > 15 || !channelRouted(adc_number, channel)) return false;
  Ads7953Adc *adc = adcFor(adc_number);
  if (adc == nullptr) return false;
  // The long gap must not be shorter: the period limits are checked on gap_ns.
  if (gap_long_ns != 0 && gap_long_ns < gap_ns) return false;
  if (park_us > kMaxParkUs || gap_ns > kMaxGapNs || gap_long_ns > kMaxGapNs ||
      fcd_ns > kMaxFirstClockDelayNs) {
    return false;
  }

  BurstRequest request;
  request.adc_number = static_cast<uint8_t>(adc_number);
  request.channel = static_cast<uint8_t>(channel);
  if (n_samples > kMaxSamples) return false;  // before the 16-bit narrowing
  request.n_samples = static_cast<uint16_t>(n_samples);
  request.park_us = park_us;
  request.gap_ns = gap_ns;
  request.first_clock_delay_ns = fcd_ns;
  request.continue_mode = false;
  request.sensor_run = static_cast<uint8_t>(sensor_run);
  request.vmid_run = static_cast<uint8_t>(vmid_run);
  request.gap_long_ns = gap_long_ns;
  return runBurst(*adc, request, arguments);
}

// Shared limits, the burst itself and the reply of capburst and capalt.
bool runBurst(Ads7953Adc &adc, const BurstRequest &request, const String &arguments) {
  if (request.n_samples < 8 || request.n_samples > kMaxSamples) return false;

  // Frame period and acquisition limits (nominal; measured values are reported).
  const uint32_t clock_hz = adc.spiController().clockHz();
  const uint32_t period_ns = nominalFramePeriodNs(clock_hz, request.gap_ns);
  if (period_ns < kMinFramePeriodNs) return false;
  const uint32_t clock_period_ns = 1000000000UL / clock_hz;
  if (period_ns < request.first_clock_delay_ns + 13u * clock_period_ns + kMinAcquisitionNs) {
    return false;
  }
  // Bounded as if every frame used the longer gap.
  const uint32_t longest_ns =
      request.gap_long_ns > request.gap_ns ? nominalFramePeriodNs(clock_hz, request.gap_long_ns) : period_ns;
  const uint64_t critical_us =
      static_cast<uint64_t>(request.park_us) +
      static_cast<uint64_t>(request.n_samples + 12u) * longest_ns / 1000u;
  if (critical_us > kMaxCriticalUs) return false;

  BurstResult result;
  g_last_adc = request.adc_number;
  const bool complete = g_engine.run(adc, request, result);
  // Acknowledge first, then the packet; an incomplete burst still returns its
  // partial data with FLAG_INCOMPLETE but is acknowledged as #NOT_OK.
  g_usb.writeAck(complete, arguments);
  sendPacket(request, result);
  return true;  // ack already written
}


// ---------------------------------------------------------------- continuous capture
// capcaps | capcfg begin/route/commit | capstart | capstop | capstat (capture protocol 1).
void handleCapCaps() {
  Serial.print(F("# capcaps capture="));
  Serial.print(kCaptureProtocol);
  Serial.print(F(" chunk="));
  Serial.print(kCaptureChunkVersion);
  Serial.print(F(" max_routes="));
  Serial.print(kMaxScanRoutes);
  Serial.print(F(" sweeps_per_chunk="));
  Serial.print(kMaxSweepsPerChunk);
  Serial.print(F(" ring_sweeps="));
  Serial.print(kRingSweeps);
  Serial.print(F(" max_chunk_bytes="));
  Serial.print(kMaxChunkBytes);
  Serial.println(F(" route_filter=1"));
}

bool handleCapCfg(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  if (tokens.count < 1 || g_scan.active()) return false;
  if (tokens.item[0] == "begin") {
    uint32_t gap_ns = 0, fcd_ns = 0, lag_us = 0, vmid_frames = 0;
    if (tokens.count != 5 || !parseUnsigned(tokens.item[1], gap_ns) ||
        !parseUnsigned(tokens.item[2], fcd_ns) || !parseUnsigned(tokens.item[3], lag_us) ||
        !parseUnsigned(tokens.item[4], vmid_frames)) {
      return false;
    }
    // Capture protocol 1 resets with exactly one Vmid frame per route.
    if (vmid_frames != 1 || gap_ns > kMaxGapNs || fcd_ns > kMaxFirstClockDelayNs ||
        lag_us > kMaxScanLagUs) {
      return false;
    }
    g_scan_staging = ScanSetup();
    g_scan_staging.gap_ns = gap_ns;
    g_scan_staging.first_clock_delay_ns = fcd_ns;
    g_scan_staging.lag_us = lag_us;
    g_scan_staged = true;
    g_scan_ready = false;
    return true;
  }
  if (tokens.item[0] == "route") {
    uint32_t adc_number = 0, channel = 0;
    if (!g_scan_staged || tokens.count != 3 || !parseUnsigned(tokens.item[1], adc_number) ||
        !parseUnsigned(tokens.item[2], channel)) {
      return false;
    }
    if (channel > 15 || !channelRouted(adc_number, channel) ||
        g_scan_staging.n_routes >= kMaxScanRoutes) {
      return false;
    }
    g_scan_staging.adc[g_scan_staging.n_routes] = static_cast<uint8_t>(adc_number);
    g_scan_staging.channel[g_scan_staging.n_routes] = static_cast<uint8_t>(channel);
    ++g_scan_staging.n_routes;
    g_scan_ready = false;
    return true;
  }
  if (tokens.item[0] == "emit") {
    uint32_t index = 0;
    if (!g_scan_staged || tokens.count != 2 || !parseUnsigned(tokens.item[1], index) ||
        index >= g_scan_staging.n_routes || g_scan_staging.n_emit >= kMaxScanRoutes ||
        (g_scan_staging.n_emit && index <= g_scan_staging.emit[g_scan_staging.n_emit - 1])) return false;
    g_scan_staging.emit[g_scan_staging.n_emit++] = static_cast<uint8_t>(index);
    g_scan_ready = false;
    return true;
  }
  if (tokens.item[0] == "commit") {
    if (!g_scan_staged || tokens.count != 1 ||
        !ScanEngine::valid(g_scan_staging, g_spi1.clockHz())) {
      return false;
    }
    g_scan_setup = g_scan_staging;
    g_scan_ready = true;
    const uint32_t frames = ScanEngine::framesPerSweep(g_scan_setup);
    Serial.print(F("# capcfg routes="));
    Serial.print(g_scan_setup.n_routes);
    Serial.print(F(" record_routes="));
    Serial.print(g_scan_setup.n_emit ? g_scan_setup.n_emit : g_scan_setup.n_routes);
    Serial.print(F(" blocks="));
    Serial.print(ScanEngine::blockCount(g_scan_setup));
    Serial.print(F(" frames_per_sweep="));
    Serial.print(frames);
    Serial.print(F(" sweep_ns="));
    Serial.println(static_cast<uint32_t>(
        static_cast<uint64_t>(frames) * nominalFramePeriodNs(g_spi1.clockHz(), g_scan_setup.gap_ns)));
    return true;
  }
  return false;
}

bool handleCapStart(const String &arguments) {
  const Tokens tokens = tokenize(arguments);
  uint32_t max_sweeps = 0;
  if (tokens.count > 1 || (tokens.count == 1 && !parseUnsigned(tokens.item[0], max_sweeps))) {
    return false;
  }
  if (!g_scan_ready || g_scan.active() ||
      !ScanEngine::valid(g_scan_setup, g_spi1.clockHz())) {
    return false;
  }
  ++g_session_counter;
  uint32_t session = bootId() * 2654435761u;
  session ^= g_session_counter * 7919u;
  session ^= micros();
  g_scan.begin(g_scan_setup, session == 0 ? 1u : session, bootId(), max_sweeps);
  g_scan_needs_park = true;
  return true;  // acknowledged by the caller; the main loop then streams chunks
}

void pumpScanUsb() {
  const uint8_t *data = nullptr;
  uint16_t length = 0;
  while (g_scan.nextChunk(data, length)) {
    const UsbSerialController::FrameWrite result = g_usb.tryWriteBinaryBlock(data, length);
    if (result == UsbSerialController::FrameWrite::Sent) {
      g_scan.chunkSent();
    } else if (result == UsbSerialController::FrameWrite::Error) {
      g_scan.transferError();  // the chunk is lost; its sequence number leaves a visible gap
      g_scan.chunkSent();
    } else {
      break;  // USB buffers full or host absent: keep the chunk and try again
    }
  }
}

bool handleCapStop() {
  if (g_scan.running()) g_scan.requestStop();
  const uint32_t started = millis();
  while (g_scan.active() && millis() - started < 1500) pumpScanUsb();
  if (g_scan.active()) g_scan.abort();  // the host is not draining: give up
  bool ok = true;
  for (Ads7953Adc *adc : g_adcs) ok = g_engine.park(*adc, 4, nullptr) && ok;
  g_scan_needs_park = false;
  return ok;
}

void handleCapStat() {
  const ScanState state = g_scan.state();
  Serial.print(F("# capstat state="));
  Serial.print(state == ScanState::Running ? F("running")
               : state == ScanState::Draining ? F("draining") : F("idle"));
  Serial.print(F(" session=0x"));
  Serial.print(g_scan.session(), HEX);
  Serial.print(F(" sweeps="));
  Serial.print(g_scan.sweeps());
  Serial.print(F(" chunks="));
  Serial.print(g_scan.chunks());
  Serial.print(F(" dropped="));
  Serial.println(g_scan.dropped());
}

// Called every loop(): one sweep, then as many chunks as the USB buffers take. Plotting or
// any host-side slowness only fills the ring (reported), never changes the sampling.
void serviceScan() {
  if (g_scan.state() == ScanState::Done && g_scan_needs_park) {
    g_scan_needs_park = false;
    for (Ads7953Adc *adc : g_adcs) g_engine.park(*adc, 4, nullptr);
    return;
  }
  if (!g_scan.active()) return;
  if (g_scan.running()) {
    g_scan.sweep(g_adcs);
    const uint32_t lag_us = g_scan.lagUs();
    if (lag_us != 0) {
      const uint32_t started = micros();
      while (micros() - started < lag_us) {
        pumpScanUsb();
        if (Serial.available()) break;  // a command (capstop) is waiting
      }
    }
  }
  pumpScanUsb();
  if (g_scan.active() && millis() - g_scan.lastSendMs() > kCaptureStallMs) {
    handleAbort();  // the host stopped reading: end the capture and park
  }
}

void handleLine(const String &raw_line) {
  String line = raw_line;
  line.trim();
  if (!line.length()) return;
  String command, arguments;
  api_protocol::splitCommand(line, command, arguments);
  bootId();  // latch at the first host command

  // While a capture runs only status, stop and abort are accepted: a burst would mask
  // interrupts and disturb the schedule.
  if (g_scan.active() && command != "capstat" && command != "capstop" &&
      command != "capabort" && command != "stop" && command != "capcaps" &&
      command != "capstatus" && command != "status") {
    g_usb.writeAck(false, arguments);
    return;
  }

  if (command == "capstatus" || command == "status") {
    printStatus();
    g_usb.writeAck(true, arguments);
  } else if (command == "capvmid") {
    g_usb.writeAck(handleVmid(arguments), arguments);
  } else if (command == "capburst") {
    if (!handleBurst(arguments)) g_usb.writeAck(false, arguments);
  } else if (command == "capalt") {
    if (!handleAlternate(arguments)) g_usb.writeAck(false, arguments);
  } else if (command == "capoff") {
    if (!handleOffState(arguments)) g_usb.writeAck(false, arguments);
  } else if (command == "capscope") {
    if (!handleScope(arguments)) g_usb.writeAck(false, arguments);
  } else if (command == "capv2") {
    if (!handleV2(arguments)) g_usb.writeAck(false, arguments);
  } else if (command == "capv2caps") {
    handleV2Caps();
    g_usb.writeAck(true, arguments);
  } else if (command == "capv2timing") {
    g_usb.writeAck(handleV2Timing(arguments), arguments);
  } else if (command == "capcaps") {
    handleCapCaps();
    g_usb.writeAck(true, arguments);
  } else if (command == "capcfg") {
    g_usb.writeAck(handleCapCfg(arguments), arguments);
  } else if (command == "capstart") {
    g_usb.writeAck(handleCapStart(arguments), arguments);
  } else if (command == "capstop") {
    g_usb.writeAck(handleCapStop(), arguments);
  } else if (command == "capstat") {
    handleCapStat();
    g_usb.writeAck(true, arguments);
  } else if (command == "capabort" || command == "stop") {
    g_usb.writeAck(handleAbort(), arguments);
  } else if (command == "spiclock") {
    uint32_t hz = 0;
    g_usb.writeAck(parseUnsigned(arguments, hz) && setSpiClock(hz), arguments);
  } else if (command == "mcu") {
    Serial.print(F("# "));
    Serial.println(testboard_config::kMcuName);
    g_usb.writeAck(true, arguments);
  } else if (command == "help") {
    printHelp();
    g_usb.writeAck(true, arguments);
  } else {
    g_usb.writeAck(false, arguments);
  }
}

}  // namespace

void setupFirmware() {
  // Same start-up sequence as the production firmware: CS lines high, both
  // buses initialised, every ADC primed and parked on Vmid.
  g_usb.begin(testboard_config::kUsbSerialBaud);
  g_spi1.begin();
  g_spi2.begin();
  for (Ads7953Adc *adc : g_adcs) adc->begin();
  Serial.print(F("# "));
  Serial.println(testboard_config::kMcuName);
  Serial.print(F("# firmware="));
  Serial.println(kFirmwareName);
}

void loopFirmware() {
  String line;
  while (g_usb.readCommand(line)) {
    handleLine(line);
  }
  serviceScan();
  yield();
}

}  // namespace captest_firmware
