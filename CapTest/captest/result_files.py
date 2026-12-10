"""Result dialogs retain obsolete evidence as visible, disabled entries."""
import json
from pathlib import Path

from PyQt6 import QtCore, QtGui, QtWidgets
from .array_labels import reject_obsolete_tree


def obsolete_reason(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return ""
        board = data.get("board", data.get("settings", {}).get("board_id", "TestBoard_7953"))
        if isinstance(board, dict):
            board = board.get("board_type", board.get("board_id", "TestBoard_7953"))
        if board == "TestBoard_ADC124":
            return ""
        reject_obsolete_tree(data, Path(path).name)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return ""
    except ValueError as exc:
        return str(exc) if str(exc).startswith("Obsolete") else ""
    return ""


class ResultFileModel(QtCore.QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._reasons = {}

    def reason(self, index):
        source = self.mapToSource(index)
        model = self.sourceModel()
        if not source.isValid() or not hasattr(model, "filePath"):
            return ""
        path = Path(model.filePath(source))
        if path.suffix.lower() != ".json" or not path.is_file():
            return ""
        try:
            key = str(path), path.stat().st_mtime_ns
        except OSError:
            return ""
        if key not in self._reasons:
            self._reasons[key] = obsolete_reason(path)
        return self._reasons[key]

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if role in (QtCore.Qt.ItemDataRole.ForegroundRole, QtCore.Qt.ItemDataRole.ToolTipRole,
                    QtCore.Qt.ItemDataRole.DisplayRole):
            reason = self.reason(index)
            if reason:
                if role == QtCore.Qt.ItemDataRole.ToolTipRole:
                    return reason
                if role == QtCore.Qt.ItemDataRole.ForegroundRole:
                    return QtGui.QBrush(QtGui.QColor("gray"))
                if index.column() == 0:
                    return str(super().data(index, role)) + " (obsolete)"
        return super().data(index, role)

    def flags(self, index):
        flags = super().flags(index)
        if self.reason(index):
            flags &= ~QtCore.Qt.ItemFlag.ItemIsEnabled
        return flags


def open_result_file(parent, title, directory, name_filter):
    dialog = QtWidgets.QFileDialog(parent, title, directory, name_filter)
    dialog.setOption(QtWidgets.QFileDialog.Option.DontUseNativeDialog, True)
    dialog.setFileMode(QtWidgets.QFileDialog.FileMode.ExistingFile)
    dialog.setProxyModel(ResultFileModel(dialog))
    if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
        selected = dialog.selectedFiles()
        if selected:
            return selected[0], dialog.selectedNameFilter()
    return "", ""
