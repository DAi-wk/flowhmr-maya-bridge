"""Dockable Maya panel: pick a finished FlowHMR job and apply it to a rig.

Five modes:
  原始動作          — the FlowHMR preview solver drives ADV from the job's SMPL-H samples
  AdvancedSkeleton — ADV's own MoCapLibrary (flowhmr_bridge.adv)
  自訂對應          — any rig through a mapping profile (flowhmr_bridge.generic), edited in
                      the separate mapping editor (flowhmr_bridge.mapping_ui)
  自訂＋HMR 求解    — the same profile, but FlowHMR's preview solver runs on the rig's skin
                      skeleton and the controls follow it (flowhmr_bridge.custom_preview)
  HMR 角色 FBX      — an ADV rig follows the character FBX FlowHMR's preview exported for that
                      rig's own skin skeleton (flowhmr_bridge.character); a local file, no download

    import flowhmr_bridge.ui
    flowhmr_bridge.ui.show()
"""
from __future__ import annotations

import json
import math
import threading
import time
import traceback
from pathlib import Path

import maya.cmds as cmds
from maya.app.general.mayaMixin import MayaQWidgetDockableMixin

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # Maya 2024 and earlier
    from PySide2 import QtCore, QtGui, QtWidgets

from . import __version__, adv, bake_settings, character, custom_preview, generic, layers, selected_layer
from . import client as client_mod
from . import timing as timing_mod
from . import story_photos
from .storyboard import Board, draw_selection_border
from .fields import ComboBox, SpinBox, refresh_style
from .graphite import paint_graphite
from .range_timeline import BlockingTimeline, RangeTimeline

OPTION_ROOT = "flowhmrBridgeRoot"
OPTION_MODE = "flowhmrBridgeMode"
OPTION_BAKE_SIZE = "flowhmrBridgeBakeSize_"
OPTION_STORY_SHEET_WIDTH = "flowHMRBridgeStorySheetWidth"
OPTION_PROFILE = "flowhmrBridgeProfile"
OPTION_CHAR_DIR = "flowhmrBridgeCharacterDir"
OPTION_REFINE = "flowhmrBridgeRefineSpread"
OPTION_PORT = "flowhmrBridgePort"  # 0 = find it (desktop app, web server, defaults)
OPTION_Z_ONLY = "flowhmrBridgeZOnlyElbows"
OPTION_Z_ONLY_KNEES = "flowhmrBridgeZOnlyKnees"
OPTION_BAKE_SETTINGS = "flowhmrBridgeRawBakeSettings"
OPTION_FIGURE_POSITIONS = "flowhmrBridgeAdvFigurePositions"
CUSTOM_MODES = ("custom", "custom_hmr")
PREVIEW_MODES = ("raw", "custom_hmr")  # read the job's SMPL-H stream and run FlowHMR's preview solver
LEGACY_MODES = ("adv", "custom", "character")
LEGACY_COLOR = "#8a8a8a"
CURRENT_COLOR = "#ffffff"
LEGACY_TIP = "舊版：不使用 HMR 預覽求解器，結果和 HMR 的角色預覽不同。建議改用上面的 HMR 預覽求解模式。"
MODES = (  # (text, data, tooltip), in menu order
    ("原始動作 → ADV（HMR 預覽求解器）", "raw", "ADV rig：在 rig 的蒙皮骨架上跑 HMR 預覽的求解器，結果和 HMR 角色預覽相同。"),
    ("自訂對應＋HMR 預覽求解（任意 rig）", "custom_hmr", "任意 rig：用對應設定的控制器跟著 HMR 預覽求解的結果。"),
    ("AdvancedSkeleton 動捕庫（舊版）", "adv", LEGACY_TIP + "\n用 ADV 自己的 MoCapLibrary 套用 FlowHMR 匯出的 FBX，需要 AdvancedSkeleton。"),
    ("自訂對應（舊版，校正對齊）", "custom", LEGACY_TIP + "\n用 FlowHMR 的 FBX 和靜置姿勢校正，套到對應設定的控制器。"),
    ("HMR 角色 FBX（舊版，ADV rig）", "character", LEGACY_TIP + "\n用從 FlowHMR 手動匯出的角色 FBX，套到同一個 ADV rig。"),
)
POLL_MS = 3000
CHARACTER_HINT = ("在 FlowHMR 預覽裡，替這個人物套用 rig 自己的蒙皮 FBX 當角色並儲存重定向，"
                  "再按「匯出 FBX…」，格式選「目前角色 FBX」（不用勾「包含蒙皮網格」）。"
                  "瀏覽器會把檔案存到下載資料夾，選了任務後這裡會自動找最新的一個。")
STATUS = {"done": "完成", "running": "生成中", "queued": "排隊中", "waiting_user": "等待選人（請在 FlowHMR 選擇）",
          "failed": "失敗", "cancelled": "已取消", "cancel_requested": "取消中"}
_panel = None
_DEFAULT_WIDTH = 980
_DEFAULT_HEIGHT = 530
_UPPER_HEIGHT = 366
_TASK_LIST_HEIGHT = 176
_TASK_ROW_HEIGHT = _TASK_LIST_HEIGHT // 2
_TASK_PREVIEW_WIDTH = 96
_MODE_BAR_HEIGHT = 27
_STORY_WINDOW_SIZE = (1479, 890)
_STORY_SHEET_WIDTH = 674


class _JobCards(QtWidgets.QListWidget):
    def __init__(self):
        super().__init__()
        self.setViewMode(QtWidgets.QListView.ListMode)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.setItemDelegate(_JobCardDelegate(self))


class _JobCardDelegate(QtWidgets.QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QtCore.QSize(1, _TASK_ROW_HEIGHT)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        rect = option.rect.adjusted(2, 2, -2, -2)
        selected = bool(option.state & QtWidgets.QStyle.State_Selected)
        fill = QtGui.QLinearGradient(rect.topLeft(), rect.bottomRight())
        fill.setColorAt(0, QtGui.QColor("#464120" if selected else "#292929"))
        fill.setColorAt(1, QtGui.QColor("#242310" if selected else "#181818"))
        painter.setBrush(fill)
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffe600" if selected else "#555555"), 2 if selected else 1))
        painter.drawRoundedRect(rect, 5, 5)
        paint_graphite(painter, rect.adjusted(1, 1, -1, -1))
        preview = QtCore.QRect(rect.left() + 5, rect.top() + 3, _TASK_PREVIEW_WIDTH, rect.height() - 6)
        painter.fillRect(preview, QtGui.QColor("#101010"))
        icon = index.data(QtCore.Qt.DecorationRole)
        if icon and not icon.isNull():
            icon.paint(painter, preview)
        else:
            painter.setPen(QtGui.QColor("#999999"))
            painter.drawText(preview, QtCore.Qt.AlignCenter, "▶")

        title, _, details = index.data().partition("\n")
        body = rect.adjusted(_TASK_PREVIEW_WIDTH + 14, 0, -6, 0)
        body.setHeight(2 * option.fontMetrics.height() + 6)
        body.moveCenter(QtCore.QPoint(body.center().x(), rect.center().y()))
        usable = bool(index.flags() & QtCore.Qt.ItemIsSelectable)
        font = option.font
        font.setBold(True)
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QtGui.QColor("#ffffff" if usable else "#b9b9b9"))
        painter.drawText(body, QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop,
                         painter.fontMetrics().elidedText(title, QtCore.Qt.ElideMiddle, body.width()))
        font.setBold(False)
        font.setPixelSize(12)
        painter.setFont(font)
        status, _, info = details.partition(" · ")
        color = QtGui.QColor("#60f5b7" if usable else "#ffca58")
        fm = painter.fontMetrics()
        y = body.bottom() - fm.height() // 2 + 1
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QtCore.QPoint(body.left() + 4, y), 3, 3)
        body.setLeft(body.left() + 13)
        painter.setPen(color)
        painter.drawText(body, QtCore.Qt.AlignLeft | QtCore.Qt.AlignBottom,
                         fm.elidedText(status, QtCore.Qt.ElideRight, body.width()))
        body.setLeft(body.left() + fm.horizontalAdvance(status) + 8)
        if info and body.width() > 0:
            painter.setPen(QtGui.QColor("#dfdfdf"))
            painter.drawText(body, QtCore.Qt.AlignLeft | QtCore.Qt.AlignBottom,
                             fm.elidedText(info, QtCore.Qt.ElideRight, body.width()))
        painter.restore()


class _Signals(QtCore.QObject):
    jobs = QtCore.Signal(object)
    thumbnail = QtCore.Signal(str, object)
    fbx = QtCore.Signal(object)


def _option(name, default):
    return cmds.optionVar(q=name) if cmds.optionVar(exists=name) else default


def _saved_window_size(key, fallback):
    try:
        size = json.loads(_option(OPTION_BAKE_SIZE + key, "null"))
        if isinstance(size, list) and len(size) == 2 and all(
                type(n) is int and 0 < n <= 16777215 for n in size):
            return tuple(size)
    except (TypeError, ValueError):
        pass
    return fallback


def _load_bake_settings():
    elbows = bool(_option(OPTION_Z_ONLY, 0))
    knees = bool(_option(OPTION_Z_ONLY_KNEES, 0))
    try:
        saved = json.loads(_option(OPTION_BAKE_SETTINGS, "null"))
        return bake_settings.normalized_settings(saved, z_only=elbows, z_only_knees=knees)
    except (TypeError, ValueError):
        return bake_settings.normalized_settings(z_only=elbows, z_only_knees=knees)


def _symbol(kind, ink="#f4f4f4"):
    pix = QtGui.QPixmap(48, 40)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.scale(2, 2)
    color = QtGui.QColor(ink)
    p.setPen(QtGui.QPen(color, 1.6))
    if kind == "logo":
        p.setBrush(color)
        for x in (1, 11):
            p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(x+a, b) for a,b in ((0,16),(7,4),(13,4),(6,16))]))
    elif kind == "warning":
        p.setBrush(color)
        p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(2, 18), QtCore.QPoint(12, 1), QtCore.QPoint(22, 18)]))
        p.setPen(QtGui.QPen(QtGui.QColor("#111111"), 2))
        p.drawLine(12, 6, 12, 12)
        p.drawPoint(12, 15)
    elif kind == "refresh":
        p.drawArc(4, 3, 15, 14, 50 * 16, 285 * 16)
        p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(12, 6), QtCore.QPoint(18, 6), QtCore.QPoint(18, 1)]))
    elif kind in ("previous", "next"):
        tip, tail = (8, 15) if kind == "previous" else (16, 9)
        p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(tail, 4), QtCore.QPoint(tip, 10),
                                      QtCore.QPoint(tail, 16)]))
    elif kind == "trash":
        p.drawLine(4, 5, 20, 5)
        p.drawLine(9, 2, 15, 2)
        p.drawRect(6, 5, 12, 13)
        for x in (10, 14):
            p.drawLine(x, 8, x, 15)
    elif kind == "gear":
        p.translate(12, 10)
        p.drawEllipse(QtCore.QPointF(0, 0), 6, 6)
        p.drawEllipse(QtCore.QPointF(0, 0), 2, 2)
        for i in range(8):
            p.drawLine(0, 6, 0, 9)
            p.rotate(45)
    elif kind == "layers":
        for y in (3, 7, 11):
            p.drawPolyline(QtGui.QPolygon([QtCore.QPoint(3,y+3),QtCore.QPoint(12,y+7),QtCore.QPoint(21,y+3)]))
        p.drawLine(3,6,12,2)
        p.drawLine(12,2,21,6)
    elif kind == "play":
        p.setBrush(color)
        p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(6,3),QtCore.QPoint(18,10),QtCore.QPoint(6,17)]))
    else:
        p.drawEllipse(5,3,14,14)
        if kind == "on":
            p.setBrush(color)
            p.drawEllipse(9,7,6,6)
    p.end()
    return QtGui.QIcon(pix)


def _choices(combo, row):
    """Keep existing combo signals and state for keyboard and programmatic changes."""
    combo.hide()
    group = QtWidgets.QButtonGroup(combo)
    for index in range(combo.count()):
        button = QtWidgets.QPushButton(combo.itemText(index))
        button.setObjectName("modeChoice")
        button.setCheckable(True)
        button.setChecked(index == combo.currentIndex())
        group.addButton(button, index)
        button.clicked.connect(lambda checked=False, i=index: (combo.setCurrentIndex(i), combo.activated.emit(i)))
        button.setProperty("arrange", combo.count() == 2)
        def icon(checked, b=button, arrange=combo.count() == 2):
            ink = ("#ffed00" if arrange else "#111111") if checked else "#efefef"
            b.setIcon(_symbol("on" if checked else "off", ink))
        button.toggled.connect(icon)
        icon(button.isChecked())
        row.addSpacing(12 if combo.count() == 2 else 25)
        row.addWidget(button)
    combo.currentIndexChanged.connect(lambda i: group.button(i).setChecked(True) if i >= 0 else None)


class _Surface(QtWidgets.QFrame):
    """Paint the brushed finish over the stylesheet's base gradient."""

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        box = QtCore.QRectF(self.rect()).adjusted(1, 1, -1, -1)
        clip = QtGui.QPainterPath()
        clip.addRoundedRect(box, 5, 5)
        p.setClipPath(clip)
        if self.property("graphite"):
            paint_graphite(p, self.rect())
            p.end()
            return
        header = self.objectName() == "bridgeHeader"
        p.setPen(QtGui.QColor(255, 255, 255, 13 if header else 5))
        for x in range(-self.height(), self.width(), 5):
            p.drawLine(x, self.height(), x + self.height(), 0)
        if header:
            p.setPen(QtGui.QColor(255, 255, 255, 20))
            for i in range(8):
                path = QtGui.QPainterPath(QtCore.QPointF(260 + i * 10, 36))
                path.cubicTo(310 + i * 9, -23, 347 + i * 11, 52, 386 + i * 12, -6)
                p.drawPath(path)
        p.setPen(QtGui.QColor(255, 255, 255, 32))
        p.drawLine(5, 1, self.width() - 5, 1)
        p.end()


def _field_label(text):
    label = QtWidgets.QLabel(text)
    label.setFixedWidth(100)
    return label


def _connection_form(parent=None):
    form = QtWidgets.QFormLayout(parent) if parent is not None else QtWidgets.QFormLayout()
    form.setContentsMargins(12, 0, 6, 0)
    form.setHorizontalSpacing(5)
    form.setVerticalSpacing(1)
    form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
    return form


def _section(title):
    label = QtWidgets.QLabel("      " + title)
    icon = QtWidgets.QLabel(label)
    kind = {"FlowHMR 任務": "play", "烘培模式": "gear"}.get(title, "layers")
    icon.setPixmap(_symbol(kind).pixmap(20, 18))
    icon.setGeometry(11, 2, 20, 18)
    label.setFixedHeight(23)
    label.setObjectName("sectionHeading")
    return label


class _BakeButton(QtWidgets.QPushButton):
    use_red_style = False

    def paintEvent(self, event):
        if not self.use_red_style:
            return super().paintEvent(event)
        p = QtGui.QPainter(self)
        w, h = self.width(), self.height()
        enabled = self.isEnabled()
        if not enabled:
            top, bottom = "#595355", "#363234"
        elif self.isDown():
            top, bottom = "#65000a", "#a00814"
        elif self.underMouse():
            top, bottom = "#ed1224", "#81000a"
        else:
            top, bottom = "#c50516", "#580006"
        gradient = QtGui.QLinearGradient(0, 0, 0, h)
        gradient.setColorAt(0, QtGui.QColor(top))
        gradient.setColorAt(1, QtGui.QColor(bottom))
        def capsule(inset):
            path = QtGui.QPainterPath()
            radius = h / 2 - inset
            path.addRoundedRect(QtCore.QRectF(inset, inset, w - 2*inset, h - 2*inset),
                                radius, radius)
            return path

        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillPath(capsule(0), QtGui.QColor("#080506"))
        p.fillPath(capsule(1), QtGui.QBrush(gradient))
        ink = QtGui.QColor("#ffffff" if enabled else "#bdb7b8")
        font = self.font()
        font.setFamilies(["Noto Sans TC", "Noto Sans CJK TC", "Microsoft JhengHei UI", font.family()])
        font.setPixelSize(min(18, max(12, round(h * .56))))
        font.setWeight(QtGui.QFont.Black)
        p.setFont(font)
        metrics = p.fontMetrics()
        label = metrics.elidedText(self.text(), QtCore.Qt.ElideRight, max(0, w - 16))
        margin = min(w * .26, (w - metrics.horizontalAdvance(label)) / 2 - 12)
        if margin > 24:
            p.save()
            p.setClipPath(capsule(3))
            fade = QtGui.QLinearGradient(w - margin, 0, w, 0)
            fade.setColorAt(0, QtGui.QColor(255, 255, 255, 0))
            fade.setColorAt(1, QtGui.QColor(255, 255, 255, 65 if enabled else 25))
            p.setPen(QtGui.QPen(QtGui.QBrush(fade), .8))
            for x in range(int(w - margin), w, 13):
                p.drawLine(x, h, x + h, 0)
            p.restore()
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            p.setPen(QtGui.QPen(ink, .9))
            line = QtCore.QLineF(margin * .18, h / 2, margin * .90, h / 2)
            p.drawLine(line)
            p.setBrush(ink)
            for point in (line.p1(), line.p2()):
                p.drawEllipse(point, 1.2, 1.2)
            p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(ink)
        p.drawPath(capsule(2.5))
        if self.hasFocus():
            p.drawPath(capsule(4.5))
        glyphs = QtGui.QPainterPath()
        glyphs.setFillRule(QtCore.Qt.WindingFill)
        glyphs.addText(0, 0, font, label)
        glyphs.translate(QtCore.QRectF(self.rect()).center() - glyphs.boundingRect().center())
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillPath(glyphs, ink)
        if QtGui.QFontInfo(font).weight() < QtGui.QFont.Black:
            p.strokePath(glyphs, QtGui.QPen(ink, .35))
        p.end()


class _StatusGlow(QtWidgets.QGraphicsDropShadowEffect):
    def __init__(self, parent):
        super().__init__(parent)
        self.setOffset(0, 0)
        self.setBlurRadius(6)
        self.setColor(QtGui.QColor(255, 18, 26, 185))
        self.amount = 1.0
        self.setEnabled(False)

    def pulse(self, phase):
        self.amount = .55 + .45 * math.cos(2 * math.pi * phase)
        self.update()

    def draw(self, painter):
        painter.save()
        painter.setOpacity(painter.opacity() * self.amount)
        super().draw(painter)
        painter.restore()


class _ConnectionStatus(QtWidgets.QLabel):
    def __init__(self):
        super().__init__()
        self.setObjectName("connectionStatus")
        self.setTextFormat(QtCore.Qt.RichText)
        self._glow = _StatusGlow(self)
        self.setGraphicsEffect(self._glow)
        self._pulse = QtCore.QVariantAnimation(self)
        self._pulse.setDuration(2000)
        self._pulse.setLoopCount(-1)
        self._pulse.setStartValue(0.0)
        self._pulse.setEndValue(1.0)
        self._pulse.valueChanged.connect(self._glow.pulse)
        self._offline = False

    def set_connection(self, connected_text=None, *, invalid_root=False):
        if connected_text:
            self._offline = False
            self._pulse.stop()
            self._glow.setEnabled(False)
            color = "#ffab40" if invalid_root else "#52f2b3"
            self.setText(f"<span style='color:{color}'>● {connected_text}</span>")
        elif not self._offline:
            self._offline = True
            self._glow.setEnabled(True)
            self.setText("<span style='color:#ff4242'>● FlowHMR未連線</span>")
            if self.isVisible():
                self._pulse.start()

    def showEvent(self, event):
        super().showEvent(event)
        if self._offline:
            self._pulse.start()

    def hideEvent(self, event):
        self._pulse.stop()
        super().hideEvent(event)


class _SourceCue(QtWidgets.QWidget):
    """Display over the existing task section without intercepting input."""
    def __init__(self, section, rows):
        super().__init__(section)
        self.rows = rows
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.advance)
        self.amount = 1.
        self.hide()
        section.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Resize:
            self.setGeometry(obj.rect())
        return False

    def showEvent(self, event):
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.amount = 0. if self.parentWidget().underMouse() else 1.
        self.start = self.last = time.monotonic()
        self.timer.start(33)
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def advance(self):
        now = time.monotonic()
        delta = (now-self.last)/.2
        self.last = now
        self.amount = (max(0.,self.amount-delta) if self.parentWidget().underMouse()
                       else min(1.,self.amount+delta))
        self.update()

    def paintEvent(self, event):
        t = time.monotonic()-self.start
        pulse = .60 + .30*math.cos(2*math.pi*t/1.5)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setOpacity(pulse)
        border = QtCore.QRectF(self.rect()).adjusted(2,2,-2,-2)
        for width, alpha in ((6,32),(3,85),(1.7,255)):
            pen = QtGui.QPen(QtGui.QColor(255,48,54,alpha),width)
            pen.setCapStyle(QtCore.Qt.RoundCap)
            pen.setDashPattern([7/width,6/width])
            pen.setDashOffset(-((t*19)%13)/width)
            p.setPen(pen)
            p.drawRoundedRect(border,6,6)
        if self.amount > 0:
            p.setOpacity(pulse*self.amount)
            font = self.font()
            font.setBold(True)
            font.setPixelSize(14)
            p.setFont(font)
            text = "請選擇影片來源"
            w = p.fontMetrics().horizontalAdvance(text)+46
            p.translate(self.width()/2, self.rows.geometry().center().y())
            p.scale(1.3, 1.3)
            p.translate(-w/2, -15)
            pill = QtCore.QRectF(0,0,w,30)
            p.setPen(QtGui.QPen(QtGui.QColor(255,40,45,65),6))
            p.drawRoundedRect(pill,8,8)
            p.setBrush(QtGui.QColor("#180909"))
            p.setPen(QtGui.QPen(QtGui.QColor("#ff454b"),1.5))
            p.drawRoundedRect(pill,8,8)
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x,y) for x,y in
                ((13,10),(25,15),(21,17),(25,21),(23,23),(19,19),(17,23))]))
            for x,y in ((6,10),(8,5),(14,3)):
                p.drawLine(x,y,(x+13)//2,(y+10)//2)
            p.setPen(QtGui.QColor("white"))
            p.drawText(pill.adjusted(32,0,-10,0),QtCore.Qt.AlignCenter,text)
        p.end()


class RangeCard(QtWidgets.QFrame):
    def __init__(self, editor, first):
        super().__init__()
        self.editor = editor
        self.setFixedSize(RangeTimeline.EDITOR, RangeTimeline.ROW)
        self.setObjectName("rangeCard")
        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(9, 8, 3, 8)
        grid.setHorizontalSpacing(5)
        grid.setVerticalSpacing(2)
        self.method = ComboBox()
        for name, policy in (("僅烘焙範圍", "current"), ("保護前幀", "previous"),
                             ("保護後幀", "next"), ("保護前後幀", "both")):
            self.method.addItem(name, policy)
        self.method.setCurrentIndex(self.method.findData("both"))
        self.method.setToolTip("這一段的烘焙方式")
        grid.addWidget(QtWidgets.QLabel("烘焙方式"), 2, 0)
        grid.addWidget(self.method, 2, 1, 1, 3)
        self.reduce_check = QtWidgets.QCheckBox("精簡關鍵幀")
        self.reduce_check.setStyleSheet("color:#191919; background:transparent; font-size:11px;")
        self.precision = SpinBox()
        self.precision.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        self.precision.setRange(0, 100)
        self.precision.setSuffix("%")
        self.precision.setAlignment(QtCore.Qt.AlignCenter)
        self.precision.setAccessibleName("此範圍精簡關鍵幀精度")
        self.precision.setFixedWidth(64)
        self.precision.setValue(80)
        self.precision.setEnabled(False)
        self.reduce_check.toggled.connect(self.precision.setEnabled)
        self.reduce_check.setToolTip("只精簡此段的中間關鍵幀。精度越高，容許誤差越小。")
        reduction = QtWidgets.QHBoxLayout()
        reduction.addWidget(self.reduce_check)
        reduction.addStretch()
        reduction.addWidget(QtWidgets.QLabel("精度"))
        reduction.addWidget(self.precision)
        grid.addLayout(reduction, 3, 0, 1, 4)
        self.remove_button = QtWidgets.QPushButton("×")
        self.remove_button.setObjectName("deleteRange")
        self.remove_button.setFixedSize(24, 24)
        self.remove_button.clicked.connect(lambda: editor.remove_card(self))
        grid.addWidget(self.remove_button, 0, 4, 4, 1, QtCore.Qt.AlignVCenter)
        self.start = SpinBox()
        self.end = SpinBox()
        self.first = SpinBox()
        for spin in (self.start, self.end, self.first):
            spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
            spin.setAlignment(QtCore.Qt.AlignCenter)
            spin.setRange(-10000000, 10000000)
            spin.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.first.setValue(first)
        edit = self.first.lineEdit()
        self.before_guard = QtWidgets.QLabel("-1", edit)
        self.before_guard.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
        self.before_guard.setStyleSheet("color:#b92020; background:transparent; border:0; padding:0;")
        suffix_layout = QtWidgets.QHBoxLayout(edit)
        suffix_layout.setContentsMargins(0, 0, 2, 0)
        suffix_layout.addStretch()
        suffix_layout.addWidget(self.before_guard)
        self.before_guard.hide()
        self.preview = QtWidgets.QLabel()
        self.preview.setAlignment(QtCore.Qt.AlignCenter)
        self.preview.setObjectName("rangeEnd")
        self.preview.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        for r, c, name, widget in ((0, 0, "來源起始幀", self.start), (0, 2, "結束幀", self.end),
                                   (1, 0, "Maya 起始幀", self.first), (1, 2, "結束幀", self.preview)):
            label = QtWidgets.QLabel(name)
            label.setBuddy(widget)
            widget.setAccessibleName(("來源" if r == 0 else "Maya ") + name if c else name)
            grid.addWidget(label, r, c)
            grid.addWidget(widget, r, c + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        for widget in self.findChildren(QtWidgets.QWidget):
            widget.installEventFilter(self)
        self.method.currentIndexChanged.connect(editor.refresh)
        for spin in (self.start, self.end, self.first):
            spin.valueChanged.connect(editor.refresh)

    def set_before_guard(self, active):
        if self.before_guard.isHidden() == active:
            self.before_guard.setVisible(active)
            margin = self.before_guard.sizeHint().width() + 3 if active else 0
            self.first.lineEdit().setTextMargins(0, 0, margin, 0)
            self.first.setAlignment(QtCore.Qt.AlignRight if active else QtCore.Qt.AlignCenter)

    def eventFilter(self, obj, event):
        if event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.FocusIn):
            self.editor.select(self)
        return False

    def mousePressEvent(self, event):
        self.editor.select(self)
        super().mousePressEvent(event)

    def values(self):
        return self.start.value(), self.end.value(), self.first.value(), self.method.currentData()


def _seek_timeline(timeline, frame):
    low, high = timing_mod.playback_bounds()
    frame = min(high, max(low, frame))
    cmds.currentTime(frame, edit=True)
    timeline.set_frame(frame)


def _limit_destination(spin, bounds, duration=0):
    low, high = bounds
    first = math.ceil(low)
    latest = math.floor(round(high - duration, 8))
    # An oversized source remains editable. Validation blocks the bake until it fits.
    if latest < first:
        latest = math.floor(high)
    with QtCore.QSignalBlocker(spin):
        spin.setRange(first, max(first, latest))


def _timeline_tracks(timeline):
    scroll = QtWidgets.QScrollArea()
    scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.viewport().setObjectName("trackViewport")
    scroll.setWidget(timeline)
    scroll.setMinimumHeight(timeline.ROW)
    scroll.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Ignored)
    scroll.verticalScrollBar().setSingleStep(timeline.ROW)
    stack = QtWidgets.QVBoxLayout(timeline)
    stack.setContentsMargins(0, 0, 0, 0)
    stack.setSpacing(0)
    stack.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignRight)
    timeline.seekRequested.connect(lambda frame: _seek_timeline(timeline, frame))
    return scroll, stack


def _highlight_conflicting_frame(field, active):
    if bool(field.property("destinationConflict")) != active:
        field.setProperty("destinationConflict", active)
        refresh_style(field)
        field.update()


class RangeEditor(QtWidgets.QWidget):
    validityChanged = QtCore.Signal(bool)
    trackHeightChanged = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("rangeEditor")
        self.setAttribute(QtCore.Qt.WA_StyledBackground)
        self.cards = []
        self.initialized = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)
        row = QtWidgets.QHBoxLayout()
        self.source_fps = 30.0
        self.source_count = None
        self.active = None
        self.valid = False
        self.timeline = RangeTimeline()
        self.timeline.selected.connect(self.select_row)
        self.timeline.trackEdited.connect(self._edit_track)
        self.tracks, self.stack = _timeline_tracks(self.timeline)
        layout.addWidget(self.timeline.ruler)
        layout.addWidget(self.tracks)
        layout.addStretch(1)
        row.addWidget(_section("範圍操作"))
        row.addWidget(QtWidgets.QLabel("排列方式"))
        self.arrangement = ComboBox(self)
        self.arrangement.addItems(["手動指定", "自動連續排列"])
        _choices(self.arrangement, row)
        row.addStretch()
        actions = row
        self.sort_button = QtWidgets.QPushButton("↑↓  自動排序")
        self.sort_button.setToolTip("依 Maya 起始幀由小到大排列")
        add = QtWidgets.QPushButton("＋ 新增範圍")
        clear = QtWidgets.QPushButton("清空")
        clear.setIcon(_symbol("trash", "#181818"))
        for button, action in ((add, self.add_card), (self.sort_button, self.sort_cards), (clear, self.clear_cards)):
            button.setObjectName("rangeAction")
            button.setMinimumWidth(104)
            actions.addWidget(button)
            button.clicked.connect(action)
        bar = _Surface()
        bar.setObjectName("bridgeSection")
        actions.setContentsMargins(0, 2, 5, 2)
        actions.setSpacing(5)
        bar.setLayout(actions)
        bar.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        layout.addWidget(bar)
        self.warning = QtWidgets.QLabel()
        self.warning.setWordWrap(True)
        self.warning.setObjectName("rangeWarning")
        self.warning.hide()
        self.arrangement.currentIndexChanged.connect(self.refresh)

    def select_row(self, index):
        card = self.cards[index]
        self.select(card)

    def _edit_track(self, index, lane, action, start, end, delta):
        card = self.cards[index]
        if lane == 1:
            if card.first.isEnabled():
                if self.timeline.automatic and self.timeline.plan:
                    plan = self.timeline.plan
                    duration = plan[-1].last - plan[0].first
                    latest = math.floor(round(self.timeline.bounds[1] - duration, 8))
                    delta = min(delta, latest - start)
                card.first.setValue(start + delta)
            return

        minimum, maximum = card.start.minimum(), card.end.maximum()
        if action == "start":
            card.start.setValue(min(end, max(minimum, start + delta)))
        elif action == "end":
            card.end.setValue(max(start, min(maximum, end + delta)))
        else:
            offset = min(maximum - end, max(minimum - start, delta))
            if (card.start.value(), card.end.value()) != (start + offset, end + offset):
                # Shift both ends together so validation never sees a partial edit.
                with QtCore.QSignalBlocker(card.start), QtCore.QSignalBlocker(card.end):
                    card.start.setValue(start + offset)
                    card.end.setValue(end + offset)
                self.refresh()

    def select(self, card):
        if card not in self.cards or card is self.active:
            return
        self.active = card
        self._highlight()
        bar = self.tracks.verticalScrollBar()
        start = self.timeline.active * self.timeline.ROW
        end = start + self.timeline.ROW
        bar.setValue(min(start, max(bar.value(), end - self.tracks.viewport().height())))

    def _highlight(self):
        if self.active not in self.cards:
            self.active = self.cards[0] if self.cards else None
        self.timeline.active = self.cards.index(self.active) if self.cards else -1
        for card in self.cards:
            button = card.remove_button
            selected = card is self.active
            if button.property("glint") != selected:
                button.setProperty("glint", selected)
                refresh_style(button)
                button.update()
        self.timeline._sync_pulse()
        self.timeline.update()

    def add_card(self):
        self.initialized = True
        card = RangeCard(self, round(cmds.currentTime(q=True)))
        self.cards.append(card)
        self.stack.insertWidget(len(self.cards) - 1, card)
        self.active = card
        self.refresh()
        QtCore.QTimer.singleShot(0, self.scroll_to_end)

    def scroll_to_end(self):
        self.tracks.verticalScrollBar().setValue(self.tracks.verticalScrollBar().maximum())

    def remove_card(self, card):
        self.cards.remove(card)
        self.stack.removeWidget(card)
        card.hide()
        card.deleteLater()
        self.refresh()

    def clear_cards(self):
        for card in self.cards:
            self.stack.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards.clear()
        self.refresh()

    def sort_cards(self):
        self.cards.sort(key=lambda card: card.first.value())
        for i, card in enumerate(self.cards):
            self.stack.insertWidget(i, card)
        self.refresh()
        if self.active:
            self.tracks.ensureWidgetVisible(self.active, 0, 0)

    def refresh(self):
        automatic = self.arrangement.currentIndex() == 1
        self.timeline.automatic = automatic
        self.sort_button.setEnabled(not automatic and len(self.cards) > 1)
        for i, card in enumerate(self.cards):
            card.setAccessibleName(f"範圍 {i + 1:02d}")
            card.remove_button.setToolTip(f"刪除範圍 {i + 1:02d}")
            card.first.setEnabled(not automatic or i == 0)
        self.timeline.set_row_count(len(self.cards))
        visible_height = min(3, max(1, len(self.cards))) * self.timeline.ROW
        if self.tracks.maximumHeight() != visible_height:
            self.tracks.setFixedHeight(visible_height)
            self.trackHeightChanged.emit()
        self._highlight()
        valid = True
        try:
            self.rows()
        except adv.ApplyError as error:
            valid = False
            self.warning.setText(str(error).split("。請")[0])
            self.warning.setToolTip(str(error))
            self.warning.show()
        else:
            self.warning.hide()
        if valid != self.valid:
            self.valid = valid
            self.validityChanged.emit(valid)

    def rows(self):
        automatic = self.arrangement.currentIndex() == 1
        scene = timing_mod.scene_fps()
        bounds = timing_mod.playback_bounds()
        self.timeline.set_limits(bounds, self.source_count)
        _, source_end = self.timeline.source_window(self.source_fps, scene)
        maximum = math.floor(round(source_end, 8))
        if self.source_count:
            maximum = min(maximum, self.source_count - 1)
        for i, card in enumerate(self.cards):
            with QtCore.QSignalBlocker(card.start), QtCore.QSignalBlocker(card.end):
                card.start.setRange(0, maximum)
                card.end.setRange(0, maximum)
            card.first.setSpecialValueText("")
            duration = max(0, card.end.value() - card.start.value()) * scene / self.source_fps
            _limit_destination(card.first, bounds, duration if not automatic or i == 0 else 0)
        rows = [card.values() for card in self.cards]
        self.timeline.frame = cmds.currentTime(q=True)
        try:
            plan = character.range_plan(rows, scene, automatic, self.source_fps)
        except adv.ApplyError:
            self.timeline.set_plan([], self.source_fps, scene)
            for card in self.cards:
                card.set_before_guard(False)
                _highlight_conflicting_frame(card.first, False)
                _highlight_conflicting_frame(card.preview, False)
                card.preview.clear()
                card.preview.setToolTip("")
                card.setToolTip("")
            raise
        self.timeline.set_plan(plan, self.source_fps, scene)
        for card, segment, hits in zip(self.cards, plan, self.timeline.destination_conflicts):
            outside = segment.first > bounds[1] or round(segment.last, 8) > bounds[1]
            first, last = segment.guarded_span(bounds)
            card.set_before_guard(not outside and first < segment.first)
            for field, frame in ((card.first, segment.first), (card.preview, segment.last)):
                _highlight_conflicting_frame(field, not outside and any(hit.first <= frame <= hit.last for hit in hits))
            if outside:
                card.preview.setText("超出範圍")
                card.preview.setToolTip("請縮短來源範圍或調整 Maya 起始幀。")
                card.setToolTip(card.preview.toolTip())
                if not card.first.isEnabled():
                    card.first.setSpecialValueText("—")
                    with QtCore.QSignalBlocker(card.first):
                        card.first.setValue(card.first.minimum())
                continue
            if card.first.value() != segment.first:
                with QtCore.QSignalBlocker(card.first):
                    card.first.setValue(segment.first)
            text = f"Maya {segment.first}～{segment.last:.10g}"
            guards = [t for t in segment.guards if bounds[0] <= t <= bounds[1]]
            if guards:
                text += "  ·  保護幀 " + "、".join(f"{t:.10g}" for t in guards)
            suffix = ' <span style="color:#b92020">+1</span>' if last > segment.last else ""
            card.preview.setText(f"{segment.last:.10g}{suffix}")
            card.preview.setToolTip(text)
            card.setToolTip(text)
        character.validate_ranges(plan, bounds)
        if self.source_count:
            for i, segment in enumerate(plan, 1):
                if segment.start < 0 or segment.end >= self.source_count:
                    raise adv.ApplyError(f"第 {i} 段來源超出動捕範圍 0–{self.source_count - 1}（{self.source_fps:g} fps）。")
        return [(s.start, s.end, s.first, s.policy) for s in plan]


_POSE_DELETE_WIDTH = 18


def _pose_columns(parent):
    grid = QtWidgets.QGridLayout(parent)
    grid.setContentsMargins(6, 1, 4, 1)
    grid.setHorizontalSpacing(4)
    grid.setColumnMinimumWidth(0, 9)
    grid.setColumnStretch(1, 1)
    grid.setColumnStretch(2, 1)
    grid.setColumnMinimumWidth(3, _POSE_DELETE_WIDTH)
    return grid


class _PoseColumnLabel(QtWidgets.QLabel):
    def __init__(self, title):
        super().__init__(title)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QtGui.QPalette.WindowText))
        # A wider fallback font can still fit on one line beside the scrollbar.
        width = max(self.width(), self.fontMetrics().horizontalAdvance(self.text()) + 2)
        painter.scale(self.width() / width, 1)
        painter.drawText(QtCore.QRect(0, 0, width, self.height()), QtCore.Qt.AlignCenter, self.text())
        painter.end()


class _SourceFrameSpin(SpinBox):
    """Keep the empty frame distinct from 0 and the hint outside editable text."""
    HINT = "請輸入幀數"

    def __init__(self):
        super().__init__()
        field = self.lineEdit()
        field.installEventFilter(self)
        field.setPlaceholderText(self.HINT)
        palette = field.palette()
        palette.setColor(QtGui.QPalette.PlaceholderText, QtGui.QColor("#747474"))
        field.setPalette(palette)
        field.textChanged.connect(self._sync_arrows)
        self.valueChanged.connect(self._sync_arrows)
        self._sync_arrows()

    def _sync_arrows(self, *_):
        spin = QtWidgets.QAbstractSpinBox
        symbols = spin.UpDownArrows if self.lineEdit().text().strip() else spin.NoButtons
        if self.buttonSymbols() != symbols:
            self.setButtonSymbols(symbols)

    def textFromValue(self, value):
        return "" if value == -1 else super().textFromValue(value)

    def valueFromText(self, text):
        return -1 if not text else super().valueFromText(text)

    def validate(self, text, pos):
        if not text:
            return QtGui.QValidator.Acceptable, text, pos
        if not text.isdecimal():
            return QtGui.QValidator.Invalid, text, pos
        return super().validate(text, pos)

    def focusInEvent(self, event):
        self.lineEdit().setPlaceholderText("")
        super().focusInEvent(event)

    def eventFilter(self, obj, event):
        if event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.KeyPress) and obj is self.lineEdit():
            obj.setPlaceholderText("")
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        self.lineEdit().setPlaceholderText("")
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.lineEdit().setPlaceholderText(self.HINT)


class BlockingCard(QtWidgets.QFrame):
    def __init__(self, editor, source, destination):
        super().__init__()
        self.setObjectName("rangeCard")
        self.setFixedHeight(26)
        layout = _pose_columns(self)
        self.card_number = _PoseColumnLabel("")
        self.card_number.setStyleSheet("color:#181818; font-size:10px; font-weight:bold;")
        layout.addWidget(self.card_number, 0, 0)
        self.photo = None
        self.photo_field = QtWidgets.QPushButton()
        self.photo_field.setFixedHeight(22)
        self.photo_field.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.photo_field.setStyleSheet("QPushButton {color:#e5d1ff; background:#442d60;"
                                        "border:1px solid #915fcc; border-radius:3px; padding:0; font-size:10px;}")
        self.photo_field.clicked.connect(lambda: editor.board.photos.menu(self,self.photo_field))
        self.photo_field.hide()
        layout.addWidget(self.photo_field, 0, 1)
        self.source = _SourceFrameSpin()
        self.source.setToolTip("輸入影片來源幀（包含 0），或在分鏡模式選擇自訂照片。")
        self.destination = SpinBox()
        for column, (name, spin, value) in enumerate((
            ("動捕來源幀", self.source, source), ("Maya 目的幀", self.destination, destination)
        )):
            spin.setAccessibleName(name)
            # Qt can transfer focus before the spin box ignores the wheel event.
            spin.setFocusPolicy(QtCore.Qt.StrongFocus)
            spin.lineEdit().setFocusPolicy(QtCore.Qt.StrongFocus)
            spin.setKeyboardTracking(False)
            spin.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
            spin.setRange(-1 if column == 0 else -10000000, 10000000)
            spin.setAlignment(QtCore.Qt.AlignCenter)
            spin.setValue(value)
            spin.valueChanged.connect(editor.refresh)
            layout.addWidget(spin, 0, column + 1)
        self.remove_button = QtWidgets.QPushButton("×")
        self.remove_button.setObjectName("deleteRange")
        self.remove_button.setFixedSize(_POSE_DELETE_WIDTH, 22)
        self.remove_button.clicked.connect(lambda: editor.remove_point(self))
        layout.addWidget(self.remove_button, 0, 3)
        self.editor = editor
        for widget in self.findChildren(QtWidgets.QWidget):
            widget.installEventFilter(self)

    def display_source(self):
        self.source.setVisible(not self.photo)
        self.photo_field.setVisible(bool(self.photo))
        if self.photo:
            p = self.photo
            field = self.photo_field
            field.setToolTip(f"{p.path}\n{p.status}\n{p.detail}")
            field.setText("自訂:" + field.fontMetrics().elidedText(
                p.path.name, QtCore.Qt.ElideMiddle, max(45, self.width() // 2 - 52)))

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.property("activePoint"):
            return
        draw_selection_border(self, self.editor.timeline)

    def eventFilter(self, widget, event):
        if event.type() == QtCore.QEvent.Wheel:
            bar = self.editor.tracks.verticalScrollBar()
            if bar.maximum() > bar.minimum():
                QtWidgets.QApplication.sendEvent(bar, event)
                event.accept()
                return True
        if event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.FocusIn):
            self.editor.select(self)
        return False

    def mousePressEvent(self, event):
        self.editor.select(self)
        super().mousePressEvent(event)


class _BlockingFields(QtWidgets.QWidget):
    def paintEvent(self, event):
        # Logical coordinates keep the pattern anchored as the viewport resizes.
        painter = QtGui.QPainter(self)
        base = QtGui.QLinearGradient(0, 0, 230, 200)
        base.setColorAt(0, QtGui.QColor("#a5a5a5"))
        base.setColorAt(1, QtGui.QColor("#cdcdcd"))
        stripes = QtGui.QLinearGradient(0, 0, 39, 34)
        stripes.setSpread(QtGui.QGradient.RepeatSpread)
        stripes.setColorAt(0, QtGui.QColor(255, 255, 255, 0))
        stripes.setColorAt(1, QtGui.QColor(255, 255, 255, 48))
        painter.fillRect(event.rect(), base)
        painter.fillRect(event.rect(), stripes)
        painter.end()


class _BlockingPanelEdge(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedWidth(4)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor("#ffe600"))
        painter.setPen(QtGui.QColor("#b6a100"))
        for y in range(3, self.height(), 5):
            painter.drawPoint(1, y)
        painter.end()


class _BlockingMethodCombo(ComboBox):
    def paintEvent(self, event):
        option = QtWidgets.QStyleOptionComboBox()
        self.initStyleOption(option)
        painter = QtWidgets.QStylePainter(self)
        painter.drawComplexControl(QtWidgets.QStyle.CC_ComboBox, option)
        field = self.style().subControlRect(
            QtWidgets.QStyle.CC_ComboBox, option, QtWidgets.QStyle.SC_ComboBoxEditField, self
        ).adjusted(2, 0, -1, 0)
        if field.isEmpty():
            return
        text = option.currentText
        font = painter.font()
        font.setPixelSize(10)
        painter.setFont(font)
        width = max(field.width(), painter.fontMetrics().horizontalAdvance(text) + 2)
        painter.setClipRect(field)
        painter.translate(field.topLeft())
        painter.scale(field.width() / width, 1)
        painter.setPen(option.palette.color(QtGui.QPalette.ButtonText))
        painter.drawText(QtCore.QRect(0, 0, width, field.height()),
                         QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter | QtCore.Qt.TextSingleLine,
                         text)


class BlockingEditor(QtWidgets.QWidget):
    validityChanged = QtCore.Signal(bool)

    def __init__(self):
        super().__init__()
        self.valid = False
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.columns = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.columns.setChildrenCollapsible(False)
        self.columns.setHandleWidth(1)
        self.columns.setObjectName("storyColumns")
        self.columns.setStyleSheet("""
            QSplitter#storyColumns::handle:horizontal { background:#454545; }
            QSplitter#storyColumns::handle:horizontal:hover { background:#ffe305; }
        """)
        outer.addWidget(self.columns)
        editing = QtWidgets.QWidget()
        layout = QtWidgets.QGridLayout(editing)
        self.editing_layout = layout
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(0)
        layout.setVerticalSpacing(4)
        layout.setRowStretch(0, 1)
        layout.setColumnStretch(1, 52)
        self.method = _BlockingMethodCombo()
        for name, policy in (("本幀", "current"), ("首幀前幀+本幀", "previous"),
                             ("首幀前幀+本幀+尾幀後幀", "both")):
            self.method.addItem(name, policy)
        self.method.setCurrentIndex(self.method.findData("both"))
        self.tangent = ComboBox()
        for name in ("Stepped", "Auto", "Linear", "Spline", "Clamped"):
            self.tangent.addItem(name, "step" if name == "Stepped" else name.lower())
        options_bar = QtWidgets.QFrame()
        options_bar.setObjectName("blockingOptions")
        options = QtWidgets.QGridLayout(options_bar)
        options.setContentsMargins(5, 2, 5, 3)
        options.setHorizontalSpacing(6)
        options.setVerticalSpacing(2)
        options.setColumnStretch(1, 1)
        for row, (title, combo) in enumerate(
            (("烘焙方式", self.method), ("切線類型", self.tangent))
        ):
            combo.setAccessibleName(title)
            combo.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
            combo.setToolTip(combo.currentText())
            combo.currentTextChanged.connect(combo.setToolTip)
            options.addWidget(QtWidgets.QLabel(title), row, 0)
            options.addWidget(combo, row, 1)

        self.cards = []
        self.active = None
        self.source_fps = 30.0
        self.source_count = None
        self.raw_mode = True
        self.timeline = BlockingTimeline()
        self.timeline.dashAdvanced.connect(self._update_active_border)
        self.timeline.selected.connect(lambda index: self.select(self.cards[index]))
        self.timeline.trackEdited.connect(self._edit_track)
        self.timeline.seekRequested.connect(lambda frame: _seek_timeline(self.timeline, frame))
        plot_area = QtWidgets.QWidget()
        plot = QtWidgets.QVBoxLayout(plot_area)
        plot.setContentsMargins(0, 0, 0, 0)
        plot.setSpacing(4)
        plot.addWidget(self.timeline.ruler)
        plot.addWidget(self.timeline, 1)
        divider = QtWidgets.QFrame()
        divider.setObjectName("bridgeRule")
        divider.setFixedWidth(1)
        layout.addWidget(divider, 0, 2)
        self.tracks = QtWidgets.QScrollArea()
        self.tracks.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.tracks.setWidgetResizable(True)
        self.tracks.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        panel = QtWidgets.QWidget()
        panel.setFixedWidth(228)
        panel_columns = QtWidgets.QHBoxLayout(panel)
        panel_columns.setContentsMargins(0, 0, 0, 0)
        panel_columns.setSpacing(0)
        panel_content = QtWidgets.QVBoxLayout()
        panel_content.setSpacing(0)
        panel_columns.addLayout(panel_content, 1)
        edge = _BlockingPanelEdge()
        panel_columns.addWidget(edge)
        list_widget = _BlockingFields()
        list_widget.setObjectName("blockingFields")
        self.stack = QtWidgets.QVBoxLayout(list_widget)
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.stack.setSpacing(2)
        self.stack.setAlignment(QtCore.Qt.AlignTop)
        self.stack.setSizeConstraint(QtWidgets.QLayout.SetMinimumSize)
        header = QtWidgets.QFrame()
        header.setObjectName("blockingFieldsHeader")
        columns = _pose_columns(header)
        spacer = QtWidgets.QWidget()
        spacer.setFixedSize(_POSE_DELETE_WIDTH, 1)
        columns.addWidget(spacer, 0, 3)
        for index, title in enumerate(("卡", "動捕來源幀", "Maya 目的幀")):
            columns.addWidget(_PoseColumnLabel(title), 0, index)
        self.stack.addWidget(header)
        self.tracks.setWidget(list_widget)
        panel_content.addWidget(self.tracks, 1)
        panel_content.addWidget(options_bar)
        layout.addWidget(panel, 0, 3)

        footer = _Surface()
        footer.setObjectName("bridgeSection")
        actions = QtWidgets.QHBoxLayout(footer)
        actions.setContentsMargins(7, 2, 5, 2)
        actions.setSpacing(5)
        self.hint = QtWidgets.QLabel()
        self.hint.setWordWrap(True)
        actions.addWidget(self.hint, 1)
        self.board = Board(self, history_icon=_symbol)
        # The preview and frame table share the space above the full-width ruler.
        self.story_split = _StorySplit()
        preview_row = QtWidgets.QWidget()
        preview_layout = QtWidgets.QHBoxLayout(preview_row)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(0)
        preview_layout.addWidget(self.board.right, 1)
        preview_row.hide()
        self.story_split.addWidget(preview_row)
        self.story_split.addWidget(plot_area)
        self.story_split.setStretchFactor(0, 1)
        self.story_split.setStretchFactor(1, 1)
        self.columns.addWidget(self.board.sheet)
        self.columns.addWidget(editing)
        self.columns.handle(1).setToolTip("左右拖曳調整分鏡列表與預覽寬度")
        self.columns.setStretchFactor(0, 0)
        self.columns.setStretchFactor(1, 1)
        # Only the preview stretches. Qt can still shrink the sheet on narrow screens.
        sheet_width = _option(OPTION_STORY_SHEET_WIDTH, _STORY_SHEET_WIDTH)
        if type(sheet_width) is not int or not 0 < sheet_width <= 16777215:
            sheet_width = _STORY_SHEET_WIDTH
        self.columns.setSizes([sheet_width, _STORY_WINDOW_SIZE[0] - _STORY_SHEET_WIDTH])
        self.columns.splitterMoved.connect(self._remember_sheet_width)
        layout.addWidget(self.story_split, 0, 1)

        def arrange_story(active):
            # Move the same fields so edits and signal connections survive.
            layout.removeWidget(self.story_split)
            if active:
                preview_layout.addWidget(divider)
                preview_layout.addWidget(panel)
            else:
                layout.addWidget(divider, 0, 2)
                layout.addWidget(panel, 0, 3)
            layout.addWidget(self.story_split, 0, 1, 1, 3 if active else 1)
            preview_row.setVisible(active)
            divider.show()
            panel.show()

        self.board.modeChanged.connect(arrange_story)
        actions.addWidget(self.board)
        for title, action in (("＋ 新增幀點", self.add_point), ("清空", self.clear_points)):
            button = QtWidgets.QPushButton(title)
            button.setObjectName("rangeAction")
            button.clicked.connect(action)
            actions.addWidget(button)
        layout.addWidget(footer, 1, 1, 1, 3)
        self.method.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def _remember_sheet_width(self, *_):
        # A resize or a mode switch must not replace the user's last drag.
        if self.board.sheet.isVisible() and self.board.sheet.width() > 0:
            cmds.optionVar(iv=(OPTION_STORY_SHEET_WIDTH, self.board.sheet.width()))

    def points(self):
        return [(card.source.value(), card.destination.value()) for card in self.cards]

    def _edit_track(self, index, lane, _action, start, _end, delta):
        card = self.cards[index]
        spin = card.source if lane == 0 else card.destination
        frame = start + delta
        if lane == 0 and self.source_count:
            low = min(0, start)
            high = max(self.source_count - 1, start)
            frame = min(high, max(low, frame))
        spin.setValue(frame)

    def select(self, card):
        if card in self.cards:
            self.active = card
            self.timeline.active = self.cards.index(card)
            self.board.sync(card)
            self._highlight_point()
            self.tracks.ensureWidgetVisible(card, 0, 0)
            self.timeline.update()

    def _highlight_point(self):
        for card in self.cards:
            selected = card is self.active
            if card.property("activePoint") != selected:
                card.setProperty("activePoint", selected)
                refresh_style(card)
                card.update()

    def _update_active_border(self):
        if self.active:
            self.active.update()

    def add_point(self):
        points = self.points()
        source = -1
        low, high = timing_mod.playback_bounds()
        first, last = math.ceil(low), math.floor(high)
        destination = min(last, max(first, round(cmds.currentTime(q=True))))
        used = {frame for _, frame in points}
        if len({v for v in used if first <= v <= last}) >= last - first + 1:
            self.hint.setText("Maya 播放範圍內已無可用的整數幀。")
            return
        while destination in used:
            destination = destination + 1 if destination < last else first
        card = self.insert_point(source, destination)
        card.source.setFocus()
        card.source.lineEdit().setPlaceholderText(card.source.HINT)

    def insert_point(self, source, destination, refresh=True):
        card = BlockingCard(self, source, destination)
        self.cards.append(card)
        self.stack.addWidget(card)
        self.active = card
        if refresh:
            self.refresh()
            QtCore.QTimer.singleShot(0, lambda: self.tracks.ensureWidgetVisible(card, 0, 0)
                                     if card in self.cards else None)
        return card

    def remove_point(self, card):
        self.cards.remove(card)
        self.stack.removeWidget(card)
        card.hide()
        card.deleteLater()
        self.refresh()

    def clear_points(self):
        for card in self.cards:
            self.stack.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards.clear()
        self.refresh()

    def refresh(self):
        # Sort only the fields. The timeline keeps stable pair indices during a drag.
        for row, card in enumerate(sorted(self.cards, key=lambda c: c.destination.value()), 1):
            card.card_number.setText(str(row))
            card.display_source()
            if self.stack.indexOf(card) != row:
                self.stack.insertWidget(row, card)
        bounds = timing_mod.playback_bounds()
        self.timeline.set_limits(bounds, self.source_count)
        for card in self.cards:
            _limit_destination(card.destination, bounds)
        points = self.points()
        if self.active not in self.cards:
            self.active = self.cards[0] if self.cards else None
        self.timeline.active = self.cards.index(self.active) if self.active else -1
        self._highlight_point()
        state = (self.active, tuple(points), tuple(story_photos.source_key(c) for c in self.cards))
        if state != getattr(self, "_board_state", None):
            self.board.sync(self.active)
        self._board_state = state
        self.timeline.frame = cmds.currentTime(q=True)
        self.timeline.set_points(points, self.source_fps, timing_mod.scene_fps(),
                                 [c.photo for c in self.cards], self.raw_mode)
        issues = story_photos.check_cards(self.cards,self.raw_mode)
        for index, (card, hits) in enumerate(zip(self.cards, self.timeline.destination_conflicts), 1):
            _highlight_conflicting_frame(card.destination, bool(hits))
            card.setAccessibleName(f"幀點 {index:02d}")
            card.remove_button.setToolTip(f"刪除幀點 {index:02d}")

        destinations = [frame for _, frame in points]
        valid = False
        if not destinations:
            self.hint.setText("新增幀點，將動捕姿勢對應到 Maya 目的幀。")
        elif math.ceil(bounds[0]) > math.floor(bounds[1]):
            self.hint.setText("Maya 播放範圍內沒有整數幀。")
        elif len(set(destinations)) != len(destinations):
            self.hint.setText("Maya 目的幀重複，請調整幀點。")
        elif issues:
            self.hint.setText(issues if len(issues) < 95 else issues[:92]+"…")
        elif self.source_count and any(not c.photo and not 0 <= c.source.value() < self.source_count
                                       for c in self.cards):
            self.hint.setText(f"來源幀必須在動捕範圍 0–{self.source_count - 1} 之內。")
        else:
            valid = True
            first, last = min(destinations), max(destinations)
            text = f"所選層的烘焙通道在 {first}–{last} 幀只保留清單姿勢。"
            policy = self.method.currentData()
            if policy != "current":
                guards = [first - 1, last + 1] if policy == "both" else [first - 1]
                guards = [t for t in guards if bounds[0] <= t <= bounds[1]]
                if guards:
                    text += "保護幀：" + "、".join(map(str, guards))
            self.hint.setText(text)
        self.hint.setToolTip(issues or self.hint.text())
        if self.valid != valid:
            self.valid = valid
            self.validityChanged.emit(valid)


class _StoryHandle(QtWidgets.QSplitterHandle):
    def __init__(self, splitter):
        super().__init__(QtCore.Qt.Vertical, splitter)
        self.setCursor(QtCore.Qt.SplitVCursor)
        self.setToolTip("上下拖曳調整分鏡區高度，雙擊恢復預設")

    def mouseDoubleClickEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.splitter().reset_height()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor("#171717"))
        p.setPen(QtGui.QColor("#505050"))
        y = self.height() // 2
        p.drawLine(0, y, self.width(), y)
        p.fillRect(self.width()//2-32, y-1, 64, 3,
                   QtGui.QColor("#ffe305" if self.underMouse() else "#aaa"))
        p.end()


class _StorySplit(QtWidgets.QSplitter):
    OPTION = "flowHMRBridgeStoryHeightRatio"
    DEFAULT_RATIO = 626 / (626 + 174)  # preview and timeline, excluding the handle

    def __init__(self):
        super().__init__(QtCore.Qt.Vertical)
        self.setChildrenCollapsible(False)
        self.setHandleWidth(8)
        try:
            self.ratio = float(_option(self.OPTION, 0))
        except (TypeError, ValueError):
            self.ratio = 0
        self.splitterMoved.connect(self.remember)

    def createHandle(self):
        return _StoryHandle(self)

    def remember(self, pos, index):
        upper, lower = self.sizes()
        if upper and lower:
            self.ratio = upper / (upper + lower)
            cmds.optionVar(fv=(self.OPTION, self.ratio))

    def restore_height(self):
        if self.widget(0).isHidden():
            return
        total = max(1, self.height()-self.handleWidth())
        upper = round(total * (self.ratio if 0 < self.ratio < 1 else self.DEFAULT_RATIO))
        self.setSizes([max(1,upper), max(1,total-upper)])

    def reset_height(self):
        self.ratio = 0
        cmds.optionVar(fv=(self.OPTION, 0.0))
        self.restore_height()


class BridgePanel(MayaQWidgetDockableMixin, QtWidgets.QWidget):
    NAME = "FlowHMRBridgePanel"

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName(self.NAME)
        self.setAttribute(QtCore.Qt.WA_StyledBackground)
        # Set the family on descendants as well: Maya's host stylesheet can give
        # individual controls a different font from their parent widget.
        families = QtGui.QFontDatabase().families()
        family = next((f for f in ("Noto Sans TC", "Noto Sans CJK TC", "Microsoft JhengHei UI", "PingFang TC")
                       if f in families), self.font().family())
        # Use the same family for custom painting and native Qt controls as for QSS.
        panel_font = self.font()
        panel_font.setFamily(family)
        self.setFont(panel_font)
        # Windows Qt can expose the Black face as a separate family.
        heavy_family = family + " Black" if family + " Black" in families else family
        assets = Path(__file__).resolve().parent
        style = (assets / "bridge.qss").read_text(encoding="utf-8")
        style = style.replace("@FAMILY@", family).replace("@HEAVY_FAMILY@", heavy_family)
        style = style.replace("@BLACK_WEIGHT@", str(int(QtGui.QFont.Black)))
        self.setStyleSheet(style.replace("@ICONS@", (assets / "icons").as_posix()))
        self.setWindowTitle(f"FlowHMR Bridge {__version__}")
        self.client = client_mod.FlowHMRClient(root=_option(OPTION_ROOT, str(client_mod.DEFAULT_ROOT)),
                                               port=int(_option(OPTION_PORT, 0)) or None)
        self.signals = _Signals()
        self.signals.jobs.connect(self._on_jobs)
        self.signals.thumbnail.connect(self._on_thumbnail)
        self.signals.fbx.connect(self._on_fbx)
        self._jobs, self._signature, self._thumbs, self._asked = [], None, {}, set()
        self._can_apply = False
        self._polling = self._busy = False
        self._report_poll = False
        self.connected = False
        self._bake_settings = _load_bake_settings()
        self._build()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(POLL_MS)
        self.clock_timer = QtCore.QTimer(self)
        self.clock_timer.timeout.connect(self._sync_clock)
        self.clock_timer.start(125)
        self.refresh_rigs()
        self.poll(force=True)

    # ------------------------------------------------------------------ layout
    def _build(self):
        from .bake_ui import BakeSettingsPanel

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(4, 3, 4, 4)
        outer.setSpacing(3)
        header = _Surface()
        header.setObjectName("bridgeHeader")
        heading = QtWidgets.QHBoxLayout(header)
        heading.setContentsMargins(8, 2, 8, 2)
        heading.setSpacing(4)
        mark = QtWidgets.QLabel()
        mark.setPixmap(_symbol("logo", "#caff00").pixmap(32, 26))
        heading.addWidget(mark)
        divider = QtWidgets.QFrame()
        divider.setObjectName("bridgeHeaderLine")
        divider.setFixedSize(1, 14)
        heading.addWidget(divider)
        title = QtWidgets.QLabel(self.windowTitle())
        title.setObjectName("bridgeTitle")
        heading.addWidget(title, 1)
        self.history_tools = QtWidgets.QWidget()
        history_row = QtWidgets.QHBoxLayout(self.history_tools)
        history_row.setContentsMargins(0, 0, 0, 0)
        history_row.setSpacing(4)
        self.undo_panel = QtWidgets.QPushButton()
        self.undo_panel.setIcon(_symbol("previous"))
        self.redo_panel = QtWidgets.QPushButton()
        self.redo_panel.setIcon(_symbol("next", "#161616"))
        self.redo_panel.setObjectName("nextAction")
        for button, label, hint in (
            (self.undo_panel, "上一步", "撤銷上一個 ADV 面板操作"),
            (self.redo_panel, "下一步", "重做剛撤銷的 ADV 面板操作"),
        ):
            button.setAutoDefault(False)
            button.setAccessibleName(label)
            button.setToolTip(f"{label}：{hint}")
            button.setIconSize(QtCore.QSize(17, 16))
            button.setFixedSize(34, 25)
            button.setEnabled(False)
            history_row.addWidget(button)
        heading.addWidget(self.history_tools)
        outer.addWidget(header)
        main = QtWidgets.QWidget()
        main.setObjectName("bridgeControls")
        main.setAttribute(QtCore.Qt.WA_StyledBackground)
        outer.addWidget(main, 1)
        workspace = QtWidgets.QVBoxLayout(main)
        self._workspace_layout = workspace
        workspace.setContentsMargins(3, 1, 3, 1)
        workspace.setSpacing(2)
        # Pin the upper controls outside the timeline scroll area. Switching
        # sampling modes must never resize the body map or shift the task list.
        top = QtWidgets.QWidget()
        top.setObjectName("upperControls")
        top.setFixedHeight(_UPPER_HEIGHT)
        workspace.addWidget(top)
        scroll = QtWidgets.QScrollArea()
        scroll.setObjectName("mainScroll")
        self.main_scroll = scroll
        scroll.setWidgetResizable(True)
        timeline_area = QtWidgets.QWidget()
        workspace.addWidget(timeline_area, 1)
        timeline_layout = QtWidgets.QVBoxLayout(timeline_area)
        timeline_layout.setContentsMargins(0,0,0,0)
        timeline_layout.setSpacing(workspace.spacing())
        timeline_layout.addWidget(scroll, 1)
        result_strip = _Surface()
        self._result_strip = result_strip
        result_strip.setObjectName("resultStrip")
        result_row = QtWidgets.QHBoxLayout(result_strip)
        result_row.setContentsMargins(7, 5, 8, 3)
        outer.addWidget(result_strip)
        lower = QtWidgets.QWidget()
        lower.setObjectName("bakeControls")
        lower.setAttribute(QtCore.Qt.WA_StyledBackground)
        self.content_layout = layout = QtWidgets.QVBoxLayout(lower)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self.status = _ConnectionStatus()
        refresh = QtWidgets.QToolButton()
        refresh.setObjectName("refreshJobs")
        refresh.setIcon(_symbol("refresh"))
        refresh.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        refresh.setAccessibleName("重新整理")
        refresh.setToolTip("重新整理 FlowHMR 任務與場景 rig")
        refresh.setIconSize(QtCore.QSize(18, 16))
        refresh.setFixedSize(34, 28)
        refresh.clicked.connect(self._refresh_requested)
        heading.insertWidget(3, self.status)
        self.port_spin = SpinBox()
        self.port_spin.setRange(0, 65535)
        self.port_spin.setSpecialValueText("自動")
        self.port_spin.setValue(int(_option(OPTION_PORT, 0)))
        self.port_spin.setToolTip("FlowHMR 的本機埠號。「自動」會依序試：桌面版記錄的埠號、網頁版（start-web.cmd -ServerOnly）"
                                  "記錄的埠號、60550、8080（直接執行 app.py 的預設值）。網頁版用了其他埠號時，請在這裡輸入。")
        self.port_spin.editingFinished.connect(self._port_changed)
        self.port_spin.setFixedWidth(72)
        port_label = QtWidgets.QLabel("埠號")
        port_label.setBuddy(self.port_spin)
        heading.insertWidget(4, port_label)
        heading.insertWidget(5, self.port_spin)
        heading.insertWidget(6, refresh)
        upper = QtWidgets.QHBoxLayout(top)
        upper.setContentsMargins(0, 0, 0, 0)
        upper.setSpacing(2)
        source = QtWidgets.QVBoxLayout()
        source.setSpacing(3)
        upper.addLayout(source, 42)
        jobs, left = QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout()
        for column in (jobs, left):
            box = _Surface()
            box.setObjectName("bridgeSection")
            box.setProperty("graphite", True)
            box.setLayout(column)
            column.setContentsMargins(5, 2, 5, 2)
            column.setSpacing(1)
            if column is jobs:
                source.addWidget(box)
                box.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
            else:
                # Scroll Rig settings without resizing the task list or timeline.
                connection = QtWidgets.QScrollArea()
                connection.setObjectName("connectionScroll")
                connection.setWidgetResizable(True)
                connection.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
                connection.setFrameShape(QtWidgets.QFrame.NoFrame)
                connection.setWidget(box)
                source.addWidget(connection, 1)
        left.addWidget(_section("Rig設定"))
        left.setSpacing(0)

        jobs.addWidget(_section("FlowHMR 任務"))
        task_folder = QtWidgets.QWidget()
        task_folder.setObjectName("taskFolder")
        folder_form = _connection_form(task_folder)
        root_row = QtWidgets.QHBoxLayout()
        root_row.setSpacing(5)
        self.root_edit = QtWidgets.QLineEdit(str(self.client.root))
        self.root_edit.editingFinished.connect(self._root_changed)
        browse = QtWidgets.QToolButton(text="…")
        browse.setObjectName("browseRoot")
        browse.clicked.connect(self._browse_root)
        root_row.addWidget(self.root_edit, 1)
        root_row.addWidget(browse)
        self.root_label = _field_label("FlowHMR 資料夾")
        folder_form.addRow(self.root_label, root_row)
        self._check_root()
        jobs.addWidget(task_folder)
        connection_form = _connection_form()
        left.addLayout(connection_form)
        self.jobs_list = _JobCards()
        self.jobs_list.setIconSize(QtCore.QSize(_TASK_PREVIEW_WIDTH, _TASK_ROW_HEIGHT - 10))
        self.jobs_list.setSpacing(0)
        self.jobs_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.jobs_list.setTextElideMode(QtCore.Qt.ElideMiddle)
        self.jobs_list.itemSelectionChanged.connect(lambda: (self._suggest_character(), self._update_state()))
        self.jobs_list.setFixedHeight(_TASK_LIST_HEIGHT)
        jobs.addWidget(self.jobs_list)
        self.source_cue = _SourceCue(jobs.parentWidget(), self.jobs_list)

        self.mode_combo = ComboBox()
        # The HMR preview solver modes first; the older modes below, greyed and marked as such.
        for text, data, tip in MODES:
            self.mode_combo.addItem(text, data)
            index = self.mode_combo.count() - 1
            self.mode_combo.setItemData(index, tip, QtCore.Qt.ToolTipRole)
            color = LEGACY_COLOR if data in LEGACY_MODES else CURRENT_COLOR
            self.mode_combo.setItemData(index, QtGui.QBrush(QtGui.QColor(color)), QtCore.Qt.ForegroundRole)
            if data == PREVIEW_MODES[-1]:
                self.mode_combo.insertSeparator(self.mode_combo.count())
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(_option(OPTION_MODE, "raw"))))
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        connection_form.addRow(_field_label("Rig 類型"), self.mode_combo)

        # ADV mode
        self.adv_box = QtWidgets.QWidget()
        form = _connection_form(self.adv_box)
        rig_row = QtWidgets.QHBoxLayout()
        rig_row.setSpacing(5)
        self.rig_combo = ComboBox()
        self.rig_combo.currentIndexChanged.connect(self._update_state)
        rig_refresh = QtWidgets.QToolButton()
        rig_refresh.setIcon(_symbol("refresh"))
        rig_refresh.setMinimumWidth(38)
        rig_refresh.setToolTip("重新掃描場景中的 ADV rig")
        rig_refresh.clicked.connect(self.refresh_rigs)
        adv_browse = QtWidgets.QToolButton(text="ADV…")
        adv_browse.setToolTip("指定 AdvancedSkeleton.mel 的位置。通常不用：面板會從已載入的 ADV、ADV 安裝時建立的工具列按鈕、"
                              "Maya 的 script 路徑和使用者資料夾自動找，找到後會記住。")
        adv_browse.clicked.connect(self._browse_adv)
        rig_row.addWidget(self.rig_combo, 1)
        rig_row.addWidget(rig_refresh)
        rig_row.addWidget(adv_browse)
        form.addRow(_field_label("目標 Rig"), rig_row)
        left.addWidget(self.adv_box)

        # custom mode
        self.custom_box = QtWidgets.QWidget()
        form = _connection_form(self.custom_box)
        profile_row = QtWidgets.QHBoxLayout()
        self.profile_combo = ComboBox()
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        edit = QtWidgets.QToolButton(text="編輯…")
        edit.setToolTip("在人形定義面板中開啟這個設定")
        edit.clicked.connect(lambda: self.open_editor(self.profile_combo.currentData()))
        new = QtWidgets.QToolButton(text="新增…")
        new.setToolTip("開啟人形定義面板，建立新的人形定義（可用「自動偵測」）")
        new.clicked.connect(lambda: self.open_editor(None))
        profile_row.addWidget(self.profile_combo, 1)
        profile_row.addWidget(edit)
        profile_row.addWidget(new)
        form.addRow(_field_label("對應設定"), profile_row)
        ns_row = QtWidgets.QHBoxLayout()
        self.ns_combo = ComboBox()
        self.ns_combo.currentIndexChanged.connect(self._update_state)
        ns_refresh = QtWidgets.QToolButton(text="↻")
        ns_refresh.clicked.connect(self.refresh_rigs)
        ns_row.addWidget(self.ns_combo, 1)
        ns_row.addWidget(ns_refresh)
        form.addRow(_field_label("目標 namespace"), ns_row)
        left.addWidget(self.custom_box)

        # preview-solver options (原始動作 and 自訂＋HMR 求解)
        self.use_character = QtWidgets.QCheckBox("使用HMR已儲存的角色重定向設定")
        # On by default: HMR's saved joint mapping and 校正值 (joint and root offsets) are part of
        # the preview; without them a tuned preview cannot be reproduced.
        self.use_character.setChecked(True)
        self.use_character.setToolTip("勾選時讀取 HMR 為這個人物儲存的角色、關節對應和校正值，結果和 HMR 預覽相同"
                                      "（那個角色必須是這個 rig 的蒙皮 FBX）。取消勾選時只讀原始動作，"
                                      "從場景中 rig 的 build pose 建立對應，HMR 的校正值不會套用。")
        self.refine_check = QtWidgets.QCheckBox("分散型控制器用數值求解")
        self.refine_check.setChecked(bool(_option(OPTION_REFINE, 0)))
        self.refine_check.setToolTip("一個控制器把旋轉分給好幾節關節時（例如 ribbon 脊椎），逐幀求解它的旋轉，讓那些關節整體盡量貼近 "
                                     "HMR 預覽。每幀從不勾時的結果出發，只接受讓整體誤差變小的解，但個別關節仍可能變差。"
                                     "每段動作多花 1–4 分鐘；只會用在探測結果是「分散」的控制器。")
        self.refine_check.toggled.connect(lambda on: cmds.optionVar(iv=(OPTION_REFINE, int(on))))
        left.addWidget(self.refine_check)
        self.z_only_check = QtWidgets.QCheckBox("手肘只轉 Z")
        self.z_only_check.setChecked(bool(_option(OPTION_Z_ONLY, 0)))
        self.z_only_check.setToolTip("動畫師 key 手肘通常只轉 Z。勾選後，FK 手肘的 X/Y 會改成上臂沿骨頭的扭轉加上 Z 彎曲："
                                     "肩、腕的位置和手掌方向不變，但上臂、前臂的扭轉分配會和 HMR 預覽不同"
                                     "（上臂、前臂的 Micro／跟隨控制器不套用）。\n手肘控制器以別的軸彎曲的 rig（例如 Hive 是 Y），"
                                     "會從動作判斷實際的彎曲軸，改成只轉那一軸。\n手肘彎不到 30° 時，上臂扭轉會參考前後幾幀平滑，"
                                     "手肘會移動一點（最多手臂長度的 5%），避免扭轉跳動。")
        self.z_only_check.toggled.connect(lambda on: cmds.optionVar(iv=(OPTION_Z_ONLY, int(on))))
        left.addWidget(self.z_only_check)
        self.knee_check = QtWidgets.QCheckBox("膝蓋只轉 Z")
        self.knee_check.setChecked(bool(_option(OPTION_Z_ONLY_KNEES, 0)))
        self.knee_check.setToolTip("動畫師 key 膝蓋通常只轉 Z。勾選後，FK 膝蓋的 X/Y 會改成大腿沿骨頭的扭轉加上 Z 彎曲："
                                   "髖、腳踝的位置和腳掌方向不變，但大腿、小腿的扭轉分配會和 HMR 預覽不同"
                                   "（大腿、小腿的 Micro／跟隨控制器不套用）。\n膝蓋彎不到 30° 時，大腿扭轉會參考前後幾幀平滑，"
                                   "膝蓋會移動一點（最多腿長的 5%），避免扭轉跳動。\n膝蓋控制器以別的軸彎曲的 rig，"
                                   "會從動作（不明確時看 rig 本身的預彎）判斷實際的彎曲軸。")
        self.knee_check.toggled.connect(lambda on: cmds.optionVar(iv=(OPTION_Z_ONLY_KNEES, int(on))))
        left.addWidget(self.knee_check)

        # character FBX mode (uses the ADV rig row above)
        self.char_box = QtWidgets.QWidget()
        form = _connection_form(self.char_box)
        file_row = QtWidgets.QHBoxLayout()
        self.char_edit = QtWidgets.QLineEdit()
        self.char_edit.setPlaceholderText("…_retarget_fbx_skeleton.fbx")
        self.char_edit.textEdited.connect(self._char_typed)
        self.char_edit.editingFinished.connect(self._update_state)
        char_browse = QtWidgets.QToolButton(text="…")
        char_browse.setToolTip("選擇 FlowHMR 匯出的角色 FBX")
        char_browse.clicked.connect(self._browse_character)
        file_row.addWidget(self.char_edit, 1)
        file_row.addWidget(char_browse)
        form.addRow(_field_label("角色 FBX"), file_row)
        hint = QtWidgets.QLabel(CHARACTER_HINT)
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #909090;")
        form.addRow(hint)
        self._char_auto = True
        left.addWidget(self.char_box)

        # Long rig names and file paths must fit the column even after refresh.
        for combo in (self.mode_combo, self.rig_combo, self.profile_combo, self.ns_combo):
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(6)
        for field in (self.root_edit, self.char_edit):
            field.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)

        options = QtWidgets.QVBoxLayout()
        options.setContentsMargins(12, 3, 6, 2)
        options.setSpacing(2)
        options.addWidget(self.use_character)
        left.addLayout(options)
        self.overwrite_check = QtWidgets.QCheckBox("rig已有動畫時也套用")
        self.overwrite_check.setToolTip("允許烘培已有動畫的 rig，可能替換目標動畫層的關鍵幀。")
        self.overwrite_check.toggled.connect(self._update_state)

        self.sample_box = QtWidgets.QWidget()
        sample_form = QtWidgets.QVBoxLayout(self.sample_box)
        sample_form.setSpacing(2)
        sample_form.setContentsMargins(0, 0, 0, 0)
        self.bake_mode = ComboBox(self.sample_box)
        for title, mode in (("整段", "full"), ("自訂範圍", "range"), ("關鍵幀", "blocking")):
            self.bake_mode.addItem(title, mode)
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(3)
        mode_label = _section("烘培模式")
        mode_label.setBuddy(self.bake_mode)
        mode_label.setMinimumWidth(120)
        mode_row.addWidget(mode_label)
        _choices(self.bake_mode, mode_row)
        mode_row.addStretch()
        # Pin the selector above the scrollable mode-specific controls.
        self.mode_bar = _Surface()
        self.mode_bar.setObjectName("bridgeSection")
        self.mode_bar.setFixedHeight(_MODE_BAR_HEIGHT)
        mode_row.setContentsMargins(0, 1, 4, 1)
        self.mode_bar.setLayout(mode_row)
        timeline_layout.insertWidget(0, self.mode_bar)
        self.reduce_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.reduce_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.reduce_check = QtWidgets.QCheckBox("精簡關鍵幀")
        self.precision = SpinBox()
        self.precision.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        self.precision.setAccessibleName("精簡關鍵幀精度")
        self.precision.setSuffix("%")
        self.precision.setAlignment(QtCore.Qt.AlignCenter)
        self.precision.setFixedWidth(64)
        self.precision.setRange(0, 100)
        self.precision.setEnabled(False)
        self.reduce_check.toggled.connect(self.precision.setEnabled)
        def show_precision(value):
            self.reduce_row.setToolTip(
                "輸入 0～100，數值越大精度越高。自動依 FK、IK 和混合狀態調整曲線精度，"
                "檢查原 Key 與幀間取樣點。精簡後請檢查手腳接觸。")
        self.precision.valueChanged.connect(show_precision)
        self.precision.setValue(40)
        row.addWidget(self.reduce_check)
        row.addWidget(QtWidgets.QLabel("精度"))
        row.addWidget(self.precision)
        row.addStretch()
        sample_form.addWidget(self.reduce_row)
        self.ranges = RangeEditor()
        self.ranges.hide()
        sample_form.addWidget(self.ranges, 1)
        self.blocking = BlockingEditor()
        self.blocking.hide()
        sample_form.addWidget(self.blocking, 1)
        board = self.blocking.board
        self.story_split = self.blocking.story_split
        self._story_header = header
        board.sheet.hide()
        self._story_top = top
        self._story_active = False

        board.modeChanged.connect(self._story_mode_changed)
        board.sheetDetached.connect(self._resize_story_host)
        self._story_width_delta = 0
        self._size_retry = QtCore.QTimer(self)
        self._size_retry.setSingleShot(True)
        self._size_retry.timeout.connect(self._restore_bake_size)
        self.bake_mode.currentIndexChanged.connect(self._bake_mode_changed)
        layout.addWidget(self.sample_box)

        self.rate_combo = ComboBox()
        self.rate_combo.setMinimumWidth(158)
        self._full_rate_index = None
        self.rate_combo.currentIndexChanged.connect(self._update_state)
        fps_form = _connection_form()
        fps_label = _field_label("完成後幀率")
        fps_label.setBuddy(self.rate_combo)
        fps_form.addRow(fps_label, self.rate_combo)
        left.addLayout(fps_form)

        self.apply_button = _BakeButton("套用")
        self.apply_button.setObjectName("bakeAction")
        self.apply_button.setMinimumHeight(22)
        self.apply_button.clicked.connect(self.apply)
        self.restore_button = QtWidgets.QPushButton("移除最新的 FlowHMR 動畫層")
        self.restore_button.setToolTip("刪除這個 rig 最新的 FlowHMR 動畫層，回到下層的動畫和套用前的播放範圍（幀率不會改回）。")
        self.restore_button.setMinimumHeight(22)
        self.restore_button.clicked.connect(self.restore)
        self.ranges.validityChanged.connect(self._range_validity)
        self._bake_height_offset = 0
        self._size_mode = self.bake_mode.currentData()
        self.ranges.trackHeightChanged.connect(self._range_height_changed)
        self.blocking.validityChanged.connect(self._blocking_validity)
        self.warning_icon = QtWidgets.QLabel()
        self.warning_icon.setPixmap(_symbol("warning", "#ffbc00").pixmap(21, 18))
        self.warning_icon.hide()
        result_row.addWidget(self.warning_icon)
        result_row.addWidget(self.ranges.warning, 2)
        result_row.addStretch()
        result_row.addWidget(self.restore_button, 0, QtCore.Qt.AlignBottom)
        apply_column = QtWidgets.QVBoxLayout()
        apply_column.setSpacing(4)
        bake_options = QtWidgets.QHBoxLayout()
        bake_options.setSpacing(14)
        bake_options.addWidget(self.overwrite_check)
        self.range_overwrite = QtWidgets.QCheckBox("rig已有動畫時也套用")
        self.range_overwrite.setToolTip(
            "允許在已有動畫的 rig 上烘培指定範圍。烘培到目前動畫層可能替換範圍內的關鍵幀。")
        self.range_overwrite.hide()
        self.range_overwrite.toggled.connect(self._update_state)
        bake_options.addWidget(self.range_overwrite)
        self.blocking_overwrite = QtWidgets.QCheckBox("rig已有動畫時也套用")
        self.blocking_overwrite.setToolTip(self.overwrite_check.toolTip())
        self.blocking_overwrite.toggled.connect(self._update_state)
        bake_options.addWidget(self.blocking_overwrite)
        self.marked_layer = QtWidgets.QCheckBox("烘培並新增帶有FlowHMR標記的動畫層")
        self.marked_layer.setToolTip("每次烘培建立新的 FlowHMR 標記層，保留目前動畫層。")
        self.marked_layer.toggled.connect(self._update_state)
        bake_options.addWidget(self.marked_layer)
        apply_column.addLayout(bake_options)
        apply_column.addWidget(self.apply_button)
        result_row.addLayout(apply_column)
        self.restore_button.setIcon(_symbol("layers"))
        self.apply_button.setIcon(_symbol("play", "#161616"))
        self.ranges.warning.setMinimumWidth(100)
        self.ranges.warning.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.apply_button.setMinimumWidth(198)

        scroll.setWidget(lower)
        try:
            positions = json.loads(_option(OPTION_FIGURE_POSITIONS, "{}"))
        except (TypeError, ValueError):
            positions = {}
        self.bake_panel = BakeSettingsPanel(self._bake_settings, positions=positions)
        self.undo_panel.clicked.connect(lambda: self.bake_panel.step_history(-1))
        self.redo_panel.clicked.connect(lambda: self.bake_panel.step_history(1))
        self.bake_panel.historyChanged.connect(self._set_history_buttons)
        self.bake_panel.detectionReported.connect(self.log)
        self.bake_panel.positionsChanged.connect(
            lambda value: cmds.optionVar(sv=(OPTION_FIGURE_POSITIONS, json.dumps(value))))
        upper.addWidget(self.bake_panel, 58)
        self.rig_combo.currentTextChanged.connect(self._sync_bake_target)
        self._apply_mode_visibility()

    def mode(self):
        return self.mode_combo.currentData()

    def _partial_bake(self):
        return self.mode() in ("raw", "character") and self.bake_mode.currentData() in ("range", "blocking")

    def _bake_window_size(self):
        mode = self.bake_mode.currentData()
        defaults = {"full": 618, "range": 795, "blocking": 697}
        width, _ = _saved_window_size("shared", (_DEFAULT_WIDTH, 618))
        _, height = _saved_window_size(mode, (width, defaults[mode]))
        return width, height

    def _save_bake_size(self):
        if self.mode() not in ("raw", "character"):
            return
        window = self._floating_window()
        if window:
            key = "story" if self._story_active else self._size_mode
            # The mode selector already reports the incoming mode at save time.
            extra = 0 if self._story_active else self._bake_height_offset
            width = window.width() + (self._story_width_delta if self._story_active else 0)
            size = json.dumps([width, max(1, window.height() - extra)])
            cmds.optionVar(sv=(OPTION_BAKE_SIZE + key, size))
            if not self._story_active:
                _, old_height = _saved_window_size("shared", (_DEFAULT_WIDTH, 618))
                cmds.optionVar(sv=(OPTION_BAKE_SIZE + "shared", json.dumps([window.width(), old_height])))

    def _restore_bake_size(self):
        if self._story_active or not self.isVisible() or self.mode() not in ("raw", "character"):
            return
        window = self._floating_window()
        if window:
            # Release the previous timeline's minimum before shrinking the host.
            self.story_split.refresh()
            self.story_split.updateGeometry()
            self.layout().invalidate()
            self.layout().activate()
            if window.layout():
                window.layout().activate()
            width, height = self._bake_window_size()

            self._resize_bake_area(window, width, height)

    def _resize_bake_area(self, window, width, base):
        target = base
        if self.bake_mode.currentData() == "range":
            target += max(0, self.ranges.tracks.maximumHeight() - self.ranges.timeline.ROW)
        self._resize_floating_window(window, width, target)
        self._bake_height_offset = window.height() - base

    def _bake_mode_changed(self, *_):
        # Capture the outgoing size before the new controls change the layout minimum.
        self._size_retry.stop()
        if self.isVisible():
            self._save_bake_size()
        self._size_mode = self.bake_mode.currentData()
        self._update_state()
        self._restore_bake_size()
        # Qt posts nested layout changes after the combo box signal returns.
        self._size_retry.start(0)

    def _floating_window(self):
        window = self.window()
        if window.objectName() == "MayaWindow" or window.isMaximized() or window.isFullScreen() or window.isMinimized():
            return None
        # Workspace controls can have intermediate Qt parents in a floating dock.
        control = self.NAME + "WorkspaceControl"
        if cmds.workspaceControl(control, exists=True):
            return window if cmds.workspaceControl(control, q=True, floating=True) else None
        return window if self.isWindow() else None

    def _resize_floating_window(self, window, width, height):
        screen = window.screen() if hasattr(window, "screen") else QtGui.QGuiApplication.screenAt(window.frameGeometry().center())
        if screen:
            area = screen.availableGeometry()
            frame_margin = window.frameGeometry().width() - window.width()
            width = min(width, area.width() - frame_margin)
            frame_margin = window.frameGeometry().height() - window.height()
            height = min(height, area.height() - frame_margin)
        window.resize(width, height)
        if screen and window.frameGeometry().right() > area.right():
            window.move(max(area.left(), area.right() - window.frameGeometry().width() + 1), window.y())
        if screen and window.frameGeometry().bottom() > area.bottom():
            window.move(window.x(), max(area.top(), area.bottom() - window.frameGeometry().height() + 1))

    def _apply_mode_visibility(self):
        mode = self.mode()
        self.adv_box.setVisible(mode not in CUSTOM_MODES)
        self.use_character.setVisible(mode in PREVIEW_MODES)
        self.refine_check.setVisible(mode == "custom_hmr")
        self.z_only_check.setVisible(mode == "custom_hmr")
        self.knee_check.setVisible(mode == "custom_hmr")
        self.bake_panel.setVisible(mode in ("raw", "character"))
        self.history_tools.setVisible(mode in ("raw", "character"))
        self.mode_bar.setVisible(mode in ("raw", "character") and self.blocking.board.sheet.isHidden())
        self.sample_box.setVisible(mode in ("raw", "character"))
        # The closed box shows the chosen entry in its own colour too (white, or grey for a legacy mode).
        palette = self.mode_combo.palette()
        color = QtGui.QColor(LEGACY_COLOR if mode in LEGACY_MODES else CURRENT_COLOR)
        for role in (QtGui.QPalette.ButtonText, QtGui.QPalette.Text, QtGui.QPalette.WindowText):
            palette.setColor(role, color)
        self.mode_combo.setPalette(palette)
        self.custom_box.setVisible(mode in CUSTOM_MODES)
        self.char_box.setVisible(mode == "character")
        self._update_apply_text()

    def _update_apply_text(self):
        mode = self.mode()
        red_style = mode in ("raw", "character")
        if self.apply_button.use_red_style != red_style:
            self.apply_button.use_red_style = red_style
            # Keep the default yellow button fill out of the rounded corners.
            self.apply_button.setStyleSheet("background: transparent;" if red_style else "")
        if self.apply_button.use_red_style:
            self.apply_button.setText("烘培至目前動畫層")
            return
        self.apply_button.setText({"custom": "套用到自訂 rig", "custom_hmr": "用 HMR 預覽求解套用到自訂 rig"
                                   }.get(mode, "套用到 ADV rig"))

    def _mode_changed(self, *_):
        cmds.optionVar(sv=(OPTION_MODE, self.mode()))
        self._apply_mode_visibility()
        self._suggest_character()
        self.refresh_rigs()

    def _sync_bake_target(self):
        main = self.rig_combo.currentText()
        plugs = character.global_plugs(":" + main[:-len("Main")]) if main else None
        self.bake_panel.set_target(main, plugs)

    def _set_history_buttons(self, undo, redo):
        self.undo_panel.setEnabled(undo)
        self.redo_panel.setEnabled(redo)

    def _save_bake_settings(self):
        try:
            self._bake_settings = self.bake_panel.settings()
        except ValueError as error:
            QtWidgets.QMessageBox.warning(self, "ADV 烘焙設定", str(error))
            return False
        cmds.optionVar(sv=(OPTION_BAKE_SETTINGS, json.dumps(self._bake_settings)))
        return True

    # ------------------------------------------------------------------ character FBX
    def _char_typed(self, *_):
        self._char_auto = not self.char_edit.text().strip()

    def _browse_character(self):
        start = self.char_edit.text().strip() or _option(OPTION_CHAR_DIR, str(Path.home() / "Downloads"))
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "選擇 FlowHMR 匯出的角色 FBX", start, "FBX (*.fbx)")
        if path:
            self.char_edit.setText(path)
            self._char_auto = False
            cmds.optionVar(sv=(OPTION_CHAR_DIR, str(Path(path).parent)))
            self._update_state()

    def _character_candidates(self, job):
        """Newest first: the job's character exports in the folder last used (Downloads by default).
        FlowHMR names them <video>_retarget_fbx_skeleton.fbx; a browser adds " (1)" to repeats."""
        stem = Path(job.get("filename") or "").stem
        folders = [Path(_option(OPTION_CHAR_DIR, "")), Path.home() / "Downloads"]
        found = []
        for folder in dict.fromkeys(f for f in folders if str(f) not in ("", ".")):
            if stem and folder.is_dir():  # no glob: video names may hold [ ] or *
                found += [p for p in folder.iterdir() if p.name.startswith(stem) and "retarget_fbx" in p.name
                          and p.suffix.lower() == ".fbx" and p.is_file()]
        return sorted(set(found), key=lambda p: p.stat().st_mtime, reverse=True)

    def _suggest_character(self):
        if not hasattr(self, "char_edit") or self.mode() != "character" or not self._char_auto:
            return
        job = self.selected_job()
        candidates = self._character_candidates(job) if job else []
        self.char_edit.setText(str(candidates[0]) if candidates else "")

    def character_path(self):
        text = self.char_edit.text().strip().strip('"')
        return Path(text) if text else None

    # ------------------------------------------------------------------ FlowHMR
    def _check_root(self):
        text = self.root_edit.text().strip()
        required = ("runtime/python.exe", "tools/web/server.py")
        try:
            missing = [name for name in required if not text or not (Path(text) / name).is_file()]
        except (OSError, ValueError):
            missing = required
        invalid = bool(missing)
        if self.root_edit.property("invalidRoot") != invalid:
            self.root_edit.setProperty("invalidRoot", invalid)
            self.root_edit.setStyleSheet("QLineEdit {border:1px solid #ff4242;}" if invalid else "")
            self.root_label.setStyleSheet("color:#ffab40;" if invalid else "")
            self.root_label.setText("資料夾路徑錯誤" if invalid else "FlowHMR 資料夾")
        hint = ("請選擇 FlowHMR 安裝資料夾。缺少 " + "、".join(missing)) if invalid else ""
        self.root_edit.setToolTip(hint)
        self.root_label.setToolTip(hint)
        if self.connected:
            detail = "資料夾路徑錯誤" if invalid else self.client.base_url
            self.status.set_connection(f"FlowHMR已連線（{detail}）", invalid_root=invalid)
        return hint

    def _root_changed(self):
        self._check_root()
        root = self.root_edit.text().strip()
        if root and root != str(self.client.root):
            cmds.optionVar(sv=(OPTION_ROOT, root))
            self._new_client()

    def _browse_adv(self):
        current = adv.find_adv_mel()
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "選擇 AdvancedSkeleton.mel",
                                                        str(current.parent) if current else "",
                                                        "AdvancedSkeleton (AdvancedSkeleton.mel)")
        if not path:
            return
        try:
            version = adv.set_adv_mel(path)
            self.log(f"已指定 AdvancedSkeleton {version}：{path}。如果 Maya 已經載入了別的版本，重開 Maya 後才會改用這個。")
        except adv.ApplyError as error:
            QtWidgets.QMessageBox.warning(self, "FlowHMR Bridge", str(error))
        self._update_state()

    def _port_changed(self):
        port = self.port_spin.value() or None
        if port != self.client.fixed_port:
            cmds.optionVar(iv=(OPTION_PORT, port or 0))
            self._new_client()

    def _new_client(self):
        self.client = client_mod.FlowHMRClient(root=self.root_edit.text().strip() or None,
                                               port=self.port_spin.value() or None)
        self.connected = False
        self._signature = None
        self._report_poll = True
        self.poll(force=True)

    def _browse_root(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "選擇 FlowHMR 資料夾", self.root_edit.text())
        if folder:
            self.root_edit.setText(folder)
            self._root_changed()

    def _refresh_requested(self):
        self._report_poll = True
        self.refresh_rigs()
        self.poll(force=True)

    def poll(self, force=False):
        if self._polling or (not force and not self.isVisible()):
            return
        self._polling = True
        client = self.client
        search = not self.connected  # FlowHMR may have restarted, or run as the web version, on another port

        def work():
            try:
                located = search and client.locate()
                if not located and (search or force):
                    try:
                        client.info()
                    except client_mod.FlowHMRError:
                        client.motion_fps = None
                self.signals.jobs.emit((True, client.jobs(), client))
            except client_mod.FlowHMRError as error:
                self.signals.jobs.emit((False, str(error), client))
            except Exception as error:  # never let a worker thread raise into Maya
                self.signals.jobs.emit((False, repr(error), client))

        threading.Thread(target=work, daemon=True).start()

    def _on_jobs(self, payload):
        self._polling = False
        ok, data, client = payload
        if client is not self.client:
            if self._report_poll:
                self.poll(force=True)
            return
        report = self._report_poll
        self._report_poll = False
        was = self.connected
        self.connected = ok
        root_hint = self._check_root()
        if not ok:
            self.status.set_connection()
            hint = ("請確認 FlowHMR 在這個埠號執行，或把「埠號」改回「自動」。" if client.fixed_port else
                    "請先啟動 FlowHMR（桌面版或網頁版）。網頁版用了其他埠號時，請在上方「埠號」輸入。")
            self.status.setToolTip(f"{client.base_url}\n{data}\n{hint}")
            if was:
                self.log("與 FlowHMR 的連線中斷。")
            if report:
                self.log(f"無法連線至 FlowHMR：{data}")
            self._set_jobs([])
            return
        connection = f"FlowHMR已連線（{client.base_url}）"
        self.status.setToolTip(f"{client.base_url}\n{root_hint}" if root_hint else
                               f"FlowHMR {client.version()} · {client.base_url}")
        if not was:
            self.log(connection + "。")
        self._set_jobs(data)

    def _set_jobs(self, jobs):
        signature = tuple((j["id"], j["filename"], j["status"], j["progress"], self._job_rate(j),
                           j.get("frames"), j["created"], j["scene"], j["usable"]) for j in jobs)
        if signature == self._signature:
            return
        self._signature = signature
        selected = self.selected_job()
        selected_id = selected["id"] if selected else None
        self._jobs = jobs
        self.jobs_list.blockSignals(True)
        self.jobs_list.clear()
        for job in jobs:
            status = STATUS.get(job["status"], job["status"])
            if job["status"] in ("running", "queued") and job["progress"] is not None:
                status += f" {job['progress']}%"
            if job["scene"]:
                status += " · 多人場景（暫不支援）"
            when = time.strftime("%m-%d %H:%M", time.localtime(job["created"])) if job["created"] else ""
            frames = f" · {job['frames']} 幀" if job["frames"] else ""
            rate = self._job_rate(job)
            fps = f" · {rate:g} fps" if rate else ""
            timestamp = f" · {when}" if when else ""
            item = QtWidgets.QListWidgetItem(f"{job['filename']}\n{status}{frames}{fps}{timestamp}")
            item.setData(QtCore.Qt.UserRole, job["id"])
            item.setToolTip(item.text())
            if not job["usable"]:
                item.setFlags(item.flags() & ~QtCore.Qt.ItemIsSelectable)
                item.setForeground(QtGui.QBrush(QtGui.QColor(130, 130, 130)))
            if job["id"] in self._thumbs:
                item.setIcon(self._thumbs[job["id"]])
            elif job["status"] == "done" and job["id"] not in self._asked:
                self._fetch_thumbnail(job["id"])
            self.jobs_list.addItem(item)
            if job["id"] == selected_id and job["usable"]:
                item.setSelected(True)
        self.jobs_list.blockSignals(False)
        self._update_state()

    def _fetch_thumbnail(self, job_id):
        self._asked.add(job_id)
        client = self.client
        threading.Thread(target=lambda: self.signals.thumbnail.emit(job_id, client.thumbnail(job_id)),
                         daemon=True).start()

    def _on_thumbnail(self, job_id, data):
        if not data:
            return
        image = QtGui.QPixmap()
        if not image.loadFromData(QtCore.QByteArray(data)):
            return
        icon = QtGui.QIcon(image.scaled(180, 180, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation))
        self._thumbs[job_id] = icon
        for row in range(self.jobs_list.count()):
            item = self.jobs_list.item(row)
            if item.data(QtCore.Qt.UserRole) == job_id:
                item.setIcon(icon)

    def selected_job(self):
        items = self.jobs_list.selectedItems()
        if not items:
            return None
        job_id = items[0].data(QtCore.Qt.UserRole)
        return next((job for job in self._jobs if job["id"] == job_id), None)

    # ------------------------------------------------------------------ scene
    def refresh_rigs(self, *_):
        current = self.rig_combo.currentText()
        self.rig_combo.blockSignals(True)
        self.rig_combo.clear()
        rigs = adv.find_rigs()
        self.rig_combo.addItems(rigs)
        if current in rigs:
            self.rig_combo.setCurrentText(current)
        self.rig_combo.blockSignals(False)
        self._sync_bake_target()
        self.refresh_profiles()

        unit = self.rate_combo.currentData() if self.rate_combo.count() else None
        self.rate_combo.blockSignals(True)
        self.rate_combo.clear()
        self.rate_combo.addItem(f"跟隨場景（{timing_mod.scene_fps():g} fps）", None)
        for name, _fps, label in timing_mod.UNITS:
            self.rate_combo.addItem(label, name)
        self.rate_combo.setCurrentIndex(max(0, self.rate_combo.findData(unit)))
        self.rate_combo.blockSignals(False)
        self._update_state()

    def refresh_profiles(self, select=None):
        current = select or self.profile_combo.currentData() or _option(OPTION_PROFILE, "")
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for name, path, _builtin in generic.list_profiles():
            self.profile_combo.addItem(name, str(path))
        self.profile_combo.setCurrentIndex(max(0, self.profile_combo.findData(str(current)) if current else 0))
        self.profile_combo.blockSignals(False)
        self._refresh_namespaces()

    def _profile_changed(self, *_):
        if self.profile_combo.currentData():
            cmds.optionVar(sv=(OPTION_PROFILE, self.profile_combo.currentData()))
        self._refresh_namespaces()
        self._update_state()

    def _refresh_namespaces(self):
        current = self.ns_combo.currentData()
        self.ns_combo.blockSignals(True)
        self.ns_combo.clear()
        path = self.profile_combo.currentData()
        spaces = []
        if path:
            try:
                spaces = generic.namespaces_with(generic.load_profile(path))
            except (OSError, ValueError, KeyError):
                spaces = []
        for ns in spaces:
            self.ns_combo.addItem(ns or "（無 namespace）", ns)
        index = self.ns_combo.findData(current) if current is not None else -1
        self.ns_combo.setCurrentIndex(index if index >= 0 else 0)
        self.ns_combo.blockSignals(False)

    def open_editor(self, path):
        from . import mapping_ui

        namespace = self.ns_combo.currentData() if self.ns_combo.count() else None
        def on_saved(saved):
            self.refresh_profiles(select=saved)
            self._update_state()

        mapping_ui.show_editor(path=path, namespace=namespace, on_saved=on_saved)

    def enterEvent(self, event):
        super().enterEvent(event)
        # Keys may have been added or removed without changing the layer selection.
        if not self._busy and self.mode() in ("raw", "character") and not self._use_marked_layer():
            self._update_state()

    def _sync_clock(self):
        if self._busy:
            return
        if self.mode() in ("raw", "character") and not self._use_marked_layer():
            selection = selected_layer.selected_names()
            if selection != getattr(self, "_checked_layers", None):
                self._checked_layers = selection
                self._update_state()
        editor = self.ranges if self.ranges.isVisible() else self.blocking
        if not editor.isVisible():
            return
        timeline = editor.timeline
        scene = timing_mod.scene_fps()
        if scene != timeline.rates[1] or timing_mod.playback_bounds() != timeline.bounds:
            self.rate_combo.setItemText(0, f"跟隨場景（{scene:g} fps）")
            editor.refresh()
        timeline.set_frame(cmds.currentTime(q=True))

    def _blocking_validity(self, valid):
        if self._partial_bake() and self.bake_mode.currentData() == "blocking":
            self.apply_button.setEnabled(self._can_apply and valid and not self._busy)

    def _range_validity(self, valid):
        if self._partial_bake() and self.bake_mode.currentData() == "range":
            self.warning_icon.setVisible(not valid)
            self.apply_button.setEnabled(self._can_apply and valid and not self._busy)

    def _source_rate(self):
        # Local character FBX is evaluated on the importer's 30 Hz sampling grid.
        if self.mode() == "character":
            return 30.0
        return self._job_rate(self.selected_job() or {})

    def _job_rate(self, job):
        return self.client.verified_rates.get(job.get("id")) or job.get("fps") or self.client.motion_fps

    def _use_marked_layer(self):
        return self.mode() in ("raw", "character") and self.marked_layer.isChecked()

    def _allow_existing_animation(self):
        if self._use_marked_layer():
            return True
        if not self._partial_bake():
            return self.overwrite_check.isChecked()
        if self.bake_mode.currentData() == "blocking":
            return self.blocking_overwrite.isChecked()
        return self.range_overwrite.isChecked()

    def _update_state(self, *_):
        self.source_cue.setVisible(self.selected_job() is None and
                                   any(job["usable"] for job in self._jobs))
        notes, blocked, namespace = [], self._busy, None
        sampling = self._partial_bake()
        overwrite = self._allow_existing_animation()
        self._suggest_character()  # picks up a newer export (重新整理 / selecting the job again)
        if self.mode() in CUSTOM_MODES:
            path, namespace = self.profile_combo.currentData(), self.ns_combo.currentData()
            if not path:
                notes.append("還沒有對應設定。按「新增…」建立一個。")
                blocked = True
            elif namespace is None:
                notes.append("場景中找不到這個對應設定的 Root 控制器。請檢查 rig 是否已載入，或在對應面板確認設定。")
                blocked = True
            else:
                try:
                    info = generic.inspect(generic.load_profile(path), namespace,
                                           overwrite=overwrite)
                    notes += info["issues"] + info["notes"]
                    blocked = blocked or bool(info["issues"])
                except (OSError, ValueError, KeyError) as error:
                    notes.append(f"對應設定讀取失敗：{error}")
                    blocked = True
        else:
            main = self.rig_combo.currentText()
            if not main:
                notes.append("場景中找不到 AdvancedSkeleton rig。其他 rig 請改用「自訂對應」。")
                blocked = True
            else:
                target_layer = None
                if self.mode() in ("raw", "character") and not self._use_marked_layer():
                    self._checked_layers = selected_layer.selected_names()
                    if len(self._checked_layers) == 1:
                        target_layer = self._checked_layers[0]
                    else:
                        notes.append("請在 Maya 的動畫層編輯器選取一個要寫入的動畫層。")
                        blocked = True
                rig = adv.inspect_rig(main, overwrite=overwrite, target_layer=target_layer)
                notes += rig["issues"] + rig["notes"]
                blocked = blocked or bool(rig["issues"])
                namespace = rig["namespace"] if cmds.objExists(main) else None
                # Only the MoCapLibrary mode runs ADV's own scripts; the others read the rig's
                # build pose record themselves (adv.apply_build_pose).
                if self.mode() == "adv" and adv.find_adv_mel() is None:
                    notes.append("找不到 AdvancedSkeleton.mel，ADV 動捕庫模式無法使用。請先在 Maya 開一次 AdvancedSkeleton，"
                                 "或按「ADV…」指定位置；其他模式不需要。")
                    blocked = True
            if self.mode() == "character":
                path, job = self.character_path(), self.selected_job()
                if path is None:
                    notes.append("還沒有角色 FBX：" + ("下載資料夾裡找不到這個任務的「目前角色 FBX」。" if job else "請選任務或按「…」選檔案。"))
                    blocked = True
                elif not path.is_file() or path.suffix.lower() != ".fbx":
                    notes.append(f"找不到角色 FBX：{path}")
                    blocked = True
                elif job and Path(job.get("filename") or "").stem not in path.stem:
                    notes.append("這個角色 FBX 的檔名不是選取的任務匯出的，請確認是同一段動作。")
        undo = self._undo_target(namespace)
        if layers.detached_nodes():
            action = "請切到「整段」並按「接回上次拆下的動畫」。" if sampling else "請按「接回上次拆下的動畫」。"
            notes.append("場景中有上次套用失敗時拆下、還沒接回的動畫（FlowHMR_detached_…）。" + action)
        self.restore_button.setText(undo[0] if undo else "移除最新的 FlowHMR 動畫層")
        self.restore_button.setVisible(not sampling or self.bake_mode.currentData() == "range")
        self.restore_button.setEnabled(bool(undo) and not self._busy and not sampling)
        self.restore_button.setToolTip("請切換到整段模式後再還原。" if sampling else
                                       "移除最新的 FlowHMR 動畫層，保留原本的動畫。")
        self.overwrite_check.setVisible(not sampling)
        self.reduce_row.setVisible(not sampling)
        blocking = sampling and self.bake_mode.currentData() == "blocking"
        self.blocking_overwrite.setVisible(blocking)
        can_edit_overwrite = not self._busy and not self._use_marked_layer()
        self.blocking_overwrite.setEnabled(blocking and can_edit_overwrite)
        self.marked_layer.setVisible(self.mode() in ("raw", "character"))
        self.marked_layer.setEnabled(not self._busy)
        self.blocking.setVisible(blocking)
        self.blocking.board.bind(self.client.root, self.selected_job() if blocking and self.mode()=="raw" else None,
                                 self._source_rate() or 30.0)
        if blocking:
            self.blocking.raw_mode = self.mode() == "raw"
            self.blocking.source_fps = self._source_rate() or 30.0
            frames = (self.selected_job() or {}).get("frames") if self.mode() == "raw" else None
            self.blocking.source_count = frames if type(frames) is int and frames > 0 else None
            self.blocking.refresh()
        if not self._busy:
            self._update_apply_text()
        ranged = sampling and self.bake_mode.currentData() == "range"
        self.ranges.setVisible(ranged)
        self.range_overwrite.setVisible(ranged)
        self.range_overwrite.setEnabled(ranged and can_edit_overwrite)
        self.content_layout.setAlignment(QtCore.Qt.Alignment() if ranged or blocking else QtCore.Qt.AlignTop)
        self.warning_icon.setVisible(ranged and not self.ranges.valid)
        self.ranges.warning.setVisible(ranged and not self.ranges.valid)
        if ranged:
            rate = self._source_rate()
            self.ranges.source_fps = rate or 30.0
            frames = (self.selected_job() or {}).get("frames") if self.mode() == "raw" else None
            self.ranges.source_count = frames if type(frames) is int and frames > 0 else None
            if self.mode() == "character":
                notes.append("角色 FBX 以匯入後的 30 fps 取樣幀號顯示。")
            elif rate is None:
                notes.append("未取得動捕幀率，暫以 30 fps 預覽。")
            if not self.ranges.initialized:
                self.ranges.add_card()
            self.ranges.refresh()
        self.mode_bar.setEnabled(not self._busy and self.blocking.board.sheet.isHidden())
        self.blocking.board.sheet.setEnabled(not self._busy)
        self.blocking.board.right.setEnabled(not self._busy)
        self.sample_box.setEnabled(not self._busy)
        self.overwrite_check.setEnabled(can_edit_overwrite and not sampling)
        if sampling and self._full_rate_index is None:
            self._full_rate_index = max(0, self.rate_combo.currentIndex())
            with QtCore.QSignalBlocker(self.rate_combo):
                self.rate_combo.setItemText(0, f"跟隨場景（{timing_mod.scene_fps():g} fps）")
                self.rate_combo.setCurrentIndex(0)
        elif not sampling and self._full_rate_index is not None:
            with QtCore.QSignalBlocker(self.rate_combo):
                self.rate_combo.setCurrentIndex(self._full_rate_index)
            self._full_rate_index = None
        self.rate_combo.setEnabled(not sampling and not self._busy)
        unit = self.rate_combo.currentData()
        fps = timing_mod.unit_fps(unit) if unit else timing_mod.scene_fps()
        if not sampling and not timing_mod.keeps_whole_frames(fps):
            notes.append(f"{fps:g} fps 不是 30 的倍數：key 會保留秒數，但多數會落在小數幀。")
        character_mode = self.mode() == "character"
        if self.selected_job() is None and not character_mode:
            blocked = True
        apply_hint = "寫入 Maya 動畫層編輯器選取的圖層。整段烘焙會替換對應通道在範圍內的 Key。"
        if self._use_marked_layer():
            apply_hint = self.marked_layer.toolTip()
        elif sampling:
            apply_hint = "寫入 Maya 目前選取的單一可編輯動畫層。"
        self.apply_button.setToolTip("\n".join([*notes, apply_hint]))
        self.bake_panel.setEnabled(not self._busy)
        self.history_tools.setEnabled(not self._busy)
        # The character FBX is a local file: no FlowHMR connection needed.
        self._can_apply = not blocked and (self.connected or character_mode)
        self.apply_button.setEnabled(self._can_apply and (not ranged or self.ranges.valid)
                                     and (not blocking or self.blocking.valid))
        self._sync_sampling_height()

    def _resize_story_host(self, detached):
        columns = self.blocking.columns
        window = self._floating_window()
        if detached:
            right_width = self.blocking.board._sheet_sizes[1]
            delta = columns.width() - right_width
            if window:
                old = window.width()
                window.resize(old - delta, window.height())
                self._story_width_delta = old - window.width()
                window.move(window.pos() + QtCore.QPoint(self._story_width_delta, 0))
            # Reserve only the space Maya prevents us from removing (e.g. docked).
            gap = max(0, delta - self._story_width_delta)
            self.blocking.layout().setContentsMargins(gap, 0, 0, 0)
        else:
            self.blocking.layout().setContentsMargins(0, 0, 0, 0)
            if window and self._story_width_delta:
                window.move(window.pos() - QtCore.QPoint(self._story_width_delta, 0))
                self._resize_floating_window(window, window.width() + self._story_width_delta, window.height())
            self._story_width_delta = 0

    def _story_mode_changed(self, active):
        if active == self._story_active:
            return
        self._size_retry.stop()
        window = self._floating_window()
        if window:
            self._save_bake_size()
        if active:
            self.blocking.editing_layout.addWidget(self._result_strip, 2, 1, 1, 3)
        else:
            self.layout().addWidget(self._result_strip)
        self._result_strip.show()
        self._story_active = active
        # Keep the outer 4 px gutter and reclaim the inner 3 px for the shot list.
        self._workspace_layout.setContentsMargins(0 if active else 3, 1, 3, 1)
        # Release the previous layout's height before showing the upper controls.
        self.main_scroll.widget().setMinimumHeight(0)
        self._story_header.setHidden(active)
        self._story_top.setHidden(active)
        self.mode_bar.setVisible(not active and self.mode() in ("raw", "character"))
        self.mode_bar.setEnabled(not active and not self._busy)
        self.story_split.refresh()
        self.story_split.updateGeometry()
        self.blocking.columns.refresh()
        self.blocking.layout().activate()
        self._sync_sampling_height()
        if active:
            if window:
                width, height = _saved_window_size("story", _STORY_WINDOW_SIZE)
                # Include the floating host and layout margins around the scroll area.
                self.layout().activate()
                self._workspace_layout.activate()
                chrome = window.width() - self.main_scroll.maximumViewportSize().width()
                minimum = self.blocking.minimumSizeHint().width() + chrome
                self._resize_floating_window(window, max(width, minimum), height)
            QtCore.QTimer.singleShot(0, self.story_split.restore_height)
        else:
            self._restore_bake_size()
            self._size_retry.start(0)
        if not active and not self.selected_job():
            self.blocking.board.setEnabled(False)

    def _range_height_changed(self):
        self._sync_sampling_height()
        if (self._story_active or not self.ranges.isVisible()
                or self.bake_mode.currentData() != "range"):
            return
        window = self._floating_window()
        if window:
            # A queued mode restore must not undo a range edit.
            self._size_retry.stop()
            self._resize_bake_area(window, window.width(), window.height() - self._bake_height_offset)

    def _sync_sampling_height(self):
        if self._partial_bake():
            self.ranges.layout().activate()
            self.sample_box.layout().activate()
            lower = self.main_scroll.widget()
            lower.layout().activate()
            height = max(lower.minimumSizeHint().height(),
                         lower.heightForWidth(self.main_scroll.contentsRect().width()))
            lower.setMinimumHeight(height)
        else:
            self.main_scroll.widget().setMinimumHeight(0)

    # ------------------------------------------------------------------ apply
    def _confirm(self, text):
        answer = QtWidgets.QMessageBox.question(self, "FlowHMR Bridge", text,
                                                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                                                QtWidgets.QMessageBox.No)
        return answer == QtWidgets.QMessageBox.Yes

    def apply(self):
        job = self.selected_job()
        if self._busy or (not job and self.mode() != "character"):
            return
        sampling = self._partial_bake()
        sample = {}
        try:
            if sampling and self.bake_mode.currentData() == "range":
                rows = self.ranges.rows()
                sample = dict(bake_mode="range", range_rows=rows, source_fps=self.ranges.source_fps,
                              automatic_ranges=self.ranges.arrangement.currentIndex() == 1)
            layer_id = None if self._use_marked_layer() else selected_layer.selected_id()
        except adv.ApplyError as error:
            QtWidgets.QMessageBox.warning(self, "FlowHMR Bridge", str(error))
            return
        if self.mode() in ("raw", "character"):
            if not self._save_bake_settings():
                return
        unit = None if sampling else self.rate_combo.currentData()
        guard_policy = "both"
        overwrite = self._allow_existing_animation()
        if sampling and self.bake_mode.currentData() == "blocking":
            tangent = self.blocking.tangent.currentData()
            try:
                # Validate all destinations before splitting the list into two sources.
                bounds = timing_mod.playback_bounds()
                character.blocking_plan(self.blocking.points(), tangent, bounds)
                video, photos = story_photos.bake_inputs(self.blocking.cards, self.mode() == "raw")
                points = character.blocking_plan(video, tangent, bounds)
            except adv.ApplyError as error:
                QtWidgets.QMessageBox.warning(self, "FlowHMR Bridge", str(error))
                return
            sample = dict(bake_mode="blocking", blocking_points=points, blocking_tangent=tangent)
            if photos:
                sample["photo_cards"] = photos
            guard_policy = self.blocking.method.currentData()
        precision = (self.precision.value() if self.mode() in ("character", "raw")
                     and not sampling and self.reduce_check.isChecked() else None)
        if sample.get("bake_mode") == "range":
            # Snapshot in plan order before async loading or destination sorting.
            precision = tuple(card.precision.value() if card.reduce_check.isChecked() else None
                              for card in self.ranges.cards)
        if self.mode() == "character":
            path = self.character_path()
            if not path or not path.is_file():
                return
            target = {"mode": "character", "main": self.rig_combo.currentText(), "precision": precision,
                      "bake_settings": self._bake_settings, "sample": sample, "guard_policy": guard_policy,
                      "layer_id": layer_id, "overwrite": overwrite,
                      "label": Path(job["filename"]).stem if job and job.get("filename") else None}
            self._busy = True
            self._update_state()
            self._on_fbx((True, path, (job, target, unit)))
            return
        if self.mode() == "custom":
            target = {"mode": "custom", "profile": self.profile_combo.currentData(), "namespace": self.ns_combo.currentData()}
            folder = adv.staging_root() / f"{job['id']}_flowhmr_t"
            download = dict(profile="flowhmr", mesh=0, first_pose="t")
        elif self.mode() == "custom_hmr":
            target = {"mode": "custom_hmr", "profile": self.profile_combo.currentData(),
                      "namespace": self.ns_combo.currentData(), "use_character": self.use_character.isChecked(),
                      "refine": self.refine_check.isChecked(), "z_only": self.z_only_check.isChecked(),
                      "z_only_knees": self.knee_check.isChecked()}
        elif self.mode() == "raw":
            target = {"mode": "raw", "main": self.rig_combo.currentText(), "use_character": self.use_character.isChecked(),
                      "bake_settings": self._bake_settings, "sample": sample, "guard_policy": guard_policy}
        else:
            target = {"mode": "adv", "main": self.rig_combo.currentText()}
            folder = adv.staging_root() / job["id"]
            download = {}
        target["layer_id"] = layer_id
        target["precision"] = precision
        target["overwrite"] = overwrite
        target["label"] = Path(job.get("filename") or job["id"]).stem
        self._busy = True
        self._update_state()
        raw = target["mode"] in PREVIEW_MODES
        source_name = "原始動作與預覽設定" if raw else "FBX"
        self.apply_button.setText(f"讀取{source_name}…")
        client = self.client
        context = (job, target, unit)
        self.log(f"讀取 {job['filename']} 的{source_name}…")

        def work():
            try:
                if raw:
                    data = client.preview_source(job["id"], use_character=target["use_character"])
                else:
                    data = client.download_fbx(job["id"], folder, **download)
                self.signals.fbx.emit((True, data, context))
            except Exception as error:
                self.signals.fbx.emit((False, str(error), context))

        threading.Thread(target=work, daemon=True).start()

    def _target_namespace(self):
        if self.mode() in CUSTOM_MODES:
            return self.ns_combo.currentData()
        main = self.rig_combo.currentText()
        return adv.inspect_rig(main, overwrite=True)["namespace"] if main and cmds.objExists(main) else None

    def _undo_target(self, namespace):
        """(button text, kind, node) for what the restore button would undo, or None."""
        detached = layers.detached_nodes()
        if detached:
            return ("接回上次拆下的動畫", "detached", detached[-1])
        if namespace is None:
            return None
        found = layers.flowhmr_layers(namespace)
        if found:
            return ("移除最新的 FlowHMR 動畫層", "layer", found[-1])
        if self.mode() == "adv":
            nodes = adv.backups(namespace)
            if nodes:
                return ("還原舊版的覆蓋備份", "backup", nodes[-1])
        return None

    def restore(self):
        if self._busy:
            return
        undo = self._undo_target(self._target_namespace())
        if not undo:
            return
        _, kind, node = undo
        if kind == "layer":
            label = layers.layer_info(node).get("label", "")
            text = (f"要刪除動畫層 {node}" + (f"（{label}）" if label else "") + " 嗎？\n\n"
                    "rig 會回到下層的動畫，播放範圍回到套用前；幀率不會改回。")
        elif kind == "detached":
            text = f"要把 {node} 記錄的動畫接回控制器嗎？"
        else:
            text = f"要刪除目前的動畫，並還原舊版備份 {node} 嗎？還原後這個備份節點會被刪除。"
        if not self._confirm(text):
            return
        try:
            if kind == "layer":
                result = layers.remove_layer(node)
                self.log(f"已刪除動畫層 {node}（{result['curves']} 條曲線）。")
            elif kind == "detached":
                self.log(f"已接回 {layers.reattach(node)} 個通道的動畫。")
            else:
                result = adv.restore_backup(node)
                self.log(f"已還原 {node}：{result['restored_curves']} 條曲線"
                         + (f"，{result['missing']} 條找不到" if result["missing"] else "") + "。")
        except Exception as error:
            self.log(f"還原失敗：{error}")
            QtWidgets.QMessageBox.warning(self, "FlowHMR Bridge", str(error))
        finally:
            self.refresh_rigs()

    def _on_fbx(self, payload):
        ok, data, (job, target, unit) = payload
        try:
            if not ok:
                raise adv.ApplyError(f"無法從 FlowHMR 取得動作：{data}")
            sample = target.get("sample", {})
            if target["mode"] == "raw" and sample.get("bake_mode") == "range":
                actual = client_mod.motion_rate(data["meta"])
                if actual and actual != sample["source_fps"]:
                    self.client.verified_rates[job["id"]] = actual
                    sample["source_fps"] = actual
                    self.log(f"已依動捕資料更新來源幀率至 {actual:g} fps。")
                    self._update_state()
            self.apply_button.setText("套用中…")
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            QtWidgets.QApplication.processEvents()
            try:
                target_layer = None
                if target["layer_id"] is None:
                    self.log("建立新的 FlowHMR 標記動畫層")
                else:
                    target_layer = selected_layer.destination(target["layer_id"])
                    self.log(f"目標動畫層 {target_layer}")
                timeline = timing_mod.Timing()
                overwrite = target["overwrite"]
                if target["mode"] == "custom":
                    result = generic.apply(target["namespace"], target["profile"], data, target_unit=unit,
                                           log=self.log, overwrite=overwrite, staging=True, label=target["label"])
                elif target["mode"] == "custom_hmr":
                    result = custom_preview.apply(target["namespace"], target["profile"], data, target_unit=unit,
                                                  log=self.log, overwrite=overwrite, staging=True, label=target["label"],
                                                  refine=target["refine"], z_only=target["z_only"],
                                                  z_only_knees=target["z_only_knees"])
                elif target["mode"] == "character":
                    result = character.apply(target["main"], data, target_unit=unit, log=self.log,
                                             overwrite=overwrite, staging=True, label=target["label"],
                                             target_layer=target_layer, bake_settings=target["bake_settings"], **target["sample"])
                elif target["mode"] == "raw":
                    result = character.apply(target["main"], preview_source=data, target_unit=unit, log=self.log,
                                             overwrite=overwrite, staging=True, label=target["label"],
                                             target_layer=target_layer, bake_settings=target["bake_settings"], **target["sample"])
                else:
                    result = adv.apply(target["main"], data, target_unit=unit, log=self.log,
                                       overwrite=overwrite, staging=True, label=target["label"])
                try:
                    mode = target.get("sample", {}).get("bake_mode", "full")
                    selected_layer.commit(result, target["layer_id"], mode, target.get("guard_policy", "both"),
                                          precision=target.get("precision"))
                except Exception as error:
                    timing_mod._set_unit(timeline.unit, timeline.timeline)
                    raise adv.ApplyError(f"動畫層寫入失敗。{error}") from error
            finally:
                QtWidgets.QApplication.restoreOverrideCursor()
            keys = result["keys"]
            first, last = keys["first"], keys["last"]
            reference = "" if target["mode"] in ("raw", "character", "custom_hmr") else f"第 {first:g} 幀是 T Pose 參考。"
            spans = "、".join(f"{s.first}–{s.last:.10g}" for s in result.get("ranges", []))
            summary = (f"烘焙完成：{result['driven_controls']} 個控制器、{keys['keys']} 個 key，{result['fps']:g} fps，"
                       f"範圍 {spans or f'{first:g}–{last:g}'}。{reference}已寫入 {result['layer']}。")
            self.log(summary)
            if result.get("skipped_controls"):
                self.log(f"略過 {len(result['skipped_controls'])} 個被 rig 內部驅動的控制器。")
            for note in result.get("notes", []):
                self.log("注意：" + note)
        except adv.ApplyError as error:
            self.log(f"失敗：{error}")
            QtWidgets.QMessageBox.warning(self, "FlowHMR Bridge", str(error))
        except Exception:
            self.log("發生未預期的錯誤，詳見 Script Editor。")
            traceback.print_exc()
        finally:
            self._busy = False
            self._apply_mode_visibility()
            self.refresh_rigs()

    def log(self, text):
        print(f"// FlowHMR Bridge: {text}")

    # ------------------------------------------------------------------ lifetime
    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "clock_timer"):
            self.timer.start()
            self.clock_timer.start()
        if hasattr(self, "rig_combo"):
            self.refresh_rigs()

    def dockCloseEventTriggered(self, *_):
        self._save_bake_size()
        self.blocking.board.shutdown()
        self.timer.stop()
        self.clock_timer.stop()

    def closeEvent(self, event):
        self._save_bake_size()
        self.blocking.board.shutdown()
        self.timer.stop()
        self.clock_timer.stop()
        super().closeEvent(event)


def show():
    """Open (or reopen) the panel as a floating, dockable Maya window."""
    global _panel
    control = BridgePanel.NAME + "WorkspaceControl"
    if cmds.workspaceControl(control, exists=True):
        if _panel is not None:
            try:
                reopening = not _panel.isVisible()
                _panel.show()
                if reopening:
                    _panel._restore_bake_size()
                return _panel
            except RuntimeError:
                # Maya may have destroyed the Qt widget during a workspace change.
                pass
        cmds.deleteUI(control)
    if _panel is not None:
        try:
            _panel.timer.stop()
            _panel.clock_timer.stop()
            _panel.deleteLater()
        except RuntimeError:
            pass
    _panel = BridgePanel()
    width, height = (_panel._bake_window_size() if _panel.mode() in ("raw", "character")
                     else (_DEFAULT_WIDTH, _DEFAULT_HEIGHT))
    # Apply initial dimensions only when creating a fresh panel.
    if cmds.workspaceControlState(control, exists=True):
        cmds.workspaceControlState(control, edit=True, maximized=False,
                                   widthHeight=(width, height))
    _panel.show(dockable=True, floating=True, retain=True, width=width, height=height,
                closeCallback=_panel.dockCloseEventTriggered)
    # Maya may restore the last floating workspace size over the initial dimensions.
    window = _panel._floating_window()
    if window:
        _panel._resize_floating_window(window, width, height)
        _panel._size_retry.start(0)
    return _panel
