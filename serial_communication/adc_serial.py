"""
ADC Serial Communication Mixin
==============================
Handles ADC serial port connection and communication.
"""

from diagnostics import diagnostic
import serial
from PyQt6.QtWidgets import QInputDialog, QMessageBox
from PyQt6.QtCore import QTimer

from config.mcu_state import (
    build_detected_mcu_state,
    build_disconnected_mcu_state,
    build_unknown_mcu_state,
)
from constants.capture_archive import CLEAR_CACHE_ON_EXIT
from constants.serial import (
    CONFIG_COMMAND_TIMEOUT,
    CONFIG_RETRY_ATTEMPTS,
    MCU_DETECTION_TIMEOUT_SEC,
)
from serial_communication.adc_connection_state import (
    ADCConnectionState,
    build_default_last_sent_config,
    build_disconnected_view_state,
)
from serial_communication.device_config import DEVICE_CONFIG_PATH, connected_port_name, find_role_port, load_device_config, scan_configured_devices, scan_configured_ports
from serial_communication.device_registry import DeviceRegistry
from serial_communication.device_types import DeviceRole
from serial_communication.port_scanner import bare_device_name, format_port_label, list_ports, parse_port_label, scan_ports, select_port_in_combo
from gui.port_finder_dialog import PortFinderDialog
from serial_communication.adc_session import ADCSessionController


# Idle defaults differ so ADC and Force do not start on the same port.
DEFAULT_PORT_INDEX = {DeviceRole.ADC: 0, DeviceRole.FORCE: 1}


class ADCSerialMixin:
    """Mixin class for ADC serial communication methods."""

    def _apply_adc_connection_view_state(self, view_state):
        self.connect_btn.setText(view_state.connect_button_text)
        self.configure_btn.setEnabled(view_state.configure_enabled)
        if view_state.configure_style is not None:
            self.configure_btn.setStyleSheet(view_state.configure_style)
        self.start_btn.setEnabled(view_state.start_enabled)
        self.stop_btn.setEnabled(view_state.stop_enabled)
        self.statusBar().showMessage(view_state.status_message)
        self.port_combo.setEnabled(view_state.port_selection_enabled)
        self.refresh_serial_controls()

    def _clear_adc_line_waiters(self):
        if getattr(self, "adc_session", None) is not None:
            self.adc_session.clear_line_waiters()

    def _sync_adc_transport_state(self):
        """Mirror controller-owned transport objects on the GUI for existing callers."""
        session = getattr(self, "adc_session", None)
        self.serial_port = session.serial_port if session is not None else None
        self.serial_thread = session.serial_thread if session is not None else None

    def _handle_adc_text_line(self, line: str) -> bool:
        session = getattr(self, "adc_session", None)
        if session is None:
            return False
        return session.handle_text_line(line)

    def _wait_for_adc_line(self, matcher, timeout: float, *, consume: bool = False, send_action=None):
        session = getattr(self, "adc_session", None)
        if session is None:
            return None
        return session.wait_for_line(matcher, timeout, consume=consume, send_action=send_action)

    @staticmethod
    def _parse_ack_line(line: str):
        return ADCSessionController.parse_ack_line(line)
    
    def update_port_list(self):
        """Fill both port combos with every available port; a port held by one device is hidden from the other."""
        ports = list_ports()
        self._fill_port_combo(self.port_combo, ports, DeviceRole.ADC)
        self._fill_port_combo(self.force_port_combo, ports, DeviceRole.FORCE)

    def _connected_devices(self) -> dict[DeviceRole, str | None]:
        return {
            DeviceRole.ADC: connected_port_name(getattr(self, "serial_port", None)),
            DeviceRole.FORCE: connected_port_name(getattr(self, "force_serial_port", None)),
        }

    def _fill_port_combo(self, combo, ports, role: DeviceRole):
        """'port - saved name' (else description) list; keeps a still-listed selection, else a role-specific default."""
        connected = self._connected_devices()
        held_by_other = {device for other, device in connected.items() if other is not role and device}
        available = [port for port in ports if port.device not in held_by_other]
        previous_device = parse_port_label(combo.currentText()) if combo.count() else None
        saved_names = {item.port.device: bare_device_name(item.saved_entry["name"])
                       for item in scan_ports(load_device_config(), ports) if item.saved_entry and item.saved_entry.get("name")}
        combo.clear()
        for port in available:
            combo.addItem(format_port_label(port.device, saved_names.get(port.device, port.description)))
        if combo.count() == 0:
            combo.addItem("No ports found")
            return
        combo.setCurrentIndex(min(DEFAULT_PORT_INDEX[role], combo.count() - 1))
        for device in (previous_device, connected[role]):
            if device:
                select_port_in_combo(combo, device)

    def _record_board_name(self, outcome):
        """Store the name the board reported for a saved ADC device; ask the user if it reported none."""
        saved = next((item for item in scan_configured_ports()
                      if item.port.device == outcome.port_name and item.saved_role is DeviceRole.ADC), None)
        if saved is None:
            return
        name = outcome.mcu_name.strip() if outcome.mcu_name else self._ask_unknown_board_name()
        if name and name != saved.saved_entry["name"]:
            DeviceRegistry(DEVICE_CONFIG_PATH).upsert(DeviceRole.ADC, saved.port, name)
            self.update_port_list()

    def _ask_unknown_board_name(self) -> str | None:
        name, accepted = QInputDialog.getText(
            self, "Unknown board",
            "This board did not report a name (unknown board).\nEnter a name for it:",
        )
        return name.strip() if accepted and name.strip() else None

    def open_port_finder(self):
        """Let the user label ports as ADC/Force; saved devices feed auto-connect for everyone."""
        registry = DeviceRegistry(DEVICE_CONFIG_PATH)
        dialog = PortFinderDialog(
            self,
            scan=scan_configured_devices,
            save=registry.upsert,
            delete=registry.remove,
        )
        dialog.exec()
        self.update_port_list()

    def toggle_connection(self):
        """Connect or disconnect from the serial port."""
        if self.serial_port is None or not self.serial_port.is_open:
            self.connect_serial()
        else:
            self.disconnect_serial()

    def _toggle_adc_connection(self):
        """Main button handler: connect the selected port when disconnected, disconnect when connected."""
        if self.adc_conn_state == ADCConnectionState.CONNECTED:
            self.disconnect_serial()
        elif self.adc_conn_state == ADCConnectionState.DISCONNECTED:
            self.connect_serial()

    def _auto_connect_adc(self):
        """Try to connect to the first matching ADC device from adc_devices.json silently."""
        exclude_port = connected_port_name(getattr(self, "force_serial_port", None))
        port, dev = find_role_port(DeviceRole.ADC, exclude_port=exclude_port)
        if port is None:
            self.log_status("[Auto-connect ADC] No configured ADC device found — connect manually")
            return

        sn = dev.get("serial_number") or "any S/N"
        diagnostic(self, 'debug', f"Auto-connect discovered {dev['name']} on {port} (S/N: {sn})")

        # Pre-select the port in the combo so the UI stays coherent
        select_port_in_combo(self.port_combo, port)

        self._start_adc_connect(
            port,
            on_connected=lambda _outcome: self.log_status(f"[Auto-connect ADC] Connected to {dev['name']} on {port}"),
            on_failed=lambda message: diagnostic(self, 'error', f"[Auto-connect ADC] Failed on {port}: {message}", status='Connection failed. See log for details.'),
        )

    def connect_serial(self):
        """Connect to the selected serial port."""
        if self.port_combo.currentText() == "No ports found":
            diagnostic(self, 'error', "No serial ports available", status='No serial ports available.')
            return

        port_text = self.port_combo.currentText()
        port_name = parse_port_label(port_text)
        if port_name == connected_port_name(getattr(self, "force_serial_port", None)):
            diagnostic(self, 'error', f"{port_name} is already used by the Force sensor", status='Port already in use by Force.')
            return

        self._start_adc_connect(
            port_name,
            on_connected=lambda _outcome: self.log_status(f"Connected to {port_name}"),
            on_failed=lambda message: self._on_manual_adc_connect_failed(message),
        )

    def _on_manual_adc_connect_failed(self, message: str):
        diagnostic(self, 'error', f"ERROR: Failed to connect - {message}", status='Connection failed. See log for details.')
        QMessageBox.critical(self, "Connection Error", f"Failed to connect:\n{message}")

    def _start_adc_connect(self, port_name: str, *, on_connected, on_failed):
        """Kick off a background ADC connect so port-open/MCU-handshake never blocks the GUI."""
        if getattr(self, "adc_session", None) is None:
            self.adc_session = self._build_adc_session()

        self._adc_connect_on_connected = on_connected
        self._adc_connect_on_failed = on_failed
        started = self._adc_connect_controller.start(
            self.adc_session,
            port_name,
            mcu_detection_timeout=MCU_DETECTION_TIMEOUT_SEC,
        )
        if started:
            self.log_status(f'Connecting to ADC on {port_name}')

    def _on_adc_connect_success(self, outcome):
        self._sync_adc_transport_state()
        self.update_port_list()

        if outcome.mcu_name:
            self._apply_mcu_state(build_detected_mcu_state(outcome.mcu_name))
        else:
            self._apply_mcu_state(build_unknown_mcu_state())

        self.update_gui_for_mcu()
        self._record_board_name(outcome)
        self._adc_connect_on_connected(outcome)

    def _on_adc_connect_failure(self, message: str):
        self._sync_adc_transport_state()
        self._adc_connect_on_failed(message)

    def shutdown_adc_connect_worker(self):
        worker = getattr(self, "adc_connect_worker", None)
        if worker is not None:
            worker.stop()
            worker.wait(1500)

    def _build_adc_session(self):
        return ADCSessionController(
            self.process_serial_data,
            self.process_binary_sweep,
            self._handle_serial_reader_error,
        )

    def _handle_serial_reader_error(self, message: str):
        """Handle serial-thread errors and transition to a clean disconnected state."""
        diagnostic(self, 'error', message)

        if str(message).startswith('Acquisition pipeline error:'):
            from data_processing.stall_watchdog import dump_all_threads
            path = dump_all_threads(message)
            if path is not None:
                diagnostic(self, 'error', f'Thread stacks at pipeline error written to {path}')
            if self.is_capturing:
                self._capture_incomplete_reason = str(message)
            if str(message).startswith('Acquisition pipeline error: raw reader:'):
                # A fatal raw-source failure exits the reader. Do not leave
                # Start enabled against a dead reader after retaining the run.
                if not self._serial_disconnect_in_progress and (self.serial_port or self.serial_thread):
                    self.log_status('Acquisition raw reader stopped - disconnecting')
                    QTimer.singleShot(0, lambda: self.disconnect_serial(cleanup_block=False))
            elif self.is_capturing:
                QTimer.singleShot(0, self.stop_capture)
            return

        if not str(message).startswith("Serial read error:"):
            return

        if self._serial_disconnect_in_progress:
            return
        if not self.serial_port and not self.serial_thread:
            return

        self.log_status("Serial device connection lost - disconnecting")
        if self.is_capturing:
            self._capture_incomplete_reason = str(message)
        QTimer.singleShot(0, lambda: self.disconnect_serial(cleanup_block=False))

    def disconnect_serial(self, *, cleanup_block=False):
        """Disconnect from the serial port."""
        if self._serial_disconnect_in_progress:
            return

        self._serial_disconnect_in_progress = True

        try:
            if self.is_capturing:
                self.stop_capture()

            if CLEAR_CACHE_ON_EXIT and not getattr(self, '_capture_incomplete_reason', None) and hasattr(self, 'cleanup_capture_cache'):
                self.cleanup_capture_cache(block=cleanup_block)

            outcome = self.adc_connection_workflow.disconnect(getattr(self, "adc_session", None))
            for warning in outcome.warnings:
                diagnostic(self, 'warning', f"WARNING: {warning}")
            self._sync_adc_transport_state()
            self.update_port_list()
            self._clear_adc_line_waiters()
            
            # Reset MCU detection
            self._apply_mcu_state(build_disconnected_mcu_state())
            self.update_gui_for_mcu()
            
            # Reset last sent config
            self.last_sent_config = build_default_last_sent_config()
            
            # Reset config validity
            self.config_is_valid = False
            
            self.adc_conn_state = ADCConnectionState.DISCONNECTED
            self.log_status("Disconnected")
            self._apply_adc_connection_view_state(build_disconnected_view_state())
        finally:
            self._serial_disconnect_in_progress = False

    def send_command(self, command: str):
        """Send a command to the Arduino."""
        try:
            if getattr(self, "adc_session", None) is None:
                raise RuntimeError("Not connected to serial port")
            self.adc_session.send_command(command)
            self._sync_adc_transport_state()
        except Exception as e:
            diagnostic(self, 'error', f"ERROR: Failed to send command - {e}")

    def drain_serial_input(self, duration: float = 0.3):
        """Drop pending ADC bytes without competing with the reader thread."""
        try:
            if getattr(self, "adc_session", None) is None:
                return
            self.adc_session.drain_input(duration)
        except Exception as e:
            diagnostic(self, 'error', f"WARNING: Failed to drain serial input: {e}")

    def send_command_and_wait_ack(self, command: str, expected_value: str = None, 
                                   timeout: float = CONFIG_COMMAND_TIMEOUT, 
                                   max_retries: int = CONFIG_RETRY_ATTEMPTS) -> tuple:
        """Send a command and wait for acknowledgment.
        
        Returns:
            tuple: (success: bool, received_value: str or None)
        """
        if not self.serial_port or not self.serial_port.is_open:
            return (False, None)
        if getattr(self, "adc_session", None) is None:
            return (False, None)
        result = self.adc_session.send_command_and_wait_ack(command, expected_value, timeout, max_retries)
        self._sync_adc_transport_state()
        return result
