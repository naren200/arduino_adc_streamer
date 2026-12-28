# Plan: ADC GUI diagnostic file logging

Status: Implemented; automated validation passed, physical hardware acceptance pending.
Date: 2026-11-20
Scope: `adc_gui.py` and its active host-side GUI, connection, configuration, acquisition, and file workflows.

Implementation (2026-11-20): added the `diagnostics/` package, startup/shutdown and
exception/Qt/Python-warning hooks, basic Status reporting and Open Logs Folder,
explicit diagnostic call sites, connection context, reader stderr forwarding,
archive shutdown reporting, operator documentation, and focused regression tests.
The design and acceptance requirements below describe the implementation contract.

Validation record (2026-11-20):

- Full application suite: `python -m pytest tests -q` — **1309 passed, 5 skipped,
  44 subtests passed**. Subsequent focused sensor/logging checks passed.
- Real offscreen GUI startup from another working directory, asynchronous mocked
  busy-port failure, concise Status output, log-folder action, shutdown ordering,
  and rendered Status panel verified without accessing hardware.
- Isolated-reader replay: 50 channels at 17,000 frames/s for one second with
  logging OFF, INFO, and DEBUG. All three runs received and archived all 17,000
  frames with complete captures. INFO produced 5,252 bytes and DEBUG 8,417 bytes
  of logs. These short runs check integrity and bounded volume; they are not a
  hardware throughput benchmark.
- Failure tests cover file/rotation errors, unavailable directories, saturated
  queues, concurrent-process retention, child tracebacks, hook restoration, and
  bounded shutdown. Physical ADC/force connect/unplug acceptance remains pending.

## Goal

Add persistent diagnostic logging so connection failures and problems during execution can be investigated after a session ends. Keep the GUI Status window limited to basic application state and short operation outcomes. Write warnings, error details, tracebacks, and troubleshooting context to a log file automatically from startup through shutdown.

This work changes host-side reporting. Firmware commands, acknowledgments, binary framing, acquisition results, capture completeness rules, and exported data formats retain their existing contracts. The standalone CapTest and Qspice apps and archived `Legacy/` code are outside this plan.

## Current behavior

- `gui/status_logging.py::StatusLoggingMixin.log_status()` appends timestamped text to `status_text`, trims it using `MAX_LOG_LINES`, and scrolls the widget. It does not persist records or assign severity.
- Calls to `log_status()` mix routine state transitions, configuration and firmware messages, warnings, and exceptions across the application packages.
- `serial_communication/serial_connect_worker.py` catches connection exceptions and emits only `str(exc)`. Logging only the resulting GUI callback would lose the original traceback.
- ADC and force sessions collect disconnect warnings, and some cleanup exceptions are discarded. Useful context must be recorded where the exception still exists.
- `serial_communication/serial_parser.py` sends firmware status and unexpected printable ASCII to the Status window. Session waiters can consume lines before this path, so diagnostics must also cover the transport/session boundary.
- `serial_communication/isolated_reader.py` runs a separate reader process with binary traffic on stdout and currently discards stderr. Its failures need a diagnostic path that preserves that traffic.
- `data_processing/stall_watchdog.py` already writes thread dumps under `~/.adc_streamer/stall_dumps/`. These complement the new application log.
- `adc_gui.py` broadly suppresses `qt.qpa.*` messages before Qt imports. Review this when adding Qt message handling so useful warnings are not unintentionally hidden.

## Reporting contract

### Basic GUI status

Keep the existing bounded, timestamped Status widget. Display basic transitions and outcomes: application ready, connecting, connected, disconnected, configuration applied, capture started/stopped/incomplete, and data loaded/saved.

When an operation fails, display a short outcome such as `Connection failed. See log for details.` Write the exception, warning, firmware response, configuration mismatch, or traceback to the file. Do not append diagnostic-only warnings, raw protocol transcripts, or stack traces to the Status widget. Keep actionable validation dialogs where a user must correct input; also log unexpected failures behind those dialogs.

Add an **Open Logs Folder** action beside the Status section and one startup message identifying the active log file. Leave the path available to copy if opening the folder fails. A new embedded log viewer is outside scope.

### File defaults

| Setting | Decision |
| --- | --- |
| Library | Python standard-library `logging`; no new runtime dependency |
| Directory | `Path.home() / '.adc_streamer' / 'logs'`, independent of working directory |
| Active file | `adc_gui_<UTC timestamp>_<PID>.log`, unique per application instance |
| Encoding | UTF-8 |
| Rotation | 5 MiB per file, with 3 rotated backups per instance |
| Retention | Newest 10 completed application log sets; never prune another running instance's files |
| Default level | INFO, including all WARNING, ERROR, and CRITICAL records |
| Detailed tracing | Opt in before launch with `ADC_STREAMER_LOG_LEVEL=DEBUG`; invalid values fall back to INFO with a warning |

Each record includes a UTC timestamp with milliseconds, severity, module/logger name, process and thread identity, and application session ID. Include connection attempt ID, device role, port, board/profile, and capture generation where relevant; missing context must not break formatting.

Log startup environment information useful for reproduction: Python, OS, application revision/version when available without requiring Git, and relevant library versions. Record clean shutdown and operation durations. Keep logs local; do not upload automatically. Document that paths and device identifiers may appear, and exclude sample arrays and unrestricted configuration dumps.

| Level | Intended use |
| --- | --- |
| DEBUG | Bounded command/response traces, discovery details, requested/confirmed settings, detailed timing |
| INFO | Startup/shutdown, connection transitions, configuration/capture outcomes, load/save operations |
| WARNING | Recoverable anomalies, retries, malformed status, parser rejection summaries, cleanup problems |
| ERROR | Failed connection/configuration/file operation, device loss, processing/archive failure |
| CRITICAL | Failure preventing application startup or continued operation |

Severity is explicit at the event source, not inferred from message prefixes. Where an exception exists, preserve its traceback before converting it to a signal or result string.

## Architecture and implementation

### 1. Add shared logging infrastructure

Create a small non-GUI package, proposed as `diagnostics/`, owning setup/shutdown, formatting, session context, queue handling, rotation/retention, rate limiting, and emergency fallback. Put defaults in one place. Use an application-owned namespace such as `adc_streamer` with module child loggers; do not replace unrelated root handlers.

Use a bounded queue and one listener owning the rotating file handler. Routine logging from GUI, connection, reader, and processing threads must not write to disk or mutate widgets. Rate-limit repeated events by device/capture context, retaining first-occurrence detail and periodic suppressed-count summaries. Never log every sample, frame, timer tick, or unchanged polling result.

Define queue overflow behavior explicitly: discard repetitive DEBUG/INFO traffic first and preserve transitions/failures where possible. If a warning/error cannot be enqueued, use a minimal independent emergency sink and report diagnostic loss once. Logging must not recurse or block acquisition indefinitely.

Handle directory creation, permissions, disk-full errors, and rotation failures without propagating exceptions into serial or capture code. Try a temporary-directory fallback at startup and report its path. If no file sink works, show one concise `File logging unavailable` status and use stderr when available. Logging failure reporting must bypass the failing logger.

Return initialization information containing session ID, active path, and fallback/unavailability state for the GUI to display after widget creation. Keep initialization idempotent and module imports free of file creation. Give simultaneous GUI instances separate files and use a reliable ownership mechanism to exclude active log sets from retention cleanup.

### 2. Integrate startup, shutdown, and basic status

Initialize logging before constructing `QApplication` and `ADCStreamerGUI`, capturing constructor failures. Keep orchestration in `adc_gui.py`; logging rules belong in the new package. On shutdown, stop timers and producers, finish worker/session cleanup, then drain and stop the listener with a bounded shutdown policy and close handles. Include failed-startup and failed-shutdown paths.

Keep `gui/status_logging.py::log_status()` as the basic-status API during migration. It may mirror these basic messages to INFO to preserve chronology. Diagnostic-only events use module loggers directly. File handlers must never forward arbitrary records to the Status widget.

Locate the actual Status widget construction path before adding the folder action; retain GUI-thread ownership and `MAX_LOG_LINES`. Audit active `log_status()` and relevant `print()` calls, replacing mixed messages with a file record and, when appropriate, a separate short GUI outcome. Review failure messages sent directly through `statusBar().showMessage()` while preserving useful live acquisition metrics.

### 3. Instrument ADC and force connection paths

Cover manual connection and auto-connect: discovery outcome, port open, reset/wait, MCU/profile detection, success, retry/timeout, cancellation, disconnect, and reconnect. Record elapsed durations and relevant serial settings. Expected discovery misses can be INFO/DEBUG; failures should include device role and attempt context.

Primary files:

- `serial_communication/adc_serial.py`, `force_serial.py`.
- `serial_communication/serial_connect_worker.py`, `serial_connect_controller.py`.
- `serial_communication/adc_connection_workflow.py`, `force_connection_workflow.py`.
- `serial_communication/adc_session.py`, `force_session.py`, `serial_threads.py`.
- `config/mcu_detector.py`, `config/adc_configuration_runner.py`, `config/adc_configuration_service.py`.

Log worker exceptions before emitting existing failure signals. Record cleanup failures while preserving the original exception; avoid logging the same traceback again in the GUI callback. Trace requested versus confirmed configuration, timeout/ACK outcomes, and bounded received text where session waiters can consume it. Logging must remain passive: no extra serial queries, reads, retries, or device timing changes solely for diagnostics.

### 4. Instrument runtime and file workflows

Cover capture start/stop/completion, device removal, reader/decoder/processing failures, parser rejection summaries, queue overruns, archive failures, shutdown timeouts, and load/save/settings failures. Include capture generation and relevant counters. Review swallowed exceptions at these boundaries and log unexpected failures while preserving intentional control flow such as empty-queue handling.

Start with `data_processing/live_acquisition.py`, `serial_communication/serial_parser.py`, acquisition workers/archive writers, and active `file_operations/` load/save/settings modules. Then audit processing and GUI operation boundaries for remaining diagnostic-only status messages. Preserve existing exception propagation, capture summaries, and archive integrity checks.

Keep stall dumps in their existing directory. Record each dump's path, reason, session, and capture generation in the application log instead of repeatedly copying all stacks into it.

For the isolated reader, capture stderr through a dedicated, continuously drained diagnostic channel and forward bounded records to the parent logger with child process/session context. Emit child tracebacks at exception boundaries and retain abnormal exit/EOF details. Never write readable logs to its binary stdout pipe, allow stderr backpressure to stall acquisition, or share a rotating file handler between processes. This must not change the ADC wire protocol.

### 5. Capture otherwise unhandled failures

Install application-scoped `sys.excepthook` and `threading.excepthook` handlers and restore previous hooks during teardown. Preserve normal termination behavior and available stderr output. Keep explicit logging in QThread workers and caught GUI operation boundaries because Python thread hooks do not cover all Qt callbacks or swallowed exceptions.

Review Qt message handling and the broad `QT_LOGGING_RULES` assignment. Route useful Qt warnings/critical messages into the file with a recursion guard, preserve caller-supplied rules, and suppress only specific proven noise. Restore any previous Qt message handler during teardown. Native crashes, hard kills, and power loss can prevent final records; the existing stall dumps remain a separate aid.

### 6. Complete migration and operator documentation

Audit active warnings/errors including those without severity prefixes and exceptions reduced to strings. The migration is incomplete while known warnings/errors reach only the Status widget or disappear in a worker.

Update the main and GUI/serial READMEs with the log location, folder action, retention policy, PowerShell DEBUG launch example, and bug-report instructions. Explain that evidence may include rotated files and linked stall dumps. Keep application implementation details out of normal GUI flows.

## Verification and acceptance

Focused tests accompany the implementation; retain the following acceptance checks for future changes.

1. Infrastructure tests use temporary directories and small rotation limits to verify UTF-8, record fields/context defaults, levels, rotation, retention, concurrent-instance isolation, import behavior, and idempotent setup without duplicate records.
2. Failure-injection tests cover unwritable paths, disk/rotation errors, exhausted fallback, queue saturation, suppression summaries, and pending-record shutdown. Logging never raises into producers or recursively reports failure.
3. GUI tests verify bounded timestamped basic status, concise failed-operation outcomes, exclusion of diagnostic detail, and the folder action targeting the active directory.
4. Connection tests cover ADC/force success, missing/busy ports, detection timeout, invalid profile, auto-connect failure, reconnect, and cleanup failure. Logs retain attempt context and the original traceback exactly once.
5. Runtime tests inject device loss, malformed/rejected frames, processing/archive failure, and incomplete capture. Logs preserve identity and cause; existing capture completeness and export behavior remain correct.
6. Reader-process tests verify binary traffic remains intact, child exceptions/abnormal exits reach the parent log, stderr cannot block acquisition, and repeated diagnostics stay bounded.
7. Hook tests verify uncaught Python exceptions and Qt warnings are captured, previous hooks/rules are respected and restored, and shutdown cleanup is recorded before the sink closes.
8. Use `targeted-test-selector` against the implementation diff to choose existing regression suites. Likely starting points include `test_adc_connection_workflow.py`, `test_force_connection_workflow.py`, `test_force_serial.py`, `test_adc_serial_routing.py`, `test_serial_parser.py`, `test_serial_threads.py`, `test_isolated_reader.py`, `test_adc_configuration_runner.py`, `test_generic_acquisition.py`, and `test_archive_io.py` under `tests/`.
9. Manually launch from another working directory, exercise successful and failed ADC/force connections, run/stop capture, unplug a device, and close the app. Confirm readable chronological logs and basic GUI outcomes. Compare representative acquisition/replay with INFO and DEBUG logging for bounded volume and no new logging-related frame loss or queue overruns.

Complete when ordinary startup requires no user logging setup, a failed connection or runtime operation leaves actionable file evidence with context, and the GUI Status window contains only basic state and outcome messages.
