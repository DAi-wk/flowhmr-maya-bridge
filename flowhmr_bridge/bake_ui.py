"""AdvancedSkeleton bake settings with a body overview and a per-region inspector."""
from __future__ import annotations

try:
    from PySide6 import QtCore, QtWidgets
except ImportError:  # Maya 2024 and earlier
    from PySide2 import QtCore, QtWidgets

from .bake_figure import BakeFigure
from .bake_settings import GLOBAL_LIMBS, MODE_LABELS


_REGION_NAMES = {**MODE_LABELS, "head": "頭部", "neck": "頸部"}
_REGION_ORDER = ("head", "neck", "spine", "arm_R", "arm_L", "leg_R", "leg_L")
_GLOBAL_SLOTS = {limb: slot for slot, limb in GLOBAL_LIMBS.items()}
_GLOBAL_LABELS = {
    "head": "頭部",
    "neck": "頸部",
    # FKShoulder.Global sets the rotation space of the whole FK arm, not of the wrist.
    "shoulder_R": "右肩",
    "shoulder_L": "左肩",
    "hip_R": "右臀部",
    "hip_L": "左臀部",
}
_HINGE_LABELS = {"arm_R": "右手肘", "arm_L": "左手肘", "leg_R": "右膝蓋", "leg_L": "左膝蓋"}
_Z_ONLY_HINTS = {
    "arm": "單軸彎曲會維持肩、手腕的位置和手掌方向，扭轉交給 rig 處理。",
    "leg": "單軸彎曲會維持髖、腳踝的位置和腳掌方向，扭轉交給 rig 處理。",
}
_FK_ONLY_HINT = "僅在 FK 生效。原設定已保留。"

_STYLE = """
    QDialog#humanoidBakeDialog { background: #121619; }
    QLabel, QCheckBox { color: #e9ece8; font-size: 13px; }
    QLabel#dialogTitle { font-size: 24px; font-weight: bold; }
    QLabel#sectionTitle { font-weight: bold; }
    QLabel#regionTitle { font-size: 23px; font-weight: bold; }
    QLabel#quietText { color: #a0abb1; font-size: 12px; }
    QLabel#fieldHint { color: #abb7bc; font-size: 12px; }
    QLabel#fieldHint[unavailable="true"] { color: #efd174; }
    QLabel#inheritValue {
        color: #a0abb1; background: #1a2024; border: 1px solid #364047;
        padding: 5px 8px; font-size: 13px;
    }
    QLabel#viewLabel { color: #a0abb1; font-size: 11px; border: 1px solid #38434a; padding: 3px 7px; }
    QFrame#overview, QFrame#inspector {
        background: #1b2125; border: 1px solid #374249;
    }
    QFrame#fieldCard { background: #20272c; border: 1px solid #38434a; }
    QFrame#divider { border: 0; background: #374249; }
    QFrame#titleStripe { background: #efd174; }
    QPushButton[choice="true"], QPushButton#cancelButton, QPushButton#saveButton {
        background: #252d33; color: #e9ece8; border: 1px solid #455259;
        padding: 5px 11px; font-size: 13px; font-weight: bold;
    }
    QPushButton[choice="true"]:hover, QPushButton#cancelButton:hover { background: #323c43; }
    QPushButton[choice="true"]:checked { color: #f3d788; background: #393321; border-color: #a98f52; }
    QPushButton[choice="true"]:disabled { color: #a0abb1; background: #21272b; border-color: #364047; }
    QPushButton[choice="true"]:checked:disabled { color: #b9b39b; border-color: #69624e; }
    QPushButton#saveButton {
        color: #18170e; background: #efd174; border-color: #efd174;
        padding: 6px 18px;
    }
    QPushButton#saveButton:hover { background: #ffe390; }
    QPushButton#saveButton:pressed { background: #c8ae61; }
    QPushButton[choice="true"]:focus, QPushButton#cancelButton:focus, QDoubleSpinBox:focus {
        border-color: #efd174;
    }
    QPushButton#saveButton:focus { border: 2px solid #fff2ba; }
    QDoubleSpinBox {
        background: #13191c; color: #f0eeea; border: 1px solid #455259;
        padding: 5px 8px; font-size: 14px;
    }
    QDoubleSpinBox:disabled { color: #a0abb1; background: #20272c; border-color: #364047; }
    QCheckBox { spacing: 8px; }
    QCheckBox:disabled { color: #a0abb1; }
"""


def _label(text, name="", parent=None, wrap=False):
    label = QtWidgets.QLabel(text, parent)
    label.setObjectName(name)
    label.setWordWrap(wrap)
    return label


def _choices(options):
    group = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(group)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    exclusive = QtWidgets.QButtonGroup(group)
    exclusive.setExclusive(True)
    buttons = []
    for text, name, accessible in options:
        button = QtWidgets.QPushButton(text, group)
        button.setObjectName(name)
        button.setProperty("choice", True)
        button.setAccessibleName(accessible)
        button.setCheckable(True)
        button.setAutoDefault(False)
        button.setCursor(QtCore.Qt.PointingHandCursor)
        layout.addWidget(button, 1)
        exclusive.addButton(button)
        buttons.append(button)
    return group, buttons


def _card():
    card = QtWidgets.QFrame()
    card.setObjectName("fieldCard")
    layout = QtWidgets.QVBoxLayout(card)
    layout.setContentsMargins(12, 10, 12, 11)
    layout.setSpacing(8)
    return card, layout


class _GlobalControl(QtWidgets.QFrame):
    def __init__(self, slot, value, plugs):
        super().__init__()
        self.setObjectName("fieldCard")
        name = _GLOBAL_LABELS[slot]
        plug = plugs.get(slot) if plugs is not None else None
        self._available = plugs is None or plug is not None
        self._ik = False
        if plug:
            self.setToolTip(plug)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 11)
        layout.setSpacing(8)

        heading = QtWidgets.QHBoxLayout()
        heading.addWidget(_label(f"{name} Global", "sectionTitle"))
        heading.addStretch()
        heading.addWidget(_label("0–10", "quietText"))
        layout.addLayout(heading)
        self.choices, (self.inherit, self.override) = _choices((
            ("沿用 Rig", f"inherit_{slot}", f"{name} Global 沿用 Rig"),
            ("指定數值", f"override_{slot}", f"{name} Global 指定數值"),
        ))
        layout.addWidget(self.choices)

        self.number = QtWidgets.QDoubleSpinBox()
        self.number.setObjectName(f"global_{slot}")
        self.number.setAccessibleName(f"{name} Global 數值")
        self.number.setRange(0, 10)
        self.number.setDecimals(2)
        self.number.setSingleStep(0.5)
        self.number.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        self.number.setValue(0.0 if value is None else value)
        self.value_field = QtWidgets.QStackedWidget()
        self.value_field.addWidget(_label("依建置姿勢", "inheritValue"))
        self.value_field.addWidget(self.number)
        layout.addWidget(self.value_field)
        self.hint = _label("", "fieldHint", wrap=True)
        layout.addWidget(self.hint)
        (self.inherit if value is None else self.override).setChecked(True)
        self.override.toggled.connect(self._refresh)
        self._refresh()

    def set_ik(self, active):
        self._ik = active
        self._refresh()

    def _refresh(self):
        enabled = self._available and not self._ik
        override = self.override.isChecked()
        self.choices.setEnabled(enabled)
        self.number.setEnabled(enabled and override)
        self.value_field.setCurrentIndex(int(override))
        if self._ik:
            hint = _FK_ONLY_HINT
        elif not self._available:
            hint = "這個 rig 沒有對應的 Global 屬性。"
        elif not override:
            hint = "使用 rig 回到建置姿勢時的 Global 值。"
        else:
            hint = "0 跟隨父層，10 跟隨角色主控。"
        self.hint.setText(hint)
        self.hint.setProperty("unavailable", not enabled)
        self.hint.style().unpolish(self.hint)
        self.hint.style().polish(self.hint)

    def value(self):
        return self.number.value() if self.override.isChecked() else None


class _RegionEditor(QtWidgets.QWidget):
    modeChanged = QtCore.Signal(str, str)

    def __init__(self, region, settings, plugs):
        super().__init__()
        self.setObjectName(f"inspect_{region}")
        self._region = region
        self.global_slot = _GLOBAL_SLOTS.get(region, region)
        self.global_control = None
        self.z_only = None
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(11)

        name = _REGION_NAMES[region]
        layout.addWidget(_label(name, "regionTitle"))
        if region in settings["modes"]:
            card, controls = _card()
            controls.addWidget(_label("輸出模式", "sectionTitle"))
            selector, (self.fk, self.ik) = _choices((
                ("FK", f"fk_{region}", f"{name}輸出 FK"),
                ("IK", f"ik_{region}", f"{name}輸出 IK"),
            ))
            controls.addWidget(selector)
            if region == "spine":
                controls.addWidget(_label("IK 會逐幀對齊脊椎曲線控制器。", "fieldHint", wrap=True))
            layout.addWidget(card)
            (self.ik if settings["modes"][region] == "ik" else self.fk).setChecked(True)
        if self.global_slot in settings["globals"]:
            self.global_control = _GlobalControl(self.global_slot, settings["globals"][self.global_slot], plugs)
            layout.addWidget(self.global_control)
        if region in settings["z_only"]:
            card, controls = _card()
            hinge = _HINGE_LABELS[region]
            controls.addWidget(_label(hinge, "sectionTitle"))
            self.z_only = QtWidgets.QCheckBox("只轉 Rotate Z")
            self.z_only.setObjectName(f"z_{region}")
            self.z_only.setAccessibleName(f"{hinge}只轉 Rotate Z")
            hint = _Z_ONLY_HINTS[region.split("_", 1)[0]]
            self.z_only.setAccessibleDescription(hint)
            self.z_only.setChecked(settings["z_only"][region])
            controls.addWidget(self.z_only, alignment=QtCore.Qt.AlignLeft)
            controls.addWidget(_label(hint, "fieldHint", wrap=True))
            self.z_hint = _label(_FK_ONLY_HINT, "fieldHint", wrap=True)
            self.z_hint.setProperty("unavailable", True)
            controls.addWidget(self.z_hint)
            layout.addWidget(card)
        if region in settings["modes"]:
            self.ik.toggled.connect(self._update_mode)
            self._update_mode(self.ik.isChecked())
        layout.addStretch()

    def _update_mode(self, ik):
        if self.global_control is not None:
            self.global_control.set_ik(ik)
        if self.z_only is not None:
            self.z_only.setEnabled(not ik)
            self.z_hint.setVisible(ik)
        self.modeChanged.emit(self._region, self.mode())

    def mode(self):
        return "ik" if self.ik.isChecked() else "fk"


class BakeSettingsDialog(QtWidgets.QDialog):
    def __init__(self, settings, global_plugs=None, parent=None):
        super().__init__(parent)
        self.setObjectName("humanoidBakeDialog")
        self.setWindowTitle("ADV 烘焙設定面板")
        self.setStyleSheet(_STYLE)
        self.resize(930, 615)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(14)

        header = QtWidgets.QHBoxLayout()
        header.setSpacing(11)
        stripe = QtWidgets.QFrame()
        stripe.setObjectName("titleStripe")
        stripe.setFixedSize(3, 24)
        header.addWidget(stripe)
        header.addWidget(_label("ADV 烘焙設定面板", "dialogTitle"), stretch=1)
        layout.addLayout(header)

        content = QtWidgets.QHBoxLayout()
        content.setSpacing(14)
        layout.addLayout(content, 1)

        overview = QtWidgets.QFrame()
        overview.setObjectName("overview")
        overview_layout = QtWidgets.QVBoxLayout(overview)
        overview_layout.setContentsMargins(12, 10, 12, 12)
        overview_layout.setSpacing(8)
        overview_header = QtWidgets.QHBoxLayout()
        overview_header.addWidget(_label("部位總覽", "sectionTitle"))
        overview_header.addStretch()
        overview_header.addWidget(_label("正面", "viewLabel"))
        overview_layout.addLayout(overview_header)
        self._figure = BakeFigure(settings["modes"], overview)
        overview_layout.addWidget(self._figure, 1)
        content.addWidget(overview, 1)

        inspector = QtWidgets.QFrame()
        inspector.setObjectName("inspector")
        inspector.setFixedWidth(296)
        inspector_layout = QtWidgets.QVBoxLayout(inspector)
        inspector_layout.setContentsMargins(13, 11, 13, 12)
        inspector_layout.setSpacing(8)
        inspector_layout.addWidget(_label("目前選取", "quietText"))
        self._inspector = QtWidgets.QStackedWidget(inspector)
        inspector_layout.addWidget(self._inspector, 1)
        content.addWidget(inspector)

        self._editors = {}
        for region in _REGION_ORDER:
            page = _RegionEditor(region, settings, global_plugs)
            page.modeChanged.connect(self._figure.set_mode)
            self._inspector.addWidget(page)
            self._editors[region] = page
        self._figure.regionSelected.connect(self._select_region)
        self._select_region("arm_R")

        divider = QtWidgets.QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)

        footer = QtWidgets.QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(_label("回到主面板按「套用」才會開始烘焙。", "quietText", wrap=True), 1)
        cancel = QtWidgets.QPushButton("取消")
        cancel.setObjectName("cancelButton")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        save = QtWidgets.QPushButton("確定")
        save.setObjectName("saveButton")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        footer.addWidget(save)
        layout.addLayout(footer)

    def _select_region(self, region):
        self._figure.set_region(region)
        self._inspector.setCurrentWidget(self._editors[region])

    def settings(self):
        modes, globals_, z_only = {}, {}, {}
        for region, editor in self._editors.items():
            if region in MODE_LABELS:
                modes[region] = editor.mode()
            if editor.global_control is not None:
                globals_[editor.global_slot] = editor.global_control.value()
            if editor.z_only is not None:
                z_only[region] = editor.z_only.isChecked()
        return {"modes": modes, "globals": globals_, "z_only": z_only}
