"""Qt fields that leave wheel scrolling to their parent panel."""

try:
    from PySide6 import QtCore, QtWidgets
except ImportError:
    from PySide2 import QtCore, QtWidgets


def refresh_style(widget):
    # Maya can replace its proxy style during startup. New widgets will
    # pick up dynamic properties automatically on their first polish.
    if not widget.testAttribute(QtCore.Qt.WA_WState_Polished):
        return
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


class _IgnoreWheel:
    def wheelEvent(self, event):
        event.ignore()


class ComboBox(_IgnoreWheel, QtWidgets.QComboBox):
    pass


class SpinBox(_IgnoreWheel, QtWidgets.QSpinBox):
    pass


class DoubleSpinBox(_IgnoreWheel, QtWidgets.QDoubleSpinBox):
    pass
