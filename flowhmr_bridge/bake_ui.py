"""AdvancedSkeleton bake settings with a body overview and a per-region inspector."""
from __future__ import annotations

from pathlib import Path

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # Maya 2024 and earlier
    from PySide2 import QtCore, QtGui, QtWidgets

from .fields import DoubleSpinBox, refresh_style
from .graphite import paint_graphite
from .bake_figure import BakeFigure
from .bake_settings import GLOBAL_LIMBS, MODE_LABELS, SWITCH_CONTROLS
from .bake_settings import AXES, BODY_PARTS, IK_GROUPS, PANEL_PARTS, DEFAULT_CHANNELS, output_filter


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

_STYLE = """
    QWidget#humanoidBakeDialog { background: #101010; }
    QLabel, QCheckBox, QRadioButton { color: #eaeaea; font-size: 12px; }
    QLabel#panelTitle { color: #f4f4f4; font-size: 15px; font-weight: bold; }
    QFrame#inspector QLabel#panelTitle { font-size: 14px; font-weight: bold; }
    QFrame#inspector QLabel, QFrame#inspector QRadioButton, QFrame#inspector QCheckBox,
    QFrame#inspector QLineEdit { font-size: 11px; }
    QFrame#inspector QLabel#sectionTitle { font-size: 12px; }
    QLabel#sectionTitle { color: #ececec; font-size: 14px; font-weight: bold; }
    QLabel#quietText, QLabel#fieldHint { color: #cecece; font-size: 11px; }
    QLabel#fieldHint[unavailable="true"] { color: #c6d5e3; }
    QFrame#fieldInset {
        background: #202020; border: 1px solid #919191; border-radius: 5px;
    }
    QFrame#divider { border: none; background: #505050; }
    QStackedWidget#basicInspector, QWidget#advancedPage { background: transparent; }
    QPushButton[choice="true"], QPushButton[paperButton="true"] {
        background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #424447,stop:1 #202225); color: #eeeeee; border: 1px solid #9e9e9e;
        border-radius: 3px; padding: 3px 5px; font-size: 12px; font-weight: bold;
    }
    QPushButton[choice="true"] { border-radius: 0; font-size: 12px; padding: 1px 4px; }
    QPushButton[edge="first"] { border-top-left-radius: 4px; border-bottom-left-radius: 4px; }
    QPushButton[edge="last"] { border-top-right-radius: 4px; border-bottom-right-radius: 4px; }
    QPushButton[choice="true"]:hover, QPushButton[paperButton="true"]:hover { background: #434548; }
    QPushButton[choice="true"]:checked {
        color: #151515; background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #fff49a, stop:.45 #f6df37, stop:1 #bba418); border-color: #ebd600;
    }
    QPushButton[choice="true"]:disabled, QPushButton[paperButton="true"]:disabled { color: #b3b3b3; background: #414141; border-color: #545454; }
    QPushButton[paperButton="true"]:pressed { background: #e0c900; color: #151515; }
    QDoubleSpinBox {
        background: #151515; color: #f0f0f0; border: 1px solid #8d8d8d;
        border-radius: 3px; padding: 1px 3px; font-size: 11px;
    }
    QDoubleSpinBox:disabled, QCheckBox:disabled, QRadioButton:disabled { color: #a4a4a4; }
    QPushButton:focus, QDoubleSpinBox:focus { border-color: #5bf3b2; }
    QRadioButton, QCheckBox { spacing: 4px; }
    QRadioButton::indicator { width: 10px; height: 10px; border-radius: 6px; border: 1px solid #c1c1c1; }
    QRadioButton::indicator:checked {
        border: 1px solid #ffed0b;
        background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
                                    stop:0 #ffed0b, stop:0.48 #ffed0b, stop:0.55 #202020, stop:1 #202020);
    }
    QRadioButton::indicator:disabled { border-color: #6f6f6f; }
    QCheckBox::indicator:checked { image: url("@ICONS@/bridge_checked.svg"); }
    QCheckBox::indicator:indeterminate { image: url("@ICONS@/partial.svg"); }
    QPushButton#settingsSwitch {
        background: #7638cf; color: #ffffff; border-color: #414141; border-radius: 12px;
    }
    QPushButton#settingsSwitch:hover { background: #8550df; }
    QPushButton#settingsSwitch:pressed { background: #5b21b6; color: #ffffff; }
    QPushButton#settingsSwitch:disabled { background: #414141; color: #aaa; border-color: #545454; }
    QLineEdit { background: #141414; color: #eee; border: 1px solid #666; border-radius: 3px; }
""".replace("@ICONS@", (Path(__file__).resolve().parent / "icons").as_posix())


class HudFrame(QtWidgets.QFrame):
    """Charcoal panels with the same fine hatch as the main workspace."""

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        area = QtCore.QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        fill = QtGui.QLinearGradient(area.topLeft(), area.topRight())
        fill.setColorAt(0, QtGui.QColor("#242424"))
        fill.setColorAt(1, QtGui.QColor("#141414"))
        painter.setBrush(fill)
        painter.setPen(QtGui.QColor("#525252"))
        painter.drawRoundedRect(area, 5, 5)
        paint_graphite(painter, self.rect())
        painter.end()


class _TitleMark(QtWidgets.QFrame):
    def __init__(self):
        super().__init__()
        self.setFixedSize(5, 18)
        self.setStyleSheet("background: #ffed0b; border: none;")


def _heading(text):
    row = QtWidgets.QHBoxLayout()
    row.setSpacing(5)
    row.addWidget(_TitleMark())
    row.addWidget(_label(text, "panelTitle"), 1)
    return row


def _divider():
    rule = QtWidgets.QFrame()
    rule.setObjectName("divider")
    rule.setFixedHeight(1)
    return rule


def _section_header(title):
    bar = HudFrame()
    heading = _heading(title)
    heading.setContentsMargins(4, 2, 4, 2)
    bar.setLayout(heading)
    return bar, heading.itemAt(1).widget()


def _advanced_section(title):
    section = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(section)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    bar, label = _section_header(title)
    layout.addWidget(bar)
    grid = QtWidgets.QGridLayout()
    grid.setContentsMargins(3, 0, 3, 2)
    grid.setHorizontalSpacing(3)
    grid.setVerticalSpacing(2)
    layout.addLayout(grid)
    return section, grid, label


def _mode_row(label):
    modes = ("fk", "blend", "ik")
    row, buttons = _choices((caption, mode, f"{label} {caption}")
                            for mode, caption in zip(modes, ("FK", "混合", "IK")))
    return row, dict(zip(modes, buttons))


def _action_icon(detect):
    pixmap = QtGui.QPixmap(32, 32)
    pixmap.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.Antialiasing)
    painter.scale(2, 2)
    painter.setPen(QtGui.QPen(QtGui.QColor("#e7e7e7"), 1.4))
    if detect:
        painter.drawEllipse(QtCore.QRectF(3, 3, 10, 10))
        for x1, y1, x2, y2 in ((8, 0.5, 8, 4), (8, 12, 8, 15.5),
                               (0.5, 8, 4, 8), (12, 8, 15.5, 8)):
            painter.drawLine(QtCore.QLineF(x1, y1, x2, y2))
    else:
        painter.drawArc(QtCore.QRectF(2, 2, 12, 12), 35 * 16, 290 * 16)
        painter.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(13.6, 1), QtCore.QPointF(13.1, 5),
                                              QtCore.QPointF(9.4, 4.2)]))
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QtGui.QIcon(pixmap)


def _label(text, name="", parent=None, wrap=False):
    label = QtWidgets.QLabel(text, parent)
    label.setObjectName(name)
    label.setWordWrap(wrap)
    return label


def _choices(options):
    group = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(group)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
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
    buttons[0].setProperty("edge", "first")
    buttons[-1].setProperty("edge", "last")
    return group, buttons


_SETTING_LABEL_WIDTH = 76


def _settings_grid(parent):
    grid = QtWidgets.QGridLayout(parent)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(5)
    grid.setVerticalSpacing(3)
    grid.setColumnMinimumWidth(0, _SETTING_LABEL_WIDTH)
    grid.setColumnStretch(1, 1)
    return grid


class _GlobalControl(QtWidgets.QFrame):
    def __init__(self, slot, value, plugs):
        super().__init__()
        name = _GLOBAL_LABELS[slot]
        plug = plugs.get(slot) if plugs is not None else None
        self._available = plugs is None or plug is not None
        self._ik = False
        if plug:
            self.setToolTip(plug)
        layout = _settings_grid(self)
        layout.addWidget(_label(f"{name} Global", "sectionTitle"), 0, 0, QtCore.Qt.AlignTop)
        self.choices = QtWidgets.QWidget()
        options = QtWidgets.QVBoxLayout(self.choices)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(1)
        self.inherit = QtWidgets.QRadioButton("沿用 Rig")
        self.override = QtWidgets.QRadioButton("指定數值")
        for button, key in ((self.inherit, "inherit"), (self.override, "override")):
            button.setObjectName(f"{key}_{slot}")
            button.setAccessibleName(f"{name} Global {button.text()}")
            options.addWidget(button)
        layout.addWidget(self.choices, 0, 1)

        self.number = DoubleSpinBox()
        self.number.setObjectName(f"global_{slot}")
        self.number.setAccessibleName(f"{name} Global 數值")
        self.number.setRange(0, 10)
        self.number.setDecimals(2)
        self.number.setSingleStep(0.5)
        self.number.setValue(0.0 if value is None else value)
        self.value_field = QtWidgets.QWidget()
        value_row = QtWidgets.QHBoxLayout(self.value_field)
        value_row.setContentsMargins(0, 2, 0, 0)
        value_row.addWidget(_label("0–10", "quietText"))
        value_row.addWidget(self.number, 1)
        options.addWidget(self.value_field)
        self.hint = _label("", "fieldHint", wrap=True)
        layout.addWidget(self.hint, 1, 0, 1, 2)
        (self.inherit if value is None else self.override).setChecked(True)
        self.override.toggled.connect(self._refresh)
        self._refresh()

    def set_plug(self, slot, plugs):
        plug = (plugs or {}).get(slot)
        self._available = plugs is None or plug is not None
        self.setToolTip(plug or "")
        self._refresh()

    def set_ik(self, active):
        self._ik = active
        self._refresh()

    def set_detected(self, plug, value):
        self._available = True
        self.setToolTip(plug)
        self.number.setValue(value)
        self.override.setChecked(True)
        self._refresh()

    def _refresh(self):
        enabled = self._available and not self._ik
        override = self.override.isChecked()
        self.choices.setEnabled(enabled)
        self.number.setEnabled(enabled and override)
        self.value_field.setVisible(override)
        if not self._available:
            hint = "這個 rig 沒有對應的 Global 屬性。"
        elif not override:
            hint = "使用 rig 回到建置姿勢時的 Global 值。"
        else:
            hint = "0 跟隨父層，10 跟隨角色主控。"
        self.hint.setText(hint)
        self.hint.setProperty("unavailable", not enabled)
        refresh_style(self.hint)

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
        layout.setSpacing(5)

        name = _REGION_NAMES[region]
        title, self.region_title = _section_header("選取部位：" + name)
        layout.addWidget(title)
        if region in settings["modes"]:
            card = QtWidgets.QWidget()
            controls = _settings_grid(card)
            controls.addWidget(_label("輸出模式", "sectionTitle"), 0, 0)
            selector, (self.fk, self.mix, self.ik) = _choices((
                ("FK", f"fk_{region}", f"{name}輸出 FK"),
                ("混合", f"blend_{region}", f"{name}混合 FK 和 IK"),
                ("IK", f"ik_{region}", f"{name}輸出 IK"),
            ))
            controls.addWidget(selector, 0, 1)
            self.blend_row = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(self.blend_row)
            row.setContentsMargins(0, 0, 0, 0)
            self.blend = DoubleSpinBox()
            self.blend.setAccessibleName(f"{name} FKIKBlend")
            self.blend.setRange(0, 10)
            self.blend.setDecimals(2)
            self.blend.setKeyboardTracking(False)
            self.blend.setSingleStep(0.1)
            self.blend.setValue(settings.get("blends", {}).get(region, 5))
            row.setSpacing(2)
            row.addWidget(_label("FK 0", "fieldHint"))
            row.addWidget(self.blend, 1)
            row.addWidget(_label("10 IK", "fieldHint"))
            controls.addWidget(self.blend_row, 1, 0, 1, 2)
            if region == "spine":
                controls.addWidget(_label("IK 會逐幀對齊脊椎曲線控制器。", "fieldHint", wrap=True), 3, 0, 1, 2)
            layout.addWidget(card)
            self.mode_buttons = {"fk": self.fk, "blend": self.mix, "ik": self.ik}
            self.set_saved_mode(settings["modes"][region])
        if self.global_slot in settings["globals"]:
            self.global_control = _GlobalControl(self.global_slot, settings["globals"][self.global_slot], plugs)
            if region in settings["modes"]:
                self.global_divider = _divider()
                layout.addWidget(self.global_divider)
            layout.addWidget(self.global_control)
        if region in settings["z_only"]:
            card = QtWidgets.QWidget()
            controls = _settings_grid(card)
            controls.setColumnMinimumWidth(0, 0)
            hinge = _HINGE_LABELS[region]
            controls.addWidget(_label(hinge, "sectionTitle"), 0, 0)
            self.z_only = QtWidgets.QCheckBox("只計算 Rotate Z")
            self.z_only.setObjectName(f"z_{region}")
            self.z_only.setAccessibleName(f"{hinge}只計算Rotate Z")
            hint = _Z_ONLY_HINTS[region.split("_", 1)[0]]
            self.z_only.setAccessibleDescription(hint)
            self.z_only.setChecked(settings["z_only"][region])
            inset = QtWidgets.QFrame()
            inset.setObjectName("fieldInset")
            checkbox_row = QtWidgets.QHBoxLayout(inset)
            checkbox_row.setContentsMargins(3, 2, 3, 2)
            checkbox_row.addWidget(self.z_only)
            controls.addWidget(inset, 0, 1)
            self.z_only.setToolTip(hint)
            controls.addWidget(_label(hint, "fieldHint", wrap=True), 1, 0, 1, 2)
            self.hinge_card = card
            self.hinge_divider = _divider()
            layout.addWidget(self.hinge_divider)
            layout.addWidget(card)
        if region in settings["modes"]:
            for button in self.mode_buttons.values():
                button.toggled.connect(self._update_mode)
            self.blend.valueChanged.connect(self._blend_changed)
            self.mix.toggled.connect(self._enter_blend)
            self._update_mode()
        layout.addStretch()

    def mode_from_weight(self):
        weight = self.blend.value()
        return "fk" if weight == 0 else "ik" if weight == 10 else "blend"

    def set_saved_mode(self, mode):
        self.mode_buttons[self.mode_from_weight() if mode == "blend" else mode].setChecked(True)

    def _blend_changed(self, *_):
        if self.mix.isChecked() and self.mode_from_weight() != "blend":
            self.mode_buttons[self.mode_from_weight()].setChecked(True)
        else:
            self._update_mode()

    def _enter_blend(self, checked):
        if checked and self.mode_from_weight() != "blend":
            self.blend.setValue(5)

    def _update_mode(self, *_):
        mixing = self.mix.isChecked()
        ik = self.ik.isChecked() or (mixing and self.blend.value() == 10)
        self.blend_row.setVisible(mixing)
        if self.global_control is not None:
            self.global_control.set_ik(ik)
            self.global_control.setVisible(not ik)
            self.global_divider.setVisible(not ik)
        if self.z_only is not None:
            self.z_only.setEnabled(not ik)
            self.hinge_card.setVisible(not ik)
            self.hinge_divider.setVisible(not ik)
        self.modeChanged.emit(self._region, self.mode())

    def mode(self):
        if self.mix.isChecked():
            return "blend"
        return "ik" if self.ik.isChecked() else "fk"


class _InspectorStack(QtWidgets.QStackedWidget):
    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page else super().minimumSizeHint()

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page else super().sizeHint()


class BakeSettingsPanel(QtWidgets.QWidget):
    detectionReported = QtCore.Signal(str)
    historyChanged = QtCore.Signal(bool, bool)
    positionsChanged = QtCore.Signal(object)

    def sizeHint(self):
        # Let the inspector scroll rather than forcing the whole workspace taller.
        return self.minimumSizeHint()

    def __init__(self, settings, global_plugs=None, parent=None, main=None, positions=None):
        super().__init__(parent)
        self._main = main
        self.setObjectName("humanoidBakeDialog")
        self.setWindowTitle("ADV 烘焙設定面板")
        self.setStyleSheet(_STYLE)
        self.setAttribute(QtCore.Qt.WA_StyledBackground)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        content = QtWidgets.QHBoxLayout()
        content.setSpacing(5)
        layout.addLayout(content, 1)

        overview = HudFrame()
        overview.setObjectName("overview")
        overview_layout = QtWidgets.QVBoxLayout(overview)
        overview_layout.setContentsMargins(4, 3, 4, 2)
        overview_layout.setSpacing(1)
        heading = _heading("ADV 烘焙設定面板")
        self.advanced = QtWidgets.QPushButton("進階設定")
        self.advanced.setObjectName("settingsSwitch")
        self.advanced.setCheckable(True)
        self.advanced.setProperty("paperButton", True)
        self.header = HudFrame()
        self.header.setLayout(heading)
        heading.setContentsMargins(7, 2, 5, 2)
        layout.insertWidget(0, self.header)
        self.detect_button = QtWidgets.QPushButton("偵測目前幀")
        self.detect_button.setAccessibleName("偵測並套用 Maya 目前該幀數位置設定")
        self.detect_button.setEnabled(bool(main))
        self.detect_button.setToolTip(
            f"讀取 {main} 在目前幀的 IK／FK、混合值和 Global，填入面板供確認。"
            if main else "請先在主面板選擇目標 rig。")
        self.detect_button.clicked.connect(self._detect_current_frame)
        reset_positions = QtWidgets.QPushButton("還原預設排列")
        reset_positions.setToolTip("還原部位標籤和連線端點的預設位置，並勾選所有烘焙部位。")
        for button in (self.detect_button, reset_positions):
            button.setAutoDefault(False)
            button.setProperty("paperButton", True)
            button.setIcon(_action_icon(detect=button is self.detect_button))
            button.setIconSize(QtCore.QSize(11, 11))
            heading.addWidget(button)
        heading.addWidget(self.advanced)
        self.advanced.setText("返回基本設定")
        self.advanced.ensurePolished()
        self.advanced.setFixedWidth(self.advanced.sizeHint().width())
        self._figure = BakeFigure(settings["modes"], overview, positions=positions)
        self._figure.positionsChanged.connect(self.positionsChanged.emit)
        reset_positions.clicked.connect(self._reset_layout_and_parts)
        overview_layout.addWidget(self._figure, 1)
        content.addWidget(overview, 7)

        inspector = HudFrame()
        inspector.setObjectName("inspector")
        inspector.setMinimumWidth(158)
        inspector.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Expanding)
        sidebar = QtWidgets.QVBoxLayout(inspector)
        sidebar.setContentsMargins(4, 4, 4, 4)
        sidebar.setSpacing(3)
        self.pages = QtWidgets.QStackedLayout()
        sidebar.addLayout(self.pages, 1)
        basic_page = QtWidgets.QWidget()
        basic_layout = QtWidgets.QVBoxLayout(basic_page)
        basic_layout.setContentsMargins(0, 0, 0, 0)
        self.pages.addWidget(basic_page)
        advanced_page = QtWidgets.QWidget()
        inspector_layout = QtWidgets.QVBoxLayout(advanced_page)
        inspector_layout.setContentsMargins(0, 0, 0, 0)
        inspector_layout.setSpacing(5)
        # Scroll inspector settings independently of the body map.
        self.advanced_scroll = QtWidgets.QScrollArea()
        self.advanced_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.advanced_scroll.setWidgetResizable(True)
        advanced_page.setObjectName("advancedPage")
        self.advanced_scroll.setWidget(advanced_page)
        self.pages.addWidget(self.advanced_scroll)
        self._inspector = _InspectorStack(inspector)
        self.detail_scroll = QtWidgets.QScrollArea()
        self.detail_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setWidget(self._inspector)
        for scroll in (self.detail_scroll, self.advanced_scroll):
            scroll.setStyleSheet("QScrollArea {background:transparent;}")
            scroll.viewport().setAutoFillBackground(False)
            scroll.widget().setAutoFillBackground(False)
        self._inspector.setObjectName("basicInspector")
        basic_layout.addWidget(self.detail_scroll, 1)
        content.addWidget(inspector, 5)

        self._editors = {}
        for region in _REGION_ORDER:
            page = _RegionEditor(region, settings, global_plugs)
            page.modeChanged.connect(self._figure.set_mode)
            if region in MODE_LABELS:
                self._figure.set_mode(region, page.mode())
                self._figure.set_blend(region, page.blend.value())
                page.blend.valueChanged.connect(lambda value, r=region: self._figure.set_blend(r, value))
            self._inspector.addWidget(page)
            self._editors[region] = page
        self._figure.regionSelected.connect(self._inspect_region)
        self._select_region("arm_R")
        self.region_parts = {region: [region] for region in ("head", "neck", "spine")}
        for side in ("L", "R"):
            for chain, parts in (("arm", ("shoulder", "arm", "forearm", "hand")),
                                 ("leg", ("thigh", "shin", "foot"))):
                self.region_parts[f"{chain}_{side}"] = [f"{part}_{side}" for part in parts]
        self._part_regions = {part: region for region, parts in self.region_parts.items() for part in parts}
        self._part_regions.update({part: part[2:] for part in IK_GROUPS})
        self.part_checks = {}
        self.part_labels = {}
        for key, label in PANEL_PARTS.items():
            tag = self._figure.create_part_label(key, label)
            tag.clicked.connect(lambda checked=False, part=key: self._inspect_part(part))
            check = tag.bake_check
            check.toggled.connect(self._figure.update)
            self.part_labels[key] = tag
            self.part_checks[key] = check
        for region, parts in self.region_parts.items():
            master = self._figure.bake_checkbox(region)
            master.clicked.connect(lambda checked=False, r=region: self._toggle_region(r))
            for part in parts:
                self.part_checks[part].toggled.connect(lambda checked=False, r=region: self._sync_region(r))
        for group in IK_GROUPS:
            region = group[2:]
            self.part_checks[group].toggled.connect(lambda _, r=region: self._sync_region(r))
        self.mode_table, grid, _ = _advanced_section("解算模式（分部設定）")
        self._mode_rows = {}
        for row, (key, label) in enumerate(MODE_LABELS.items()):
            name = _label(label)
            grid.addWidget(name, row, 0)
            editor = self._editors[key]
            group, choices = _mode_row(label)
            for mode, button in choices.items():
                button.setObjectName(f"adv_{key}_{mode}")
                button.clicked.connect(lambda checked=False, k=key, m=mode: self._choose_mode(k, m))
            choices[editor.mode()].setChecked(True)
            editor.modeChanged.connect(lambda _, mode, c=choices: c[mode].setChecked(True))
            grid.addWidget(group, row, 1)
            self._mode_rows[key] = (name, group)
        inspector_layout.insertWidget(0, self.mode_table)
        self.details, detail, self.part_title = _advanced_section("選取部位")
        detail.setColumnMinimumWidth(0, _SETTING_LABEL_WIDTH)
        detail.setColumnStretch(1, 1)
        self.detail_mode_label = _label("解算模式", "sectionTitle")
        self.detail_modes, self.detail_buttons = _mode_row("選取部位")
        for mode, button in self.detail_buttons.items():
            button.clicked.connect(lambda checked=False, m=mode:
                                   self._inspector.currentWidget().mode_buttons[m].setChecked(True))
        detail.addWidget(self.detail_mode_label, 0, 0)
        detail.addWidget(self.detail_modes, 0, 1)
        self.inherited_mode = _label("")
        detail.addWidget(self.inherited_mode, 0, 1)
        self.mix_label = _label("混合值", "sectionTitle")
        self.mix_value = DoubleSpinBox()
        self.mix_value.setKeyboardTracking(False)
        self.mix_value.setRange(0, 10)
        self.mix_value.valueChanged.connect(lambda v: self._inspector.currentWidget().blend.setValue(v))
        detail.addWidget(self.mix_label, 1, 0)
        detail.addWidget(self.mix_value, 1, 1)
        self.global_label = _label("Global", "sectionTitle", wrap=True)
        self.global_value = DoubleSpinBox()
        self.global_value.setRange(-0.01, 10)
        self.global_value.setSingleStep(.01)
        self.global_value.setSpecialValueText("沿用 Rig")
        self.global_value.valueChanged.connect(self._edit_global)
        detail.addWidget(self.global_label, 2, 0)
        detail.addWidget(self.global_value, 2, 1)
        self.hinge_box = QtWidgets.QCheckBox("只計算 Rotate Z")
        self.hinge_box.clicked.connect(lambda: self._inspector.currentWidget().z_only.setChecked(
            self.hinge_box.isChecked()))
        self.hinge_label = _label("", "sectionTitle")
        self.hinge_field = QtWidgets.QWidget()
        hinge_field_layout = QtWidgets.QHBoxLayout(self.hinge_field)
        hinge_field_layout.setContentsMargins(0, 0, 0, 0)
        hinge_field_layout.setSpacing(5)
        hinge_inset = QtWidgets.QFrame()
        hinge_inset.setObjectName("fieldInset")
        hinge_row = QtWidgets.QHBoxLayout(hinge_inset)
        hinge_row.setContentsMargins(5, 2, 5, 2)
        hinge_row.addWidget(self.hinge_box)
        hinge_field_layout.addWidget(self.hinge_label)
        hinge_field_layout.addWidget(hinge_inset, 1)
        detail.addWidget(self.hinge_field, 3, 0, 1, 2)
        inspector_layout.insertWidget(1, self.details)
        for editor in self._editors.values():
            editor.modeChanged.connect(self._sync_detail)
        self.channel_box, grid, self.channel_title = _advanced_section("烘焙通道")
        self.channel_checks = {}
        self.channel_groups = []
        for index, key in enumerate(AXES):
            row, axis = divmod(index, 3)
            if axis == 0:
                name, english = (("平移", "Translate"), ("旋轉", "Rotate"), ("縮放", "Scale"))[row]
                master = QtWidgets.QCheckBox(name)
                master.setToolTip(f"{name} ({english})")
                self.channel_groups.append(master)
                master.clicked.connect(lambda checked=False, r=row: self._toggle_axes(r))
                grid.addWidget(master, row, 0)
            box = QtWidgets.QCheckBox(key[-1])
            box.setStyleSheet("QCheckBox {background:#1c1c1c;border:1px solid #4c5054;"
                              "border-radius:3px;padding:1px 3px;spacing:2px;}")
            box.setAccessibleName(key)
            self.channel_checks[key] = box
            box.toggled.connect(lambda _, r=row: self._sync_axes(r))
            grid.addWidget(box, row, axis + 1)
        self.channel_checks["visibility"] = QtWidgets.QCheckBox("可見性")
        self.channel_checks["visibility"].setToolTip("可見性 (Visibility)")
        grid.addWidget(self.channel_checks["visibility"], 3, 0, 1, 4)
        self.custom_check = QtWidgets.QCheckBox("自訂屬性")
        self.custom = QtWidgets.QLineEdit()
        self.custom.setPlaceholderText("FKIKBlend, Stretch")
        self.custom_check.toggled.connect(self.custom.setEnabled)
        grid.addWidget(self.custom_check, 4, 0)
        grid.addWidget(self.custom, 4, 1, 1, 3)
        inspector_layout.addWidget(self.channel_box)
        inspector_layout.addStretch()
        self._load_output(settings)
        self.advanced.toggled.connect(self._set_advanced)
        self._set_advanced(False)

        for region in MODE_LABELS:
            self._editors[region].modeChanged.connect(self._refresh_part_labels)
        self._init_history()

    def _init_history(self):
        # Track the backing controls shared by both pages, including incomplete
        # edits (an empty region selection is undoable even though it cannot bake).
        self._history_checks = list(self.part_checks.values())
        self._history_numbers = []
        for region, editor in self._editors.items():
            if region in MODE_LABELS:
                self._history_checks.extend(editor.mode_buttons.values())
                self._history_numbers.append(editor.blend)
            if editor.global_control is not None:
                control = editor.global_control
                self._history_checks.extend((control.inherit, control.override))
                self._history_numbers.append(control.number)
            if editor.z_only is not None:
                self._history_checks.append(editor.z_only)
        self._history = [self._snapshot()]
        self._history_index = 0
        self._replaying = False
        # A single click can update many controls (all/invert, detect, reset).
        self._history_timer = QtCore.QTimer(self)
        self._history_timer.setSingleShot(True)
        self._history_timer.timeout.connect(self._commit_history)
        for check in self._history_checks:
            check.toggled.connect(self._queue_history)
        for number in self._history_numbers:
            number.setKeyboardTracking(False)
            number.valueChanged.connect(self._queue_history)
        self.mix_value.setKeyboardTracking(False)
        self.global_value.setKeyboardTracking(False)
        self.custom.editingFinished.connect(self._queue_history)
        for check in (*self.channel_checks.values(), self.custom_check):
            check.toggled.connect(self._queue_history)
        self.custom.textEdited.connect(lambda _: self.historyChanged.emit(True, False))
        self.positionsChanged.connect(self._queue_history)

    def _snapshot(self):
        return (tuple(c.isChecked() for c in self._history_checks),
                tuple(n.value() for n in self._history_numbers),
                self._channel_states(), self._figure.positions())

    def _queue_history(self, *_):
        if not self._replaying and not self._loading_channels:
            self._history_timer.start(0)

    def _commit_history(self):
        self._history_timer.stop()
        state = self._snapshot()
        if state != self._history[self._history_index]:
            del self._history[self._history_index + 1:]
            self._history.append(state)
            self._history = self._history[-101:]
            self._history_index = len(self._history) - 1
        self.historyChanged.emit(self._history_index > 0, self._history_index + 1 < len(self._history))

    def step_history(self, delta):
        self._commit_history()
        index = self._history_index + delta
        if not 0 <= index < len(self._history):
            return
        checks, numbers, channel_states, positions = self._history[index]
        self._replaying = True
        try:
            for control, value in zip(self._history_numbers, numbers):
                control.setValue(value)
            for control, value in zip(self._history_checks, checks):
                control.setChecked(value)
            self._part_channels = channel_states.copy()
            self._show_part_channels()
            if self._figure.positions() != positions:
                self._figure.restore_positions(positions)
            self._sync_detail()
        finally:
            self._replaying = False
        self._history_index = index
        self.historyChanged.emit(index > 0, index + 1 < len(self._history))

    def set_target(self, main, plugs):
        self._main = main
        self.detect_button.setEnabled(bool(main))
        self.detect_button.setToolTip(f"讀取 {main} 在目前幀的設定。" if main else "請先選擇目標 rig。")
        for editor in self._editors.values():
            if editor.global_control is not None:
                editor.global_control.set_plug(editor.global_slot, plugs)
        self._sync_detail()

    def _sync_axes(self, row):
        states = [self.channel_checks[k].isChecked() for k in AXES[row * 3:row * 3 + 3]]
        self.channel_groups[row].setCheckState(QtCore.Qt.Checked if all(states) else
                                              QtCore.Qt.PartiallyChecked if any(states) else QtCore.Qt.Unchecked)

    def _toggle_axes(self, row):
        on = self.channel_groups[row].isChecked()
        for key in AXES[row * 3:row * 3 + 3]:
            self.channel_checks[key].setChecked(on)
        self._sync_axes(row)

    def _edit_global(self, value):
        control = self._inspector.currentWidget().global_control
        if value < 0:
            control.inherit.setChecked(True)
        else:
            control.number.setValue(value)
            control.override.setChecked(True)

    def _sync_detail(self, *_):
        if not hasattr(self, "details"):
            return
        editor = self._inspector.currentWidget()
        region = editor._region
        self.part_title.setText("選取部位：" + self._part_label)
        has_mode = region in MODE_LABELS
        part_kind = self._selected_part.split("_")[0] if self._selected_part else None
        inherited = has_mode and part_kind not in (None, "spine")
        show_detail_mode = has_mode and self.mode_table.isHidden()
        self.detail_mode_label.setVisible(show_detail_mode)
        self.detail_modes.setVisible(show_detail_mode and not inherited)
        self.inherited_mode.setVisible(show_detail_mode and inherited)
        if inherited:
            mode_text = self.detail_buttons[editor.mode()].text()
            self.inherited_mode.setText(f"沿用{MODE_LABELS[region]}（{mode_text}）")
        mixing = has_mode and not inherited and editor.mode() == "blend"
        for widget in (self.mix_label, self.mix_value):
            widget.setVisible(mixing)
        if has_mode:
            self.detail_buttons[editor.mode()].setChecked(True)
            with QtCore.QSignalBlocker(self.mix_value):
                self.mix_value.setValue(editor.blend.value())
        control = editor.global_control
        show_fk = not has_mode or editor.mode() != "ik"
        for widget in (self.global_label, self.global_value):
            widget.setVisible(control is not None and show_fk and
                              (not inherited or part_kind in ("arm", "thigh")))
        if control is not None:
            name = PANEL_PARTS[self._selected_part] if part_kind == "arm" else _GLOBAL_LABELS[editor.global_slot]
            self.global_label.setText(name + " Global")
            self.global_value.setEnabled(control.choices.isEnabled())
            self.global_value.setToolTip(control.hint.text())
            with QtCore.QSignalBlocker(self.global_value):
                value = control.value()
                self.global_value.setValue(-.01 if value is None else value)
        show_hinge = (editor.z_only is not None and show_fk and
                      (not inherited or part_kind in ("forearm", "shin")))
        self.details.setVisible(show_detail_mode or mixing or not self.global_value.isHidden() or show_hinge)
        self.hinge_field.setVisible(show_hinge)
        if editor.z_only is not None:
            self.hinge_label.setText(_HINGE_LABELS[region])
            self.hinge_box.setToolTip(editor.z_only.toolTip())
            self.hinge_box.setChecked(editor.z_only.isChecked())
            self.hinge_box.setEnabled(editor.z_only.isEnabled())

    def _inspect_part(self, part):
        self._inspect_region(self._part_regions[part], part)

    def _inspect_region(self, region, part=None):
        self._select_region(region, part)
        if self.advanced.isChecked():
            for key, tag in self.part_labels.items():
                tag.setChecked(key == part)
            selected_region = region if part is None else None
            self._figure.set_advanced_region(selected_region)
            self._show_mode_row(selected_region)
            self.advanced_scroll.widget().layout().activate()
            bar = self.advanced_scroll.verticalScrollBar()
            bar.setValue(0 if selected_region in self._mode_rows else min(self.details.y(), bar.maximum()))

    def _show_mode_row(self, region):
        for key, widgets in self._mode_rows.items():
            for widget in widgets:
                widget.setVisible(key == region)
        self.mode_table.setVisible(region in self._mode_rows)
        self._sync_detail()

    def _choose_mode(self, region, mode):
        self._select_region(region)
        self._editors[region].mode_buttons[mode].setChecked(True)
        if mode == "ik" and "ik" + region in IK_GROUPS:
            self._select_region(region, "ik" + region)

    def _reset_layout_and_parts(self):
        self._figure.reset_positions()
        for box in self.part_checks.values():
            box.setChecked(True)
        self._commit_history()

    def _sync_region(self, region):
        states = [self.part_checks[key].isChecked() for key in self._region_visible_parts(region)]
        state = QtCore.Qt.Checked if all(states) else QtCore.Qt.PartiallyChecked if any(states) else QtCore.Qt.Unchecked
        self._figure.bake_checkbox(region).setCheckState(state)

    def _toggle_region(self, region):
        boxes = [self.part_checks[key] for key in self._region_visible_parts(region)]
        enabled = not all(box.isChecked() for box in boxes)
        for box in boxes:
            box.setChecked(enabled)

    def _region_visible_parts(self, region):
        group = "ik" + region
        if group in IK_GROUPS and self._editors[region].mode() == "ik":
            return [p for p in self.region_parts[region] if p not in IK_GROUPS[group]] + [group]
        return self.region_parts[region]

    def _active_parts(self):
        return [part for region in self.region_parts for part in self._region_visible_parts(region)]

    def _refresh_part_labels(self, *_):
        visible = self._active_parts()
        labels = {p: self.part_labels[p] for p in visible} if self.advanced.isChecked() else {}
        for part, widget in self.part_labels.items():
            widget.setVisible(part in labels)
        self._figure.set_part_checks(labels, self.part_checks)
        for region in self.region_parts:
            self._sync_region(region)
        if self._selected_part and self._selected_part not in visible:
            region = self._inspector.currentWidget()._region
            group = "ik" + region
            self._select_region(region, group if group in visible else None)

    def _set_advanced(self, active):
        returning = not active and self.pages.currentIndex() == 1
        if returning:
            self._commit_history()
            self._part_channels = dict.fromkeys(PANEL_PARTS, (tuple(DEFAULT_CHANNELS), False, ""))
            self._show_part_channels()
            self._commit_history()
        self.pages.setCurrentIndex(1 if active else 0)
        for tag in self.part_labels.values():
            tag.setChecked(False)
        self._figure.set_advanced_region(None)
        self._show_mode_row(None)
        self._sync_detail()
        self.advanced.setText("返回基本設定" if active else "進階設定")
        self._refresh_part_labels()
        if not active:
            active_parts = self._active_parts()
            count = sum(self.part_checks[part].isChecked() for part in active_parts)
            if count < len(active_parts) or any(
                axes != tuple(DEFAULT_CHANNELS) or enabled
                for axes, enabled, _ in self._channel_states().values()
            ):
                self.advanced.setToolTip(f"已使用進階篩選：{count} 個部位。點選以調整部位與通道。")
            else:
                self.advanced.setToolTip("調整烘焙部位與通道。")
        else:
            self.advanced.setToolTip("返回基本設定並重設烘焙通道，保留部位勾選。")

    def _load_output(self, settings):
        output = settings.get("output", {})
        saved = settings.get("panel_parts", {})
        regions = output.get("regions", BODY_PARTS)
        for key, box in self.part_checks.items():
            box.setChecked(saved[key]["checked"] if key in saved else
                           any(p in regions for p in IK_GROUPS.get(key, (key,))))
        self._part_channels = {}
        for part in PANEL_PARTS:
            profile = saved.get(part, output.get("part_channels", {}).get(part, output))
            custom = profile.get("custom", [])
            self._part_channels[part] = (tuple(profile.get("channels", DEFAULT_CHANNELS)),
                                         bool(custom), ", ".join(custom))
        self._show_part_channels()

    def _channel_states(self):
        states = self._part_channels.copy()
        if self._selected_part:
            axes = tuple(key for key, box in self.channel_checks.items() if box.isChecked())
            states[self._selected_part] = (axes, self.custom_check.isChecked(), self.custom.text())
        return states

    def _show_part_channels(self):
        part = self._selected_part
        self.channel_title.setText(f"烘焙通道（{PANEL_PARTS[part]}）" if part else "烘焙通道（請選取部位）")
        self.channel_box.setEnabled(bool(part))
        self._loading_channels = True
        axes, enabled, custom = self._part_channels.get(part, ((), False, ""))
        for key, box in self.channel_checks.items():
            box.setChecked(key in axes)
        self.custom.setText(custom)
        self.custom_check.setChecked(enabled)
        self.custom.setEnabled(enabled)
        self._loading_channels = False

    def load_settings(self, settings):
        self._load_output(settings)
        for region, editor in self._editors.items():
            if region in settings["modes"]:
                editor.blend.setValue(settings.get("blends", {}).get(region, 5))
                editor.set_saved_mode(settings["modes"][region])
            if editor.global_control is not None:
                control = editor.global_control
                value = settings["globals"].get(editor.global_slot)
                control.number.setValue(0 if value is None else value)
                (control.inherit if value is None else control.override).setChecked(True)
            if editor.z_only is not None:
                editor.z_only.setChecked(settings["z_only"][region])
        self._commit_history()
        self._sync_detail()

    def _select_region(self, region, part=None):
        if hasattr(self, "_part_channels"):
            self._part_channels = self._channel_states()
        self._selected_part = part
        self._part_label = PANEL_PARTS[part] if part else _REGION_NAMES[region]
        self._figure.set_region(region)
        self._inspector.setCurrentWidget(self._editors[region])
        self.detail_scroll.verticalScrollBar().setValue(0)
        self._sync_detail()
        if hasattr(self, "_part_channels"):
            self._show_part_channels()

    def _detect_current_frame(self):
        from maya import cmds
        from .character import global_plugs

        if not self._main or not cmds.objExists(":" + self._main):
            self.detectionReported.emit("找不到目標 rig，請回主面板重新選擇。")
            return
        prefix = ":" + self._main[:-len("Main")]
        frame = cmds.currentTime(query=True)
        plugs = global_plugs(prefix)
        skipped = []

        def read(plug, label):
            if plug and cmds.objExists(plug):
                try:
                    value = cmds.getAttr(plug, time=frame)
                    if isinstance(value, (int, float)) and 0 <= value <= 10:
                        return value
                except (RuntimeError, ValueError):
                    pass
            skipped.append(label)
            return None

        for region, editor in self._editors.items():
            if region in SWITCH_CONTROLS:
                plug = f"{prefix}{SWITCH_CONTROLS[region]}.FKIKBlend"
                value = read(plug, MODE_LABELS[region] + " IK／FK")
                if value is not None:
                    editor.blend.setValue(value)
                    editor.set_saved_mode("blend")
            if editor.global_control is not None:
                slot = editor.global_slot
                plug = plugs.get(slot)
                value = read(plug, _GLOBAL_LABELS[slot] + " Global")
                if value is not None:
                    editor.global_control.set_detected(plug, value)

        message = f"{self._main} · 第 {frame:.12g} 幀。請確認讀取結果，套用時會儲存面板設定。"
        if skipped:
            message += "\n以下項目無法讀取，保留原值：" + "、".join(skipped)
        self._sync_detail()
        self._commit_history()
        self.detectionReported.emit(message)

    def settings(self):
        modes, globals_, z_only = {}, {}, {}
        for region, editor in self._editors.items():
            if region in MODE_LABELS:
                modes[region] = editor.mode()
            if editor.global_control is not None:
                globals_[editor.global_slot] = editor.global_control.value()
            if editor.z_only is not None:
                z_only[region] = editor.z_only.isChecked()
        result = {"modes": modes, "globals": globals_, "z_only": z_only}
        regions = []
        profiles = {}
        panel_parts = {}
        active = self._active_parts()
        for part, (axes, enabled, text) in self._channel_states().items():
            custom = text.replace("，", ",").replace(",", " ").split() if enabled else []
            if enabled and not custom:
                raise ValueError(f"請輸入{PANEL_PARTS[part]}要烘焙的自訂屬性名稱。")
            checked = self.part_checks[part].isChecked()
            profile = {"channels": list(axes), "custom": custom}
            panel_parts[part] = dict(profile, checked=checked)
            if part in active:
                for member in IK_GROUPS.get(part, (part,)):
                    if checked:
                        regions.append(member)
                    if axes != tuple(DEFAULT_CHANNELS) or custom:
                        profiles[member] = profile
        result["panel_parts"] = panel_parts
        if len(regions) != len(BODY_PARTS) or profiles:
            result["output"] = output_filter(regions, DEFAULT_CHANNELS, [], part_channels=profiles or None)
        blends = {r: self._editors[r].blend.value() for r, mode in modes.items() if mode == "blend"}
        if blends:
            result["blends"] = blends
        return result
