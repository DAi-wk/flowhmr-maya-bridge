"""Interactive front view for the AdvancedSkeleton bake settings."""

from __future__ import annotations

from pathlib import Path

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # Maya 2024 and earlier
    from PySide2 import QtCore, QtGui, QtWidgets


from .bake_settings import PANEL_PARTS

_WIDTH = 520
_CENTER = _WIDTH / 2
_ANCHOR_HEIGHT = 450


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
# Label, screen side, callout center Y, and an endpoint centered on the body region.
_CALLOUTS = {
    "head": ("頭部", "center", 42, (260, 65)),
    "neck": ("頸部", "center", 94, (260, 100)),
    "arm_R": ("右臂", "right", 158, (201, 166)),
    "arm_L": ("左臂", "left", 158, (319, 166)),
    "spine": ("脊椎", "center", 213, (260, 153)),
    "leg_R": ("右腿", "right", 349, (229, 320)),
    "leg_L": ("左腿", "left", 349, (291, 320)),
}
_PART_ANCHORS = {
    "head": _CALLOUTS["head"][3], "neck": _CALLOUTS["neck"][3], "spine": _CALLOUTS["spine"][3],
    "shoulder": (231, 106), "arm": (225, 125), "forearm": (201, 166), "hand": (171, 217),
    "thigh": (239, 255), "shin": (228, 324), "foot": (220, 404),
    "ikarm": _CALLOUTS["arm_R"][3], "ikleg": _CALLOUTS["leg_R"][3],
}
_PART_BANDS = {
    "shoulder": ("arm", 95, 113), "arm": ("arm", 113, 148),
    "forearm": ("arm", 148, 199), "hand": ("arm", 199, 246),
    "thigh": ("leg", 216, 298), "shin": ("leg", 298, 357), "foot": ("leg", 357, 431),
}
_STATUS_ROWS = {"arm_R": 174, "arm_L": 174, "spine": 255, "leg_R": 366, "leg_L": 366}

def _path(points, closed=False):
    path = QtGui.QPainterPath()
    path.moveTo(*points[0])
    for x, y in points[1:]:
        path.lineTo(x, y)
    if closed:
        path.closeSubpath()
    return path


class _Callout(QtWidgets.QPushButton):
    dropped = QtCore.Signal(str)

    def __init__(self, key, label, mode, parent):
        super().__init__(parent)
        self.setObjectName(f"region_{key}")
        basic = mode is not None
        self._check_inset = 5 if basic else 2
        padding, min_height = ("0 8px 0 23px", 22) if basic else ("0 2px 0 17px", 15)
        font_size = 12 if basic else 11
        self.setStyleSheet("""
            QPushButton { background:#14171b; color:#eaeaea; border:1px solid #858d95;
                          border-radius:3px; padding:%s; font-size:%dpx;
                          font-weight:300; min-height:%dpx; }
            QPushButton:checked { border-color:#ffdf38; background:#332e19; }
            QPushButton:hover, QPushButton:focus { border-color:#ffec78; }
        """ % (padding, font_size, min_height))
        self.setCheckable(basic)
        self.setAutoDefault(False)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setToolTip("點選以編輯，拖曳以調整位置。")
        self._key = key
        self._press_offset = None
        self._dragging = False
        self._label = label
        self.bake_check = QtWidgets.QCheckBox(self)
        self.bake_check.setAccessibleName(label + "參與烘焙")
        self.bake_check.setToolTip("勾選此部位參與烘焙；橫線表示只有部分部位被選取。")
        if mode is None:
            self.setText(label)
        else:
            self.set_mode(mode)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Only the painted indicator should intercept a click on the callout.
        option = QtWidgets.QStyleOptionButton()
        self.bake_check.initStyleOption(option)
        style = self.bake_check.style()
        indicator = style.subElementRect(QtWidgets.QStyle.SE_CheckBoxIndicator,
                                         option, self.bake_check)
        self.bake_check.setGeometry(self._check_inset, (self.height() - indicator.height()) // 2,
                                    indicator.width(), indicator.height())

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._press_offset = event.pos()
            self._dragging = False
        super().mousePressEvent(event)

    def _move_if_dragged(self, event):
        if self._press_offset is None:
            return False
        delta = event.pos() - self._press_offset
        if not self._dragging:
            if delta.manhattanLength() < QtWidgets.QApplication.startDragDistance():
                return False
            self._dragging = True
            self.setDown(False)
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            self.raise_()
        canvas = self.parentWidget()
        pos = self.pos() + delta
        self.move(max(0, min(pos.x(), canvas.width() - self.width())),
                  max(0, min(pos.y(), canvas.height() - self.height())))
        canvas.update()
        return True

    def mouseMoveEvent(self, event):
        if event.buttons() & QtCore.Qt.LeftButton and self._move_if_dragged(event):
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            dragged = self._move_if_dragged(event)
            self._press_offset = None
            self._dragging = False
            if dragged:
                self.setCursor(QtCore.Qt.PointingHandCursor)
                self.dropped.emit(self._key)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def set_mode(self, mode):
        badge = {"global": "Global", "blend": "混合"}.get(mode, mode.upper())
        self._value = badge
        self.setAccessibleName(f"{self._label} {badge}")
        self.setText(f"{self._label} {badge}")

class BakeFigure(QtWidgets.QWidget):
    """Choose a body area and see which rig mode each chain will use."""

    regionSelected = QtCore.Signal(str)
    positionsChanged = QtCore.Signal(object)

    def __init__(self, modes, parent=None, positions=None):
        super().__init__(parent)
        self.setMinimumSize(210, 246)
        self._region = "arm_R"
        self._modes = dict(modes)
        self._blends = {}
        self._figure_cache_key = None
        self._positions = {}
        self._anchor_drag = None
        self._background = QtGui.QPixmap(str(Path(__file__).with_name("icons") / "figure_corridor.png"))
        self._fog = QtGui.QPixmap(str(Path(__file__).with_name("icons") / "figure_fog.png"))
        self._fog_clock = QtCore.QElapsedTimer()
        self._fog_clock.start()
        self._fog_timer = QtCore.QTimer(self)
        self._fog_timer.setInterval(50)
        self._fog_timer.timeout.connect(self.update)
        self._backdrop = QtGui.QPixmap()
        self._status_hits = {}
        self._advanced_region = self._hover_region = None
        self._status_levels = dict.fromkeys(_STATUS_ROWS, 0.0)
        self._status_targets = self._status_levels.copy()
        self._status_animation = QtCore.QVariantAnimation(self)
        self._status_animation.setStartValue(0.0)
        self._status_animation.setEndValue(1.0)
        self._status_animation.setDuration(220)
        self._status_animation.setEasingCurve(QtCore.QEasingCurve.InOutCubic)
        self._status_animation.valueChanged.connect(self._animate_status)
        self.setMouseTracking(True)
        if isinstance(positions, dict):
            valid_keys = set(_CALLOUTS) | {f"part:{part}" for part in PANEL_PARTS}
            valid_keys |= {f"anchor:{key}" for key in valid_keys}
            for region, point in positions.items():
                if (region in valid_keys and isinstance(point, (list, tuple)) and len(point) == 2
                        and all(type(v) in (float, int) and 0 <= v <= 1 for v in point)):
                    self._positions[region] = tuple(point)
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
            button.dropped.connect(self._remember_position)
            group.addButton(button)
            self._buttons[region] = button
        self.set_region(self._region)

    def set_region(self, region):
        self._region = region
        self._buttons[region].setChecked(True)
        self._buttons[region].raise_()
        self.update()

    def set_mode(self, region, mode):
        self._modes[region] = mode
        self._buttons[region].set_mode(mode)
        self._place_buttons()
        self.update()

    def set_blend(self, region, value):
        self._blends[region] = value
        self.update()

    def set_advanced_region(self, region):
        self._advanced_region = region
        self._update_status_targets()
        self.update()

    def _set_hover_region(self, region):
        if region != self._hover_region:
            self._hover_region = region
            self._update_status_targets()

    def _update_status_targets(self):
        targets = {key: 2.0 if key == self._advanced_region else 1.0 if key == self._hover_region else 0.0
                   for key in _STATUS_ROWS}
        if targets != self._status_targets:
            self._status_animation.stop()
            self._status_starts = self._status_levels.copy()
            self._status_targets = targets
            self._status_animation.start()

    def _animate_status(self, progress):
        for key, start in self._status_starts.items():
            self._status_levels[key] = start + (self._status_targets[key] - start) * progress
        self.update()

    def _draw_status_labels(self, painter, transform):
        silver = QtGui.QColor("#d8dce0")
        ice_blue = QtGui.QColor("#75ddf4")
        fk_ik_red = QtGui.QColor("#ff4242")
        w, h = self.width(), self.height()
        font = QtGui.QFont("Noto Sans TC")
        font.setBold(True)
        font.setItalic(False)
        for region, row in _STATUS_ROWS.items():
            painter.save()
            mode = self._modes.get(region, "fk")
            name = _CALLOUTS[region][0] + " "
            status = mode.upper()
            if mode == "blend":
                value = self._blends.get(region, 5)
                number = f"{value:.2f}" if round(value, 1) != value else f"{value:.1f}"
                status = f"混合 {number}"
            spine = region == "spine"
            limit = w * (.68 if spine else .31)
            size = max(12, min(24, round(min(w, h) * .071)))
            while True:
                font.setPixelSize(size)
                painter.setFont(font)
                metrics = painter.fontMetrics()
                name_width = metrics.horizontalAdvance(name)
                width = name_width + metrics.horizontalAdvance(status)
                if width * (size + 5) / size <= limit or size <= 8:
                    break
                size -= 1
            center = .5 if spine else (.17 if region.endswith("_R") else .83)
            x = round(w * center - width / 2)
            y = round(transform.map(QtCore.QPointF(0, row)).y() + metrics.ascent() / 3)
            level = self._status_levels[region]
            growth = 2 * level + max(0, level - 1)
            max_scale = (size + 5) / size
            self._status_hits[region] = QtCore.QRectF(
                x + width / 2 - width * max_scale / 2 - 3, y - metrics.ascent() * max_scale,
                width * max_scale + 6, metrics.ascent() * max_scale + 8)
            painter.translate(x + width / 2, y)
            painter.scale(1 + growth / size, 1 + growth / size)
            painter.translate(-x - width / 2, -y)
            if spine:
                top = y - metrics.ascent() - 2
                bottom = y + max(8, metrics.descent() + 2)
                plate = QtCore.QRectF(x - 8, top, width + 16, bottom - top)
                shade = QtGui.QLinearGradient(plate.topLeft(), plate.bottomLeft())
                for stop, alpha in ((0, 45), (.36, 232), (.72, 237), (1, 36)):
                    shade.setColorAt(stop, QtGui.QColor(0, 0, 0, alpha))
                painter.setBrush(shade)
                painter.setPen(QtCore.Qt.NoPen)
                painter.drawRoundedRect(plate, 8, 8)
            painter.setOpacity(.3 + .4 * level - .1 * max(0, level - 1))
            if level > 0:
                glow = QtGui.QPainterPath()
                glow.addText(QtCore.QPointF(x, y), font, name + status)
                painter.setBrush(QtCore.Qt.NoBrush)
                for stroke, alpha in ((5, 23), (2, 38)):
                    painter.setPen(QtGui.QPen(QtGui.QColor(117, 221, 244, round(alpha * level / 2)), stroke))
                    painter.drawPath(glow)
            painter.setPen(silver)
            painter.drawText(x, y, name)
            painter.setPen(fk_ik_red if status in ("FK", "IK") else ice_blue)
            painter.drawText(x + name_width, y, status)
            for offset in (0, 4):
                painter.drawLine(x + offset, y + 6, x + offset + 3, y + 2)
            painter.drawLine(x + 11, y + 5, x + width - 2, y + 5)
            painter.restore()

    def bake_checkbox(self, region):
        return self._buttons[region].bake_check

    def create_part_label(self, part, label):
        tag = _Callout(f"part:{part}", label, None, self)
        tag.setCheckable(True)
        tag.setAttribute(QtCore.Qt.WA_NoMousePropagation)
        tag.dropped.connect(self._remember_position)
        tag.installEventFilter(self)
        return tag

    def eventFilter(self, watched, event):
        if isinstance(watched, _Callout) and event.type() == QtCore.QEvent.Enter:
            self._set_hover_region(None)
        return super().eventFilter(watched, event)

    def _select(self, region):
        self.set_region(region)
        self.regionSelected.emit(region)

    def _figure_transform(self):
        bounds = self._silhouette.boundingRect()
        center = bounds.center()
        # Leave room around the silhouette and keep its scale on width changes.
        scale = min(self.height() * 0.82 / bounds.height(),
                    (self.minimumWidth() - 12) / bounds.width())
        transform = QtGui.QTransform()
        transform.translate(self.width() / 2, self.height() / 2)
        transform.scale(scale, scale)
        transform.translate(-center.x(), -center.y())
        return transform

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_buttons()
        self._place_checks()

    def set_part_checks(self, labels, checks):
        self._part_checks = labels
        self._bake_checks = checks
        if not labels:
            self._status_hits.clear()
            self._set_hover_region(None)
        self._figure_cache_key = None
        for button in self._buttons.values():
            button.setVisible(not labels)
        self._place_checks()
        self.update()

    def _place_checks(self):
        checks = getattr(self, "_part_checks", {})
        transform = self._figure_transform()
        center_rows = {"head": 44, "neck": 94, "spine": 214}
        side_rows = {
            "shoulder": (53, 23), "arm": (99, 13), "forearm": (145, 2),
            "hand": (200, 2), "thigh": (257, 2), "shin": (326, 2),
            "foot": (410, 2), "ikarm": (139, 2), "ikleg": (326, 2),
        }
        for key, box in checks.items():
            box.adjustSize()
            part, _, side = key.partition("_")
            if side:
                row, inset = side_rows[part]
                inset = min(inset, max(2, (self.width() - box.width()) // 2 - 2))
                x = inset if side == "R" else self.width() - box.width() - inset
            else:
                row = center_rows[part]
                x = (self.width() - box.width()) // 2
            y = transform.map(QtCore.QPointF(0, row)).y()
            box.move(x, max(2, min(self.height() - box.height() - 2, round(y - box.height() / 2))))
            self._restore_position(f"part:{key}", box)

    def _restore_position(self, key, button):
        if key not in self._positions:
            return False
        nx, ny = self._positions[key]
        button.move(round(nx * (self.width() - button.width())), round(ny * (self.height() - button.height())))
        return True

    def _remember_position(self, region):
        button = self.sender()
        self._positions[region] = (button.x() / max(1, self.width() - button.width()),
                                   button.y() / max(1, self.height() - button.height()))
        self.positionsChanged.emit(dict(self._positions))

    def reset_positions(self):
        self.restore_positions({})

    def positions(self):
        return self._positions.copy()

    def restore_positions(self, positions):
        self._positions = positions.copy()
        self._place_buttons()
        self._place_checks()
        self.update()
        self.positionsChanged.emit(self.positions())

    def _place_buttons(self):
        transform = self._figure_transform()
        for region, (_label, side, y, _anchor) in _CALLOUTS.items():
            button = self._buttons[region]
            button.resize(button.sizeHint().expandedTo(QtCore.QSize(46, 18)))
            if self._restore_position(region, button):
                continue
            inset = min(round(self.width() * 0.09), max(3, (self.width() - 248) // 3))
            x = inset if side == "right" else self.width() - inset - button.width()
            if side == "center":
                x = (self.width() - button.width()) // 2
            button.move(x, round(transform.map(QtCore.QPointF(0, y)).y() - button.height() / 2))
        self.update()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            position = event.position() if hasattr(event, "position") else event.localPos()
            if self.childAt(position.toPoint()) is not None:
                event.accept()
                return
            transform = self._figure_transform()
            parts = getattr(self, "_part_checks", {})
            callouts = {f"part:{key}": box for key, box in parts.items()} if parts else self._buttons
            hits = []
            for key, box in callouts.items():
                anchor = transform.map(self._anchor_point(key))
                distance = (anchor - position).manhattanLength()
                if distance <= 9 and not box.geometry().contains(anchor.toPoint()):
                    hits.append((distance, key))
            if hits:
                _, key = min(hits)
                self._anchor_drag = (key, self._anchor_point(key))
                self.setCursor(QtCore.Qt.ClosedHandCursor)
                event.accept()
                return
            region = self._region_at(position)
            if region:
                self._buttons[region].setFocus()
                self._select(region)
                event.accept()
                return
        super().mousePressEvent(event)

    def _region_at(self, position):
        if self.childAt(position.toPoint()) is not None:
            return None
        for region, rect in self._status_hits.items():
            if rect.contains(position):
                return region
        inverse, valid = self._figure_transform().inverted()
        if valid:
            point = inverse.map(position)
            return next((region for region, path in self._paths.items() if path.contains(point)), None)
        return None

    def _anchor_point(self, key):
        if key == getattr(self, "_preview_anchor_key", None):
            return self._anchor_drag[1]
        if f"anchor:{key}" in self._positions:
            x, y = self._positions[f"anchor:{key}"]
            return QtCore.QPointF(x * _WIDTH, y * _ANCHOR_HEIGHT)
        if not key.startswith("part:"):
            return QtCore.QPointF(*_CALLOUTS[key][3])
        part, _, side = key[5:].partition("_")
        x, y = _PART_ANCHORS[part]
        return QtCore.QPointF(_WIDTH - x if side == "L" else x, y)

    def _anchor_in_region(self, key, point):
        if not key.startswith("part:"):
            return self._paths[key].contains(point)
        part, _, side = key[5:].partition("_")
        if part in _PART_BANDS:
            chain, top, bottom = _PART_BANDS[part]
            return top <= point.y() < bottom and self._paths[f"{chain}_{side}"].contains(point)
        region = f"{part[2:]}_{side}" if part in ("ikarm", "ikleg") else part
        return self._paths[region].contains(point)

    def mouseMoveEvent(self, event):
        position = event.position() if hasattr(event, "position") else event.localPos()
        if self._anchor_drag is None:
            if getattr(self, "_part_checks", None):
                self._set_hover_region(self._region_at(position))
            super().mouseMoveEvent(event)
            return
        key, _ = self._anchor_drag
        inverse, valid = self._figure_transform().inverted()
        if valid:
            point = inverse.map(position)
            if self._anchor_in_region(key, point):
                self._anchor_drag = (key, point)
                self._preview_anchor_key = key
                self.update()
        event.accept()

    def leaveEvent(self, event):
        self._set_hover_region(None)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._anchor_drag is None or event.button() != QtCore.Qt.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self.mouseMoveEvent(event)
        key, point = self._anchor_drag
        moved = getattr(self, "_preview_anchor_key", None) == key
        self._anchor_drag = None
        self._preview_anchor_key = None
        self.unsetCursor()
        if moved and point != self._anchor_point(key):
            self._positions[f"anchor:{key}"] = (point.x() / _WIDTH, point.y() / _ANCHOR_HEIGHT)
            self.positionsChanged.emit(self.positions())
        self.update()
        event.accept()

    def _draw_connectors(self, painter, transform):
        for region in _CALLOUTS:
            anchor = transform.map(self._anchor_point(region))
            ax, ay = anchor.x(), anchor.y()
            box = self._buttons[region].geometry()
            if box.left() <= ax <= box.right():
                y = (box.bottom() if ay >= box.center().y() else box.top())
                points = ((ax, y), (ax, ay))
            else:
                towards_right = ax > box.right()
                x = (box.right()-2 if towards_right else box.left()+1)
                y = box.center().y()
                diagonal = min(abs(ax - x), max(8, abs(ay - y) * 1.5))
                elbow = x + diagonal if towards_right else x - diagonal
                points = ((x, y), (elbow, ay), (ax, ay))
            color = "#ffdf38" if region == self._region else "#d7d7d7"
            painter.setPen(QtGui.QPen(QtGui.QColor(color), 1.4))
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.drawPath(_path(points))
            painter.setBrush(QtGui.QColor(color))
            painter.setPen(QtGui.QPen(QtGui.QColor("#121212"), 1))
            painter.drawEllipse(anchor, 3.8, 3.8)

    def _draw_figure(self, painter):
        advanced = bool(getattr(self, "_part_checks", {}))
        painter.setBrush(QtGui.QColor("#191d21"))
        painter.setPen(QtGui.QPen(QtGui.QColor("#e7e7e7"), 1.8))
        painter.drawPath(self._silhouette)
        region = self._advanced_region if advanced else self._region
        if region:
            self._draw_highlight(painter, self._paths[region])
        if advanced:
            painter.setPen(QtGui.QPen(QtGui.QColor("#b9c6d4"), 1.35))
            painter.drawLine(QtCore.QPointF(260, 68), QtCore.QPointF(260, 225))
            painter.setBrush(QtGui.QColor("#e9eef5"))
            for y in (68, 94, 126, 151, 182, 205):
                painter.drawEllipse(QtCore.QPointF(260, y), 2.3, 2.3)

    def _draw_highlight(self, painter, part):
        painter.setBrush(QtCore.Qt.NoBrush)
        for width, alpha in ((10, 12), (6, 23), (3, 48)):
            painter.setPen(QtGui.QPen(QtGui.QColor(255, 206, 28, alpha), width,
                                      QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
            painter.drawPath(part)
        bounds = part.boundingRect()
        tint = QtGui.QLinearGradient(bounds.topLeft(), bounds.bottomRight())
        tint.setColorAt(0, QtGui.QColor(255, 228, 50, 110))
        tint.setColorAt(.55, QtGui.QColor(230, 171, 15, 65))
        tint.setColorAt(1, QtGui.QColor(255, 206, 24, 88))
        painter.setBrush(tint)
        painter.setPen(QtGui.QPen(QtGui.QColor("#ffdf38"), 1.6))
        painter.drawPath(part)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._fog.isNull():
            self._fog_timer.start()

    def hideEvent(self, event):
        self._fog_timer.stop()
        super().hideEvent(event)

    def _make_backdrop(self):
        # Cache the cropped corridor and grid so only the mist changes per tick.
        self._backdrop = QtGui.QPixmap(self.size())
        self._backdrop.fill(QtGui.QColor("#101114"))
        painter = QtGui.QPainter(self._backdrop)
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        if not self._background.isNull():
            size = self._background.size().scaled(self.size(), QtCore.Qt.KeepAspectRatioByExpanding)
            target = QtCore.QRect(QtCore.QPoint(), size)
            target.moveCenter(self.rect().center())
            painter.drawPixmap(target, self._background)
        if not self._fog.isNull():
            painter.fillRect(self.rect(), QtGui.QColor(0, 0, 0, 56))
        painter.setPen(QtGui.QColor(151, 161, 172, 29))
        for y in range(7, self.height(), 17):
            for x in range(7, self.width(), 17):
                painter.drawPoint(x, y)
        painter.end()

    def paintEvent(self, _event):
        if self._backdrop.size() != self.size():
            self._make_backdrop()
        painter = QtGui.QPainter(self)
        painter.drawPixmap(0, 0, self._backdrop)
        painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        if not self._fog.isNull():
            # 12 x 12 low-resolution alpha frames, 7.2 seconds per loop.
            frame = (self._fog_clock.elapsed() // 50) % 144
            source = QtCore.QRect(frame % 12 * 80, frame // 12 * 64, 80, 64)
            target = QtCore.QRect(0, 0, 425, 335)
            target.setSize(target.size().scaled(self.size(), QtCore.Qt.KeepAspectRatioByExpanding))
            target.moveCenter(self.rect().center())
            painter.drawPixmap(target, self._fog, source)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        transform = self._figure_transform()
        # Composite the body and selected limb together, so overlapping fills
        # share one opacity and the background shows through both equally.
        ratio = self.devicePixelRatioF()
        cache_key = (self.width(), self.height(), ratio, self._region, self._advanced_region)
        if cache_key != self._figure_cache_key:
            layer = QtGui.QPixmap(round(self.width() * ratio), round(self.height() * ratio))
            layer.setDevicePixelRatio(ratio)
            layer.fill(QtCore.Qt.transparent)
            ink = QtGui.QPainter(layer)
            ink.setRenderHint(QtGui.QPainter.Antialiasing)
            ink.setTransform(transform)
            self._draw_figure(ink)
            ink.end()
            self._figure_layer = layer
            self._figure_cache_key = cache_key
        painter.save()
        painter.setOpacity(0.8)
        painter.drawPixmap(0, 0, self._figure_layer)
        painter.restore()
        if getattr(self, "_part_checks", None):
            self._draw_status_labels(painter, transform)
            for key, box in self._part_checks.items():
                anchor = transform.map(self._anchor_point(f"part:{key}"))
                rect = box.geometry()
                if rect.contains(anchor.toPoint()):
                    continue
                edge = rect.right() if rect.center().x() < anchor.x() else rect.left()
                color = QtGui.QColor("#cdc7ad" if self._bake_checks[key].isChecked() else "#58616b")
                painter.setPen(QtGui.QPen(color, 1))
                painter.drawLine(QtCore.QPointF(edge, rect.center().y()), anchor)
                painter.setBrush(color)
                painter.drawEllipse(anchor, 2, 2)
        else:
            self._draw_connectors(painter, transform)
        painter.end()
