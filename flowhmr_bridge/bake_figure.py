"""Interactive front view for the AdvancedSkeleton bake settings."""

from __future__ import annotations

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # Maya 2024 and earlier
    from PySide2 import QtCore, QtGui, QtWidgets


_WIDTH, _HEIGHT = 520, 440
_CENTER = _WIDTH / 2


# The front-view character's right side is drawn on the left of the diagram.
def _mirror(points):
    return tuple((_WIDTH - x, y) for x, y in points)


_HEAD = (
    (253, 30), (261, 28), (270, 30), (277, 35), (283, 42), (287, 50),
    (290, 59), (292, 67), (288, 64), (290, 73), (295, 78), (289, 78),
    (286, 75), (287, 84), (282, 88), (281, 83), (277, 90), (273, 87),
    (269, 92), (265, 89), (262, 92), (257, 91), (252, 89), (250, 93),
    (244, 87), (243, 89), (238, 82), (238, 87), (234, 81), (233, 74),
    (225, 77), (231, 70), (232, 62), (226, 66), (229, 59), (231, 51),
    (236, 42), (243, 35),
)
_RIGHT_BODY = (
    (250, 82), (251, 92), (245, 94), (238, 96), (233, 98), (226, 100),
    # Shoulder, sleeve and fingers.
    (222, 104), (218, 113), (214, 124), (210, 132), (205, 139), (205, 143),
    (200, 147), (197, 155), (192, 161), (190, 166), (185, 172), (183, 178),
    (178, 184), (176, 190), (171, 197), (171, 203), (167, 208), (166, 215),
    (163, 220), (161, 229), (162, 238), (164, 239), (166, 232), (168, 239),
    (170, 236), (172, 230), (176, 227), (180, 218), (177, 221), (175, 224),
    (174, 222), (178, 214), (183, 210), (186, 203), (191, 197), (195, 190),
    (199, 185), (203, 178), (207, 174), (210, 168), (214, 164), (219, 160),
    (222, 153), (225, 148), (229, 141), (234, 129),
    # Fitted waist and jacket hem.
    (237, 139), (241, 149), (243, 158), (243, 166), (239, 170), (234, 170),
    (230, 178), (227, 185), (222, 190), (226, 193), (220, 205), (216, 218),
    (215, 229), (224, 230),
    # Leg, boot cuff and sole, returning to the center at the inseam.
    (224, 242), (226, 255), (228, 270), (227, 283), (222, 300), (219, 316),
    (216, 333), (216, 349), (214, 357), (211, 357), (210, 369), (213, 371),
    (212, 384), (209, 396), (205, 406), (205, 419), (209, 423), (227, 423),
    (232, 419), (235, 409), (234, 398), (235, 386), (235, 373), (237, 368),
    (237, 358), (234, 357), (236, 339), (238, 325), (242, 309), (246, 295),
    (248, 283), (249, 268), (252, 249), (255, 232), (258, 218), (260, 218),
)
_BODY = _RIGHT_BODY + _mirror(reversed(_RIGHT_BODY[:-1]))

# These masks partition the visible outline into the same seven editable regions.
_RIGHT_ARM_MASK = (
    (215, 98), (233, 97), (241, 102), (235, 126), (231, 138), (224, 158),
    (206, 183), (184, 225), (173, 246), (156, 246), (156, 202), (199, 140),
)
_RIGHT_LEG_MASK = ((200, 216), (231, 209), (260, 219), (260, 431), (193, 431), (193, 287))
_REGION_MASKS = {
    "neck": ((238, 89), (282, 89), (282, 103), (260, 111), (238, 103)),
    "arm_R": _RIGHT_ARM_MASK,
    "arm_L": _mirror(_RIGHT_ARM_MASK),
    "leg_R": _RIGHT_LEG_MASK,
    "leg_L": _mirror(_RIGHT_LEG_MASK),
}
# Label, screen side, callout center Y, and connector endpoint on the figure.
_CALLOUTS = {
    "head": ("頭部", "right", 60, (239, 57)),
    "neck": ("頸部", "left", 100, (267, 94)),
    "arm_R": ("右臂", "right", 158, (206, 151)),
    "arm_L": ("左臂", "left", 158, (314, 151)),
    "spine": ("脊椎", "left", 202, (273, 164)),
    "leg_R": ("右腿", "right", 309, (224, 310)),
    "leg_L": ("左腿", "left", 309, (296, 310)),
}

_STYLE = """
    QPushButton[bakeRegion="true"] {
        background: #20262b; border: 1px solid #39434a; border-radius: 2px;
    }
    QPushButton[bakeRegion="true"]:hover { background: #2a3339; border-color: #758189; }
    QPushButton[bakeRegion="true"]:checked { background: #3c3526; border-color: #efd174; }
    QPushButton[bakeRegion="true"]:focus { border: 2px solid #9aaaaf; }
    QPushButton[bakeRegion="true"]:checked:focus { border-color: #efd174; }
    QLabel#bakeRegionLabel { color: #e9ece8; font-size: 13px; background: transparent; }
"""
_MODE_COLORS = {
    "fk": ("#96a6b1", "#2c353b"),
    "ik": ("#b6dadb", "#2c4348"),
    "global": ("#a0abb0", "#2a3136"),
}


def _path(points, closed=False):
    path = QtGui.QPainterPath()
    path.moveTo(*points[0])
    for x, y in points[1:]:
        path.lineTo(x, y)
    if closed:
        path.closeSubpath()
    return path


class _Callout(QtWidgets.QPushButton):
    def __init__(self, key, label, mode, parent):
        super().__init__(parent)
        self.setObjectName(f"region_{key}")
        self.setProperty("bakeRegion", True)
        self.setCheckable(True)
        self.setAutoDefault(False)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self._label = label
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(9, 2, 6, 2)
        row.setSpacing(4)
        name = QtWidgets.QLabel(label)
        name.setObjectName("bakeRegionLabel")
        self._badge = QtWidgets.QLabel()
        self._badge.setAlignment(QtCore.Qt.AlignCenter)
        for widget in (name, self._badge):
            widget.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
            row.addWidget(widget)
        row.setStretch(0, 1)
        self.set_mode(mode)
        self.setFixedHeight(32)
        self.setFixedWidth(max(105, self.sizeHint().width()))

    def set_mode(self, mode):
        badge = "Global" if mode == "global" else mode.upper()
        self.setProperty("mode", mode)
        self.setAccessibleName(f"{self._label} {badge}")
        self._badge.setText(badge)
        foreground, background = _MODE_COLORS[mode]
        self._badge.setStyleSheet(
            f"color: {foreground}; background: {background}; border: 0; "
            "padding: 1px 4px; font-size: 11px; font-weight: bold;")


class BakeFigure(QtWidgets.QWidget):
    """Choose a body area and see which rig mode each chain will use."""

    regionSelected = QtCore.Signal(str)

    def __init__(self, modes, parent=None):
        super().__init__(parent)
        self.setMinimumSize(415, 375)
        self.setStyleSheet(_STYLE)
        self._region = "arm_R"
        head = _path(_HEAD, closed=True)
        self._silhouette = _path(_BODY, closed=True).united(head)
        self._paths = {"head": head}
        remaining = self._silhouette.subtracted(head)
        for region, points in _REGION_MASKS.items():
            mask = _path(points, closed=True)
            self._paths[region] = remaining.intersected(mask)
            remaining = remaining.subtracted(mask)
        self._paths["spine"] = remaining
        self._buttons = {}
        group = QtWidgets.QButtonGroup(self)
        group.setExclusive(True)
        for region, (label, _side, _y, _anchor) in _CALLOUTS.items():
            button = _Callout(region, label, modes.get(region, "global"), self)
            button.clicked.connect(lambda _checked=False, key=region: self._select(key))
            group.addButton(button)
            self._buttons[region] = button
        self.set_region(self._region)

    def set_region(self, region):
        self._region = region
        self._buttons[region].setChecked(True)
        self.update()

    def set_mode(self, region, mode):
        self._buttons[region].set_mode(mode)

    def _select(self, region):
        self.set_region(region)
        self.regionSelected.emit(region)

    def _scale(self):
        return self.width() / _WIDTH, self.height() / _HEIGHT

    def resizeEvent(self, event):
        super().resizeEvent(event)
        _, sy = self._scale()
        for region, (_label, side, y, _anchor) in _CALLOUTS.items():
            button = self._buttons[region]
            x = 14 if side == "right" else self.width() - 14 - button.width()
            button.move(x, round(y * sy - button.height() / 2))

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            position = event.position() if hasattr(event, "position") else event.localPos()
            sx, sy = self._scale()
            point = QtCore.QPointF(position.x() / sx, position.y() / sy)
            for region, path in self._paths.items():
                if path.contains(point):
                    self._buttons[region].setFocus()
                    self._select(region)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def _draw_grid(self, painter):
        painter.setPen(QtGui.QPen(QtGui.QColor("#273036"), 0.65))
        for x in range(20, _WIDTH, 20):
            painter.drawLine(QtCore.QLineF(x, 25, x, _HEIGHT - 10))
        for y in range(40, _HEIGHT, 20):
            painter.drawLine(QtCore.QLineF(10, y, _WIDTH - 10, y))
        guide = QtGui.QPen(QtGui.QColor("#46525b"), 0.9, QtCore.Qt.DashLine)
        painter.setPen(guide)
        painter.drawLine(QtCore.QLineF(_CENTER, 26, _CENTER, _HEIGHT - 12))
        painter.setPen(QtGui.QPen(QtGui.QColor("#57646c"), 1))
        for x, dx in ((132, 1), (388, -1)):
            for y, dy in ((29, 1), (428, -1)):
                painter.drawPath(_path(((x, y + 10 * dy), (x, y), (x + 17 * dx, y))))

    def _draw_connectors(self, painter, sx, sy):
        for region, (_label, side, _y, (ax, ay)) in _CALLOUTS.items():
            box = self._buttons[region].geometry()
            x = (box.right() if side == "right" else box.left()) / sx
            y = box.center().y() / sy
            knee = min(22, abs(ax - x) / 3)
            knee = knee if side == "right" else -knee
            color = "#efd174" if region == self._region else "#687883"
            painter.setPen(QtGui.QPen(QtGui.QColor(color), 1.15))
            painter.drawPath(_path(((x, y), (x + knee, y), (ax - knee, ay), (ax, ay))))

    def _draw_figure(self, painter):
        painter.setBrush(QtGui.QColor("#112b4c"))
        painter.setPen(QtGui.QPen(QtGui.QColor("#7893ae"), 1.2))
        painter.drawPath(self._silhouette)
        painter.setBrush(QtCore.Qt.NoBrush)
        painter.setPen(QtGui.QPen(QtGui.QColor("#efd174"), 1.6))
        painter.drawPath(self._paths[self._region])

    def paintEvent(self, _event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor("#15191c"))
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        sx, sy = self._scale()
        painter.save()
        painter.scale(sx, sy)
        self._draw_grid(painter)
        self._draw_connectors(painter, sx, sy)
        self._draw_figure(painter)
        painter.restore()
        painter.setPen(QtGui.QColor("#99a7ae"))
        painter.drawText(QtCore.QRect(14, 3, 110, 20), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, "角色右側")
        painter.drawText(QtCore.QRect(self.width() - 124, 3, 110, 20),
                         QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, "角色左側")
        painter.end()
