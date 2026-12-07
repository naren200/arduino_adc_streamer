"""Connected-array controls and connection confirmation for TestBoard_7953."""
from PyQt6 import QtCore, QtWidgets

from . import array_labels as arrays


class ConnectedArrays(QtCore.QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.confirmed = False
        self.boxes = []

    def is_busy(self):
        w = self.window
        return (bool(w.worker and w.worker.isRunning()) or w.is_force_busy()
                or bool(w.v2_panel and w.v2_panel.is_busy())
                or bool(w.scope_panel and w.scope_panel.is_active()))

    def box(self, editable=False):
        box = QtWidgets.QGroupBox("Connected arrays")
        layout = QtWidgets.QHBoxLayout(box)
        text = QtWidgets.QLabel()
        text.setWordWrap(True)
        layout.addWidget(text, 1)
        button = QtWidgets.QPushButton("Confirm / edit…" if editable else "Edit…")
        button.clicked.connect(lambda: self.confirm())
        layout.addWidget(button)
        self.boxes.append((box, text, button))
        self.refresh()
        return box

    def reset(self):
        self.boxes = []
        self.confirmed = False

    def refresh(self):
        w = self.window
        if w.driver.id not in arrays.BOARD_TYPES:
            return
        values = arrays.labels(w.settings.array_labels)
        text = "; ".join("%s: %s" % (c, label or "not connected") for c, label in values.items())
        if not self.confirmed:
            text += " — confirm at connection"
        for box, label, button in self.boxes:
            label.setText(text)
            button.setEnabled(not self.is_busy())
        for panel in (w.force_panel, w.force_display):
            if panel is not None:
                for index in range(panel.array_combo.count()):
                    c = panel.array_combo.itemData(index)
                    panel.array_combo.setItemText(index, "Array %s (%s)" % (c, values[str(c)] or "not connected"))

    def apply(self, value):
        if self.is_busy():
            raise ValueError("Finish the capture or fit before changing array labels")
        value = arrays.labels(value)
        w = self.window
        changed = w.settings.array_labels != value
        if changed and w.force_panel is not None and w.force_panel._latest_error:
            raise ValueError("Save the latest measurements successfully before changing array labels")
        w.settings.array_labels = value
        self.confirmed = w.session is not None
        if changed:
            if w.session is not None:
                w.session.settings.array_labels = dict(value)
                w.session.results.clear()
                w.session.raw.clear()
                w.session.off_state_records.clear()
                w.session.off_state_evidence.clear()
                w.rebuild_results_view()
            cal = w.force_panel
            if cal is not None:
                seen = set()
                for inputs in (cal.forces, cal._latest_inputs, *cal.sources.values()):
                    if inputs is not None and id(inputs) not in seen:
                        seen.add(id(inputs))
                        inputs.activate_labels(value)
                        if inputs.source_path is not None:
                            inputs.save(inputs.source_path)
                cal.controller = None
                cal._controllers.clear()
                cal._polarity_overrides.clear()
            if w.v2_panel is not None:
                w.v2_panel.session = None
                w.v2_panel.loaded.clear()
                w.v2_panel._refresh_views()
                self.restore_v2()
            for panel in (w.force_panel, w.force_display):
                if panel is not None:
                    panel.pzt_combo.setCurrentIndex(-1)
        w.save_board_state()
        self.refresh()
        w.set_connected(w.session is not None)

    def restore_v2(self):
        w = self.window
        if w.v2_panel is None:
            return
        from . import sensor_groups, v2_io, v2_test
        layout = sensor_groups.resolve(w.driver.force_board_profile)
        entries = v2_io.load_latest(w.settings.array_labels, w.force_panel.instance() if w.force_panel else w.port_in_use or "", layout.layout_hash,
                                    simulated=w.sim_check.isChecked())
        from pzt_force_engine.boards.testboard_7953.v2 import ElectricalParams
        from pzt_force_engine.boards.testboard_7953.v2.sensor_params import ROUTE_METADATA
        from . import v2_metadata
        for route, entry in entries.items():
            if entry.get('availability') != 'usable':
                continue
            row=entry['record']; ref=tuple(map(int,route.split(':')))
            snap=v2_test.snapshot_from_values(ref,ElectricalParams.from_dict(row),'loaded','loaded',
                row['r_m_source'],'automatic latest V2 parameters',status=[row['status']],
                t_m_range=row['t_m_range_s'],t_l_range=row['t_l_range_s'],spi_values=row['spi_hz_range'])
            snap.id=row['snapshot_id']
            snap.metadata.update({k:row[k] for k in ROUTE_METADATA})
            snap.metadata.update(array_labels=row.get('array_labels',dict(w.settings.array_labels)),
                **arrays.route_identity(w.settings.array_labels,ref),
                origin='simulated' if w.sim_check.isChecked() else 'hardware',
                board_instance=w.force_panel.instance() if w.force_panel else w.port_in_use or '',
                voltage_span_v=w.settings.vref,layout_hash=layout.layout_hash,mapping=v2_metadata.context()[1])
            w.v2_panel.loaded[route]=snap
        w.v2_panel._update_loaded_label()

    def confirm(self):
        if self.is_busy():
            return False
        dialog = QtWidgets.QDialog(self.window)
        dialog.setWindowTitle("Confirm connected arrays")
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(QtWidgets.QLabel("Confirm the printed label on each flex connector. Arrays may have been swapped."))
        edits, checks = {}, {}
        for c in ("1", "2"):
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel("Connector " + c))
            edit = edits[c] = QtWidgets.QLineEdit(self.window.settings.array_labels[c] or "")
            edit.setMaxLength(arrays.MAX_LABEL_LENGTH)
            edit.setPlaceholderText("e.g. v12d 7/28/26")
            edit.setToolTip("Printed label: letters, digits, spaces and . _ - /; up to 32 characters.")
            check = checks[c] = QtWidgets.QCheckBox("Not connected")
            check.setChecked(self.window.settings.array_labels[c] is None)
            edit.setEnabled(not check.isChecked())
            check.toggled.connect(lambda checked, e=edit: e.setEnabled(not checked))
            row.addWidget(edit)
            row.addWidget(check)
            layout.addLayout(row)
        message = QtWidgets.QLabel()
        layout.addWidget(message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                            QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)

        def accept():
            try:
                self.apply({c: None if checks[c].isChecked() else edits[c].text() for c in edits})
            except ValueError as exc:
                message.setText(str(exc))
                return
            dialog.accept()

        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        return dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted

    def ready(self, refs=()):
        w = self.window
        if w.driver.id not in arrays.BOARD_TYPES:
            return True
        reason = None
        if not self.confirmed:
            reason = "Confirm Connected arrays before starting a measurement or force run."
        else:
            for ref in refs:
                try:
                    arrays.require_connected(w.settings.array_labels, arrays.connector_for_adc(ref[0]))
                except ValueError as exc:
                    reason = str(exc)
                    break
        if reason:
            w.append_log(reason)
            return False
        return True
